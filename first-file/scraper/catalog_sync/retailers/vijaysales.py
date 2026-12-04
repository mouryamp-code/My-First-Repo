"""Vijay Sales peripherals (https://www.vijaysales.com), read the way its robots.txt allows.

Its category pages build their product lists in the browser from an API whose robots.txt forbids
crawlers (`vsprod.vijaysales.com`: `Disallow: /`), so that API is never used. Instead:

1. its sitemap (`products-sitemap.xml`, listed in robots.txt) gives every product page address;
2. peripherals are picked out by the words in each address (mouse, keyboard, headset, controller);
3. each product page carries a standard schema.org `Product` block with the name, brand, price and
   stock, which is what is read.

Each product page is read once a day: the four daily batches each take a quarter of the products
(by product number), so a run makes about 50 requests. Links earn through the Cuelinks Vijay Sales
campaign (see affiliate/cuelinks.py).
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from catalog_sync.config import CategorySlug, RetailerSlug, TargetsConfig
from catalog_sync.fetch.http import HttpFetcher
from catalog_sync.retailers.base import RetailerSource, ScrapedListing
from catalog_sync.retailers.platforms import should_skip_title

logger = logging.getLogger(__name__)

BASE_URL = "https://www.vijaysales.com"
SITEMAP_URL = f"{BASE_URL}/products-sitemap.xml"
SHARDS = 4  # one quarter of the products per batch: each product is read once a day

_PRODUCT_URL_RE = re.compile(r"^https://www\.vijaysales\.com/p/(?:P?\d+/)?(\d+)/([a-z0-9-]+)$")
#: Words in the product address that put it in a category (checked in this order).
URL_RULES: dict[CategorySlug, re.Pattern[str]] = {
    "controller": re.compile(r"\b(?:controller|gamepad|dualsense|dual-sense|joystick)\b"),
    "headset": re.compile(r"\bheadset\b|\bgaming-(?:headphone|headphones)\b"),
    "keyboard": re.compile(r"\bkeyboard\b"),
    "mouse": re.compile(r"\bmouse\b"),
}
#: Things these words also catch that aren't the product itself.
_NOT_THE_PRODUCT = re.compile(
    r"\b(?:combo|mouse-pad|mousepad|mouse-mat|cover|case|skin|stand|charging|charger|cable|adapter|"
    r"ipad|tablet|keyboard-folio|for-ipad|tv-remote|remote-control|store-display-unit|display-unit|demo)\b"
)
_DEMO_UNIT = re.compile(r"(?i)\b(?:store )?display unit\b|\bdemo unit\b")
_MRP_RE = re.compile(r"(?i)M\.?R\.?P[^₹]{0,40}₹\s?([\d,]+)")


def shard_of(product_number: str) -> int:
    return int(product_number) % SHARDS


def current_shard(now: datetime | None = None) -> int:
    """Which quarter of the products this batch reads.

    The batch says which of its four daily slots it is (VIJAYSALES_SHARD), so a batch GitHub starts
    late still reads its own quarter; otherwise (manual runs) it goes by the UTC hour.
    """
    raw = os.environ.get("VIJAYSALES_SHARD", "").strip()
    if raw.isdigit():
        return int(raw) % SHARDS
    return ((now or datetime.now(UTC)).hour // 6) % SHARDS


def pick_products(sitemap_xml: str) -> dict[CategorySlug, list[tuple[str, str]]]:
    """(product number, url) of every peripheral in the sitemap, by category."""
    out: dict[CategorySlug, list[tuple[str, str]]] = {c: [] for c in URL_RULES}
    seen: set[str] = set()
    for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", sitemap_xml):
        m = _PRODUCT_URL_RE.match(html.unescape(loc).strip())
        if not m or m.group(1) in seen:
            continue
        number, slug = m.group(1), m.group(2)
        if _NOT_THE_PRODUCT.search(slug):
            continue
        for category, rule in URL_RULES.items():
            if rule.search(slug):
                out[category].append((number, m.group(0)))
                seen.add(number)
                break
    return out


def _product_block(page: str) -> dict[str, Any] | None:
    for m in re.finditer(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(m.group(1))
        except (json.JSONDecodeError, ValueError):
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and str(item.get("@type", "")).lower() == "product":
                return item
    return None


def parse_product_page(page: str, url: str, category: CategorySlug) -> ScrapedListing | None:
    """The listing on one product page, or None if it isn't a usable product."""
    block = _product_block(page)
    if block is None:
        raise RuntimeError("no product data on page (blocked or layout changed)")
    title = html.unescape(str(block.get("name") or "")).strip()
    if not title or should_skip_title(title, category) or _DEMO_UNIT.search(title):
        return None
    offers = block.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    raw_price = offers.get("price") or offers.get("lowPrice")
    try:
        price_paise = int(round(float(str(raw_price)) * 100))
    except (TypeError, ValueError):
        return None
    if price_paise <= 0:
        return None
    mrp_paise = None
    mrp = _MRP_RE.search(page)
    if mrp:
        try:
            mrp_paise = int(mrp.group(1).replace(",", "")) * 100
        except ValueError:
            mrp_paise = None
    brand = block.get("brand")
    brand_name = brand.get("name") if isinstance(brand, dict) else brand if isinstance(brand, str) else None
    # No image: Vijay Sales serves product images from a host whose robots.txt forbids crawlers.
    number = _PRODUCT_URL_RE.match(url)
    return ScrapedListing(
        retailer="vijaysales",
        category=category,
        url=url,
        external_id=number.group(1) if number else (str(block.get("sku") or "") or None),
        raw_title=title,
        raw_brand=str(brand_name) if brand_name else None,
        price_paise=price_paise,
        mrp_paise=mrp_paise if mrp_paise and mrp_paise > price_paise else None,
        in_stock="instock" in str(offers.get("availability") or "").lower().replace(" ", ""),
        image_url=None,
        source_fields={"sku": block.get("sku")},
    )


class VijaySalesScraper(RetailerSource):
    """Vijay Sales mice, keyboards, headsets and controllers from its sitemap and product pages."""

    slug: RetailerSlug = "vijaysales"
    name: str = "Vijay Sales"
    base_url: str = BASE_URL
    supported_categories: tuple[CategorySlug, ...] = tuple(URL_RULES)

    def __init__(
        self,
        targets: TargetsConfig | None = None,
        fetcher: HttpFetcher | None = None,
        fixtures_dir: Path | None = None,
        shard: int | None = None,
    ) -> None:
        super().__init__(targets=targets)
        self._external_fetcher = fetcher is not None
        self.fetcher = fetcher or HttpFetcher(retailer=self.slug, allow_browser_fallback=False, honor_robots=True)
        self.fixtures_dir = fixtures_dir
        self.shard = current_shard() if shard is None else shard
        self._products: dict[CategorySlug, list[tuple[str, str]]] | None = None

    def close(self) -> None:
        if not self._external_fetcher:
            self.fetcher.close()

    def _all_products(self) -> dict[CategorySlug, list[tuple[str, str]]]:
        if self._products is None:
            resp = self.fetcher.get(SITEMAP_URL, extra_headers={"Accept": "application/xml,text/xml"})
            if resp.status_code != 200:
                raise RuntimeError(f"sitemap HTTP {resp.status_code}")
            self._products = pick_products(resp.text)
            logger.info("[vijaysales] Sitemap peripherals: %s (reading quarter %d today)",
                        {c: len(v) for c, v in self._products.items()}, self.shard)
        return self._products

    def fetch_category(
        self,
        category: CategorySlug,
        quota: int | None = None,
        seeds: list[str] | None = None,
    ) -> list[ScrapedListing]:
        if category not in URL_RULES:
            return []
        if self.fixtures_dir is not None:
            return []
        try:
            todo = [(n, u) for n, u in self._all_products()[category] if shard_of(n) == self.shard]
        except Exception as exc:
            self.last_category_notes[category] = f"sitemap: {exc}"
            raise
        found: list[ScrapedListing] = []
        skipped = 0
        for _number, url in todo:
            try:
                resp = self.fetcher.get(url, extra_headers={"Accept": "text/html"})
                if resp.status_code == 404:
                    skipped += 1  # removed since the sitemap was made
                    continue
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                item = parse_product_page(resp.text, url, category)
            except Exception as exc:
                self.last_category_notes[category] = f"{url.split('vijaysales.com', 1)[-1][:60]}: {exc}"
                logger.warning("[vijaysales] %s failed: %s", url.split("vijaysales.com", 1)[-1][:60], exc)
                if "Stopping after" in str(exc):
                    break
                continue
            if item is None:
                skipped += 1
            else:
                found.append(item)
        self.last_skipped_counts[category] = skipped
        return found
