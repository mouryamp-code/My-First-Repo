"""Batched runs: read every store in parallel without the database, then save everything at once.

The database is billed for every hour it is awake and only sleeps after 5 quiet minutes. Scraping
one store at a time with the database connected all through (as the old jobs did) kept it awake
for most of the day. A batch instead:

1. `fetch_to_file`: each GitHub job reads one or two stores and writes what it found to a file.
   No database at all (Amazon only reads its known product IDs at the start, in a few seconds).
2. `save_files`: one job reads all those files, opens the database once, saves every store,
   refreshes the cheapest prices and price history once, and tells the website exactly which
   product pages changed, so everything else stays cached.
"""

from __future__ import annotations

import gzip
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import List, Optional, Tuple

import psycopg

from catalog_sync.affiliate.cuelinks import CuelinksClient
from catalog_sync.config import (
    CategorySlug,
    RetailerSlug,
    Settings,
    get_settings,
    load_targets,
)
from catalog_sync.db import (
    DatabaseReport,
    DbSession,
    changed_pages,
    close_abandoned_runs,
    ensure_reference_data,
    fetch_database_report,
    load_existing_products,
    load_known_amazon_asins,
    offer_fingerprints,
    open_connection,
)
from catalog_sync.ingest import (
    FetchedStore,
    RetailerIngestionOutcome,
    fetch_store,
    finalize_prices,
    ingest_retailer,
    trigger_web_revalidation,
)
from catalog_sync.normalize.matcher import ProductMatcher
from catalog_sync.retailers import get_retailer_source

logger = logging.getLogger(__name__)

FILE_VERSION = 1


def _known_amazon_asins(cfg: Settings, categories: Sequence[CategorySlug]) -> dict[str, list[str]]:
    """Amazon re-checks known products by ID: read them in one short query, then disconnect."""
    from catalog_sync.targeted_db import retailer_ids

    conn = open_connection(cfg)
    try:
        rid = retailer_ids(conn).get("amazon")
        if rid is None:
            return {}
        known = load_known_amazon_asins(conn, rid, list(categories))
        conn.rollback()
        return known
    finally:
        conn.close()


def fetch_to_file(
    retailers: Sequence[RetailerSlug],
    categories: Sequence[CategorySlug],
    out: Path,
    *,
    settings: Optional[Settings] = None,
) -> List[FetchedStore]:
    """Read the given stores (one after another) and write what they returned to `out`."""
    cfg = settings or get_settings()
    targets = load_targets()
    stores: List[FetchedStore] = []
    for retailer in retailers:
        try:
            source = get_retailer_source(retailer, targets=targets)
            if retailer == "amazon" and hasattr(source, "known_asins") and cfg.amazon_refresh_known:
                try:
                    source.known_asins = _known_amazon_asins(cfg, categories)
                    logger.info("[amazon] Known listings to refresh: %s", {c: len(a) for c, a in source.known_asins.items()})
                except Exception as exc:  # never block the run on this
                    logger.warning("[amazon] Could not load known ASINs: %s", exc)
            fetched = fetch_store(retailer, categories, targets=targets, source=source)
        except Exception as exc:
            logger.exception("[%s] Fetch failed", retailer)
            fetched = FetchedStore(
                retailer=retailer, categories=list(categories), items_failed=1, category_errors=[f"fetch: {type(exc).__name__}: {exc}"]
            )
        logger.info("[%s] Fetched %d listings (%d problems)", retailer, len(fetched.listings), len(fetched.category_errors))
        stores.append(fetched)

    payload = {
        "version": FILE_VERSION,
        "fetched_at": datetime.now(UTC).isoformat(),
        "stores": [s.to_json() for s in stores],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wt", encoding="utf-8") as fh:
        json.dump(payload, fh)
    return stores


def read_files(paths: Sequence[Path]) -> List[FetchedStore]:
    """All stores from the fetch files, in a stable order (a store fetched twice keeps the latest)."""
    by_retailer: dict[str, Tuple[str, FetchedStore]] = {}
    for path in sorted(paths):
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as fh:  # type: ignore[operator]
            data = json.load(fh)
        if data.get("version") != FILE_VERSION:
            raise ValueError(f"{path.name}: unsupported fetch file version {data.get('version')!r}")
        stamp = str(data.get("fetched_at") or "")
        for raw in data.get("stores") or []:
            store = FetchedStore.from_json(raw)
            prev = by_retailer.get(store.retailer)
            if prev is None or stamp >= prev[0]:
                by_retailer[store.retailer] = (stamp, store)
    return [by_retailer[r][1] for r in sorted(by_retailer)]


@dataclass
class BatchSaveResult:
    outcomes: List[RetailerIngestionOutcome] = field(default_factory=list)
    changed_products: List[Tuple[str, str]] = field(default_factory=list)
    changed_categories: List[str] = field(default_factory=list)
    revalidated: bool = False
    database_report: Optional[DatabaseReport] = None


def save_stores(
    stores: Sequence[FetchedStore],
    *,
    settings: Optional[Settings] = None,
    conn: Optional[psycopg.Connection[object]] = None,
    revalidate: bool = True,
) -> BatchSaveResult:
    """Save every fetched store in one database session, then refresh only the changed pages."""
    cfg = settings or get_settings()
    result = BatchSaveResult()
    session = DbSession(conn) if conn is not None else DbSession(open_connection(cfg), opener=lambda: open_connection(cfg))
    try:
        db_conn = session.conn
        refs = ensure_reference_data(db_conn)
        abandoned = close_abandoned_runs(db_conn)
        if abandoned:
            logger.info("[db] Closed %d earlier run(s) that never finished", abandoned)
        before = offer_fingerprints(db_conn)
        matcher = ProductMatcher(existing_products=load_existing_products(db_conn))
        targets = load_targets()

        with CuelinksClient(settings=cfg) as cuelinks:
            cuelinks.startup_check(retailers=[s.retailer for s in stores])
            for store in stores:
                # One store's problem must never stop the stores after it.
                try:
                    outcome = ingest_retailer(
                        session.ensure_alive(),
                        retailer=store.retailer,
                        categories=store.categories,
                        targets=targets,
                        matcher=matcher,
                        cuelinks_client=cuelinks,
                        retailer_id=refs.retailers[store.retailer],
                        category_ids=refs.categories,
                        brand_ids=refs.brands,
                        settings=cfg,
                        session=session,
                        fetched=store,
                        finalize=False,
                    )
                except Exception as exc:
                    logger.exception("[%s] Save failed; continuing with the next store", store.retailer)
                    outcome = RetailerIngestionOutcome(
                        retailer=store.retailer, run_id=0, status="FAILED", error=f"{type(exc).__name__}: {exc}"
                    )
                    try:
                        session.conn.rollback()
                    except psycopg.Error:
                        pass
                result.outcomes.append(outcome)

        conn_now = session.ensure_alive()
        finalize_prices(conn_now)
        after = offer_fingerprints(conn_now)
        result.changed_products, result.changed_categories = changed_pages(before, after)
        logger.info(
            "[batch] %d product pages changed in %d categories",
            len(result.changed_products),
            len(result.changed_categories),
        )
        result.database_report = fetch_database_report(conn_now)
    finally:
        if conn is None:
            session.close()

    if revalidate and any(o.items_ok for o in result.outcomes):
        result.revalidated = trigger_web_revalidation(
            cfg, changes=(result.changed_products, result.changed_categories)
        )
    return result
