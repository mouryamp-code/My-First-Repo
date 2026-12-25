"""Full ingestion pipeline: scrape/API -> normalize & match -> Neon bulk upsert -> affiliate conversion -> revalidate."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple, cast

import httpx
import psycopg

from catalog_sync.affiliate.cuelinks import (
    AffiliateResolution,
    CuelinksClient,
    CuelinksStartupReport,
    build_direct_retailer_affiliate_url,
    is_affiliate_stale,
)
from catalog_sync.config import (
    ALL_CATEGORIES,
    SCRAPER_DIR,
    CategorySlug,
    RetailerSlug,
    Settings,
    TargetsConfig,
    get_settings,
    load_targets,
)
from catalog_sync.db import (
    BULK_CHUNK_SIZE,
    CONNECTION_ERRORS,
    MAX_PRICE_PAISE,
    ConnectionKeepAlive,
    DatabaseReport,
    DbSession,
    ListingUpsertItem,
    ProductUpsertItem,
    RunStatusType,
    UpsertedListingRow,
    batch_update_listing_affiliates,
    bulk_upsert_listings_resilient,
    bulk_upsert_products,
    close_abandoned_runs,
    ensure_reference_data,
    fetch_database_report,
    finish_scrape_run,
    insert_scrape_run,
    load_existing_products,
    load_known_amazon_asins,
    mark_unlisted_sold_out,
    open_connection,
    record_price_snapshots,
    refresh_product_rollups,
    upsert_product,
)
from catalog_sync.fetch.limiter import RetailerCircuitOpenError
from catalog_sync.normalize.matcher import MatchOutcome, ProductMatcher
from catalog_sync.retailers import (
    SCRAPER_CLASSES,
    RetailerSource,
    ScrapedListing,
    get_retailer_source,
)

logger = logging.getLogger(__name__)


#: How many times saving one store's listings is tried when the database connection drops.
SAVE_ATTEMPTS = 3
SAVE_RETRY_DELAY_SECONDS = 10.0
REVALIDATE_ATTEMPTS = 3


@dataclass
class RetailerIngestionOutcome:
    """Per-retailer ingestion summary."""

    retailer: RetailerSlug
    run_id: int
    status: RunStatusType
    items_found: int = 0
    items_ok: int = 0
    items_failed: int = 0
    #: Listings that disappeared from the store's category pages, now saved as out of stock.
    sold_out_count: int = 0
    matched_count: int = 0
    review_count: int = 0
    unmatched_count: int = 0
    affiliated_count: int = 0
    plain_count: int = 0
    error: Optional[str] = None
    #: Not set up (no API keys): neither a success nor a failure.
    skipped: bool = False
    #: Categories that returned some listings but stopped early on an error.
    incomplete: List[str] = field(default_factory=list)
    listings: List[ScrapedListing] = field(default_factory=list)


@dataclass
class FetchedStore:
    """What one store returned, gathered without touching the database (see `fetch_store`)."""

    retailer: RetailerSlug
    categories: List[CategorySlug]
    listings: List[ScrapedListing] = field(default_factory=list)
    items_found: int = 0
    items_failed: int = 0
    category_errors: List[str] = field(default_factory=list)
    notes_seen: List[str] = field(default_factory=list)
    incomplete: List[str] = field(default_factory=list)
    #: Categories read to the end, at a store that takes sold-out products off its pages
    #: (`RetailerSource.unlisted_means_sold_out`): what is not in `listings` is sold out there.
    complete: List[str] = field(default_factory=list)

    def to_json(self) -> dict[str, object]:
        return {
            "retailer": self.retailer,
            "categories": list(self.categories),
            "listings": [item.model_dump(mode="json") for item in self.listings],
            "items_found": self.items_found,
            "items_failed": self.items_failed,
            "category_errors": self.category_errors,
            "notes_seen": self.notes_seen,
            "incomplete": self.incomplete,
            "complete": self.complete,
        }

    @classmethod
    def from_json(cls, data: dict[str, object]) -> FetchedStore:
        return cls(
            retailer=cast(RetailerSlug, data["retailer"]),
            categories=[cast(CategorySlug, c) for c in cast(list, data.get("categories") or [])],
            listings=[ScrapedListing.model_validate(x) for x in cast(list, data.get("listings") or [])],
            items_found=int(cast(int, data.get("items_found") or 0)),
            items_failed=int(cast(int, data.get("items_failed") or 0)),
            category_errors=[str(x) for x in cast(list, data.get("category_errors") or [])],
            notes_seen=[str(x) for x in cast(list, data.get("notes_seen") or [])],
            incomplete=[str(x) for x in cast(list, data.get("incomplete") or [])],
            complete=[str(x) for x in cast(list, data.get("complete") or [])],
        )


def fetch_store(
    retailer: RetailerSlug,
    categories: Sequence[CategorySlug],
    *,
    targets: TargetsConfig,
    source: RetailerSource,
) -> FetchedStore:
    """Read one store category by category. Never touches the database."""
    result = FetchedStore(retailer=retailer, categories=list(categories))
    try:
        for cat in categories:
            if not source.supports(cat):
                continue
            quota = targets.get_quota(cat)
            seeds = targets.get_seeds(cat)
            try:
                items = source.fetch_category(cat, quota=quota, seeds=seeds)
                result.listings.extend(items)
                result.items_found += len(items)
                # Adapters swallow per-page failures (Cloudflare, robots, HTTP errors) into notes;
                # record them when a category comes back empty so the run says why.
                note = source.last_category_notes.get(cat)
                if (
                    items
                    and not note
                    and getattr(source, "unlisted_means_sold_out", False)
                    and cat in getattr(source, "complete_categories", ())
                ):
                    result.complete.append(cat)
                if not items and note:
                    logger.warning("[%s] %s returned no listings: %s", retailer, cat, note)
                    result.category_errors.append(f"{cat}: {note}")
                    result.notes_seen.append(note)
                # The store stopped answering: asking for every other category only adds traffic.
                if _is_circuit_open(note):
                    logger.warning("[%s] Store stopped responding; leaving its other categories for the next run", retailer)
                    result.incomplete.append(cat)
                    break
            except RetailerCircuitOpenError as exc:
                logger.warning("[%s] Store stopped responding; leaving its other categories for the next run", retailer)
                result.category_errors.append(f"{cat}: {exc}")
                result.incomplete.append(cat)
                result.items_failed += 1
                break
            except Exception as exc:
                logger.error("[%s] Failed fetching category %s: %s", retailer, cat, exc)
                result.category_errors.append(f"{cat}: {exc}")
                result.items_failed += 1
    finally:
        close_fn = getattr(source, "close", None)
        if callable(close_fn):
            close_fn()
    return result


@dataclass
class IngestionPipelineResult:
    """Full pipeline result returned by `run_ingestion_pipeline`."""

    retailer_outcomes: List[RetailerIngestionOutcome]
    cuelinks_startup: CuelinksStartupReport
    database_report: DatabaseReport
    revalidated: bool = False


#: Above this many changed pages, refreshing everything is simpler than listing them.
MAX_PAGES_PER_REFRESH = 2500


def trigger_web_revalidation(
    settings: Optional[Settings] = None,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    changes: Optional[Tuple[Sequence[Tuple[str, str]], Sequence[str]]] = None,
) -> bool:
    """Optionally ping `POST {NEXT_PUBLIC_SITE_URL}/api/revalidate` when `REVALIDATE_SECRET` is set.

    Network errors and 429/5xx are retried; a 4xx (wrong secret, paused site) won't fix itself.
    With `changes` ((category, slug) pages, categories) only those pages are refreshed, so the rest
    of the site stays cached and the database isn't woken to rebuild pages that didn't change.
    """
    cfg = settings or get_settings()
    if cfg.revalidate_secret is None:
        return False
    secret = cfg.revalidate_secret.get_secret_value().strip()
    if not secret:
        return False

    site_url = cfg.next_public_site_url.rstrip("/")
    url = f"{site_url}/api/revalidate"
    for attempt in range(1, REVALIDATE_ATTEMPTS + 1):
        try:
            resp = httpx.post(
                url,
                headers={"x-revalidate-secret": secret},
                json=_revalidate_payload(secret, changes),
                timeout=20.0,
            )
            if resp.status_code < 400:
                logger.info("[revalidate] Triggered web cache revalidation at %s", url)
                return True
            logger.warning(
                "[revalidate] POST %s returned HTTP %d (non-fatal)",
                url,
                resp.status_code,
            )
            if resp.status_code < 500 and resp.status_code != 429:
                return False
        except Exception as exc:
            logger.warning("[revalidate] Could not reach %s (non-fatal): %s", url, exc)
        if attempt < REVALIDATE_ATTEMPTS:
            sleep_fn(5.0 * attempt)
    return False


def _revalidate_payload(
    secret: str, changes: Optional[Tuple[Sequence[Tuple[str, str]], Sequence[str]]]
) -> dict[str, object]:
    if changes is None:
        return {"secret": secret}
    pages, categories = changes
    if len(pages) > MAX_PAGES_PER_REFRESH:
        return {"secret": secret, "scope": "all"}
    return {
        "secret": secret,
        "scope": "changes",
        "products": [{"category": c, "slug": s} for c, s in pages],
        "categories": list(categories),
    }


def _is_circuit_open(note: Optional[str]) -> bool:
    return bool(note and "Stopping after" in note and "consecutive failures" in note)


def drop_impossible_prices(listings: Sequence[ScrapedListing], retailer: str) -> List[ScrapedListing]:
    """Leave out listings whose price can't be real (it wouldn't fit in the database either)."""
    kept: List[ScrapedListing] = []
    for item in listings:
        if item.price_paise > MAX_PRICE_PAISE:
            logger.warning("[%s] Ignoring impossible price (Rs %d) on %s", retailer, item.price_paise // 100, item.url)
            continue
        kept.append(item)
    return kept


def ingest_retailer(
    conn: psycopg.Connection[object],
    *,
    retailer: RetailerSlug,
    categories: Sequence[CategorySlug],
    targets: TargetsConfig,
    matcher: ProductMatcher,
    cuelinks_client: CuelinksClient,
    retailer_id: int,
    category_ids: dict[str, int],
    brand_ids: dict[str, int],
    fixtures_root: Optional[Path] = None,
    settings: Optional[Settings] = None,
    source: Optional[RetailerSource] = None,
    session: Optional[DbSession] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    fetched: Optional[FetchedStore] = None,
    finalize: bool = True,
) -> RetailerIngestionOutcome:
    """Scrape, match, bulk-upsert, convert affiliate links, and refresh product rollups for one retailer.

    Pass `source` to ingest listings gathered elsewhere (e.g. the targeted lookup job) through the
    exact same matching, upsert, affiliate and rollup steps. Pass `session` so a dropped database
    connection is replaced and the saving step repeated (every write is an upsert, so that's safe);
    what was fetched from the store is kept and not requested again.

    Pass `fetched` (from `fetch_store`, usually in another job) to only save: the store is not
    contacted and the database is used just for the write. With `finalize=False` the shared
    product totals and price history are left for the caller to refresh once at the end.
    """
    cfg = settings or get_settings()
    db = session or DbSession(conn)
    conn = db.conn
    run_id = insert_scrape_run(conn, retailer_id)
    outcome = RetailerIngestionOutcome(
        retailer=retailer,
        run_id=run_id,
        status="RUNNING",
    )

    if fetched is None:
        if source is None:
            source = get_retailer_source(
                retailer,
                targets=targets,
                fixtures_root=fixtures_root,
            )
        # Amazon: hand over the listings we already know so they get re-checked by ASIN (cheap).
        if retailer == "amazon" and hasattr(source, "known_asins") and cfg.amazon_refresh_known:
            try:
                source.known_asins = load_known_amazon_asins(conn, retailer_id, list(categories))
                logger.info(
                    "[amazon] Known listings to refresh: %s",
                    {cat: len(asins) for cat, asins in source.known_asins.items()},
                )
            except Exception as exc:  # never block the run on this
                logger.warning("[amazon] Could not load known ASINs: %s", exc)
        # Fetching can take many minutes (no database writes); keep the connection alive meanwhile
        # so the writes below don't hit a dropped connection.
        keepalive = ConnectionKeepAlive(conn).start()
        try:
            fetched = fetch_store(retailer, categories, targets=targets, source=source)
        finally:
            keepalive.stop()

    outcome.listings = list(fetched.listings)
    outcome.items_found = fetched.items_found
    outcome.items_failed = fetched.items_failed
    outcome.incomplete = list(fetched.incomplete)
    category_errors: List[str] = list(fetched.category_errors)
    notes_seen: List[str] = list(fetched.notes_seen)

    outcome.skipped = not outcome.listings and bool(notes_seen) and all(n.startswith("Skipped:") for n in notes_seen)
    outcome.listings = drop_impossible_prices(outcome.listings, retailer)

    # Step 1: Normalize and match all listings in memory, preparing bulk product upserts
    matched_pairs: List[Tuple[ScrapedListing, MatchOutcome]] = []
    product_upsert_items: List[ProductUpsertItem] = []

    for listing, match_outcome in zip(outcome.listings, matcher.match_listings(outcome.listings), strict=True):
        matched_pairs.append((listing, match_outcome))
        if (
            match_outcome.match_status == "MATCHED"
            and match_outcome.product is not None
            and match_outcome.extraction.brand_slug is not None
        ):
            brand_id = brand_ids.get(match_outcome.extraction.brand_slug)
            cat_id = category_ids.get(listing.category)
            if brand_id is not None and cat_id is not None:
                product_upsert_items.append(
                    ProductUpsertItem(
                        product=match_outcome.product,
                        category_id=cat_id,
                        brand_id=brand_id,
                    )
                )

    base_errors = list(category_errors)
    base_failed = outcome.items_failed
    for attempt in range(1, SAVE_ATTEMPTS + 1):
        try:
            conn = db.ensure_alive()
            category_errors[:] = base_errors
            outcome.items_failed = base_failed
            outcome.items_ok = outcome.matched_count = outcome.review_count = 0
            outcome.unmatched_count = outcome.affiliated_count = outcome.plain_count = 0
            _save_listings(
                conn,
                outcome=outcome,
                retailer=retailer,
                retailer_id=retailer_id,
                category_ids=category_ids,
                matched_pairs=matched_pairs,
                product_upsert_items=product_upsert_items,
                category_errors=category_errors,
                cuelinks_client=cuelinks_client,
                cfg=cfg,
                finalize=finalize,
                fetched=fetched,
            )
            return outcome
        except CONNECTION_ERRORS as exc:
            if not db.can_reconnect or attempt == SAVE_ATTEMPTS:
                raise
            logger.warning(
                "[%s] Database connection dropped while saving (%s); retrying (%d/%d)",
                retailer,
                type(exc).__name__,
                attempt + 1,
                SAVE_ATTEMPTS,
            )
            sleep_fn(SAVE_RETRY_DELAY_SECONDS * attempt)
            db.reconnect()
    return outcome


def _save_listings(
    conn: psycopg.Connection[object],
    *,
    outcome: RetailerIngestionOutcome,
    retailer: RetailerSlug,
    retailer_id: int,
    category_ids: dict[str, int],
    matched_pairs: List[Tuple[ScrapedListing, MatchOutcome]],
    product_upsert_items: List[ProductUpsertItem],
    category_errors: List[str],
    cuelinks_client: CuelinksClient,
    cfg: Settings,
    finalize: bool = True,
    fetched: Optional[FetchedStore] = None,
) -> None:
    """Write one store's matched listings: products, listings, affiliate links, rollups, run status."""
    run_id = outcome.run_id

    # Step 2: Bulk upsert canonical products in chunked psycopg batches
    product_ids_by_key: dict[str, int] = {}
    if product_upsert_items:
        try:
            logger.info(
                "[%s] Executing bulk product upsert (%d matched product refs, chunk_size=%d)...",
                retailer,
                len(product_upsert_items),
                BULK_CHUNK_SIZE,
            )
            product_ids_by_key = bulk_upsert_products(
                conn,
                product_upsert_items,
                chunk_size=BULK_CHUNK_SIZE,
            )
        except CONNECTION_ERRORS:
            raise
        except Exception as exc:
            conn.rollback()
            logger.warning(
                "[%s] Bulk product upsert encountered an error (%s); falling back to row-by-row product upsert",
                retailer,
                exc,
            )
            for p_item in product_upsert_items:
                try:
                    pid = upsert_product(
                        conn,
                        p_item.product,
                        category_id=p_item.category_id,
                        brand_id=p_item.brand_id,
                    )
                    product_ids_by_key[p_item.product.match_key] = pid
                except CONNECTION_ERRORS:
                    raise
                except Exception as row_exc:
                    conn.rollback()
                    category_errors.append(f"product({p_item.product.match_key}): {row_exc}")

    # Step 3: Prepare and execute bulk listing upsert
    listing_upsert_items: List[ListingUpsertItem] = []
    for listing, match_outcome in matched_pairs:
        cat_id = category_ids[listing.category]
        db_product_id: Optional[int] = None
        if match_outcome.match_status == "MATCHED" and match_outcome.product is not None:
            db_product_id = product_ids_by_key.get(
                match_outcome.product.match_key,
                match_outcome.product.id,
            )
        listing_upsert_items.append(
            ListingUpsertItem(
                listing=listing,
                outcome=match_outcome,
                retailer_id=retailer_id,
                category_id=cat_id,
                product_id=db_product_id,
            )
        )

    upserted_rows: List[Tuple[ListingUpsertItem, UpsertedListingRow]] = []
    if listing_upsert_items:
        logger.info(
            "[%s] Executing bulk listing upsert (%d listings, chunk_size=%d)...",
            retailer,
            len(listing_upsert_items),
            BULK_CHUNK_SIZE,
        )
        upserted_rows, bad_rows = bulk_upsert_listings_resilient(
            conn,
            listing_upsert_items,
            chunk_size=BULK_CHUNK_SIZE,
        )
        for bad_item, bad_exc in bad_rows:
            logger.error("[%s] Failed upserting listing %s: %s", retailer, bad_item.listing.url, bad_exc)
            category_errors.append(f"upsert({bad_item.listing.url}): {bad_exc}")
            outcome.items_failed += 1

    # Step 3b: what a complete crawl no longer found is sold out at this store.
    if fetched is not None and fetched.complete:
        outcome.sold_out_count = mark_unlisted_sold_out(
            conn,
            retailer=retailer,
            retailer_id=retailer_id,
            category_ids=[category_ids[c] for c in fetched.complete if c in category_ids],
            seen_urls=[item.url for item in fetched.listings],
        )

    # Step 4: Resolve affiliate links and batch-update in chunks. Each new link is a network call, so
    # a store with many new products leaves the database idle for minutes: keep it alive.
    pending_affiliate_updates: List[Tuple[int, AffiliateResolution]] = []
    affiliate_keepalive = ConnectionKeepAlive(conn).start()
    try:
        _resolve_affiliates(
            outcome=outcome,
            retailer=retailer,
            upserted_rows=upserted_rows,
            pending_affiliate_updates=pending_affiliate_updates,
            cuelinks_client=cuelinks_client,
            cfg=cfg,
        )
    finally:
        affiliate_keepalive.stop()

    if pending_affiliate_updates:
        batch_update_listing_affiliates(conn, pending_affiliate_updates, chunk_size=BULK_CHUNK_SIZE)
    conn.commit()

    if finalize:
        finalize_prices(conn)

    final_status: RunStatusType
    if outcome.items_ok > 0 and outcome.items_failed == 0 and not outcome.incomplete:
        final_status = "SUCCESS"
    elif outcome.items_ok > 0:
        final_status = "PARTIAL"
    elif outcome.items_found == 0 and not category_errors:
        final_status = "PARTIAL"
    else:
        final_status = "FAILED"

    outcome.status = final_status
    outcome.error = "; ".join(category_errors[:5]) if category_errors else None
    finish_scrape_run(
        conn,
        run_id,
        status=final_status,
        items_found=outcome.items_found,
        items_ok=outcome.items_ok,
        items_failed=outcome.items_failed,
        error=outcome.error,
    )


def finalize_prices(conn: psycopg.Connection[object]) -> None:
    """Refresh every product's cheapest price and store count, and today's price history."""
    refresh_product_rollups(conn)
    # Daily price history for charts and price alerts (no-op before the web migration).
    try:
        record_price_snapshots(conn)
    except CONNECTION_ERRORS:
        raise
    except psycopg.Error as exc:  # never fail a scrape because of history
        conn.rollback()
        logger.warning("Price snapshot failed: %s", exc)


def _resolve_affiliates(
    *,
    outcome: RetailerIngestionOutcome,
    retailer: RetailerSlug,
    upserted_rows: List[Tuple[ListingUpsertItem, UpsertedListingRow]],
    pending_affiliate_updates: List[Tuple[int, AffiliateResolution]],
    cuelinks_client: CuelinksClient,
    cfg: Settings,
) -> None:
    """Work out each listing's affiliate link (no database access) and count the results."""
    for l_item, upserted in upserted_rows:
        listing = l_item.listing
        match_outcome = l_item.outcome
        db_product_id = l_item.product_id

        if match_outcome.match_status == "MATCHED" and db_product_id is not None:
            outcome.matched_count += 1
            direct_candidate = build_direct_retailer_affiliate_url(
                retailer,
                listing.url,
                cfg,
            )
            needs_affiliate_refresh = is_affiliate_stale(
                upserted.affiliate_url,
                upserted.affiliate_checked_at,
            ) or (
                direct_candidate is not None
                and upserted.affiliate_url != direct_candidate.affiliate_url
                and upserted.affiliate_provider != "CUELINKS"
            )

            if needs_affiliate_refresh:
                resolution = cuelinks_client.resolve_listing_affiliate_link(
                    retailer=retailer,
                    clean_url=listing.url,
                    product_id=db_product_id,
                    category=listing.category,
                )
                # A failed Cuelinks call leaves the listing as it was (unchecked), so it is retried.
                if not (resolution.cuelinks_error and not resolution.affiliate_url):
                    pending_affiliate_updates.append((upserted.listing_id, resolution))
                is_affiliated = bool(resolution.affiliated and resolution.affiliate_url)
            else:
                is_affiliated = bool(upserted.affiliated and upserted.affiliate_url)

            if is_affiliated:
                outcome.affiliated_count += 1
            else:
                outcome.plain_count += 1
        elif match_outcome.match_status == "REVIEW":
            outcome.review_count += 1
            direct_candidate = (
                build_direct_retailer_affiliate_url(retailer, listing.url, cfg)
                if cfg.retailer_affiliate_preference.get(retailer) == "direct_then_cuelinks"
                else None
            )
            if direct_candidate is not None and direct_candidate.affiliate_url:
                if upserted.affiliate_url != direct_candidate.affiliate_url:
                    pending_affiliate_updates.append((upserted.listing_id, direct_candidate))
                outcome.affiliated_count += 1
            else:
                outcome.plain_count += 1
        else:
            outcome.unmatched_count += 1
            outcome.plain_count += 1

        outcome.items_ok += 1


def run_ingestion_pipeline(
    *,
    retailers: Optional[Sequence[RetailerSlug]] = None,
    categories: Optional[Sequence[CategorySlug]] = None,
    use_fixtures: bool = False,
    settings: Optional[Settings] = None,
    conn: Optional[psycopg.Connection[object]] = None,
) -> IngestionPipelineResult:
    """Execute the full Phase 5 ingestion pipeline across requested retailers and categories."""
    cfg = settings or get_settings()
    targets = load_targets()
    target_retailers: List[RetailerSlug] = (
        list(retailers)
        if retailers is not None
        else [cast(RetailerSlug, r) for r in SCRAPER_CLASSES]
    )
    target_categories: List[CategorySlug] = (
        list(categories) if categories is not None else list(ALL_CATEGORIES)
    )
    fixtures_root = (SCRAPER_DIR / "tests" / "fixtures") if use_fixtures else None
    cuelinks_fixtures = (fixtures_root / "cuelinks") if fixtures_root is not None else None

    def _run(db: DbSession) -> IngestionPipelineResult:
        db_conn = db.conn
        refs = ensure_reference_data(db_conn)
        abandoned = close_abandoned_runs(db_conn)
        if abandoned:
            logger.info("[db] Closed %d earlier run(s) that never finished", abandoned)
        existing_products = load_existing_products(db_conn)
        matcher = ProductMatcher(existing_products=existing_products)

        with CuelinksClient(
            settings=cfg,
            fixtures_dir=cuelinks_fixtures,
        ) as cuelinks_client:
            startup_report = cuelinks_client.startup_check(retailers=target_retailers)
            outcomes: List[RetailerIngestionOutcome] = []

            for r_slug in target_retailers:
                # One store's problem must never stop the stores after it.
                try:
                    retailer_id = refs.retailers[r_slug]
                    r_outcome = ingest_retailer(
                        db.ensure_alive(),
                        retailer=r_slug,
                        categories=target_categories,
                        targets=targets,
                        matcher=matcher,
                        cuelinks_client=cuelinks_client,
                        retailer_id=retailer_id,
                        category_ids=refs.categories,
                        brand_ids=refs.brands,
                        fixtures_root=fixtures_root,
                        settings=cfg,
                        session=db,
                    )
                except Exception as exc:
                    logger.exception("[%s] Store failed; continuing with the next one", r_slug)
                    r_outcome = RetailerIngestionOutcome(
                        retailer=r_slug, run_id=0, status="FAILED", error=f"{type(exc).__name__}: {exc}"
                    )
                    try:
                        db.conn.rollback()
                    except psycopg.Error:
                        pass
                outcomes.append(r_outcome)

        # Show shoppers whatever was saved, even when one store failed.
        revalidated = trigger_web_revalidation(cfg) if any(o.items_ok for o in outcomes) else False
        db_report = fetch_database_report(db.ensure_alive())
        return IngestionPipelineResult(
            retailer_outcomes=outcomes,
            cuelinks_startup=startup_report,
            database_report=db_report,
            revalidated=revalidated,
        )

    if conn is not None:
        return _run(DbSession(conn))

    session = DbSession(open_connection(cfg), opener=lambda: open_connection(cfg))
    try:
        return _run(session)
    finally:
        logger.info("Closing active database pool connection cleanly")
        session.close()
