"""Modx Computers (https://modxcomputers.com). Category pages with schema.org Product data.

Each category page carries a standard Product block for the first 30 products it shows. More
products load from the store's `/api/`, which its robots.txt forbids, so that is never used. To
cover more than 30 per category, the narrower pages the store itself links (Intel/AMD, DDR4/DDR5,
wired/wireless and brand pages) are read too; one request per page, products told apart by address.

Stock: category pages call every product "InStock", sold out or not (and sold-out ones often carry
a made-up price). Only the product's own page tells the truth, so each product is confirmed there
before it is saved. To go easy on the store, a run confirms half of the products (each one twice a
day) and leaves the other half out, which keeps what was last confirmed for them.
"""

from __future__ import annotations

import json
import logging
import re
import zlib
from typing import Any, ClassVar

from catalog_sync.config import CategorySlug, RetailerSlug
from catalog_sync.retailers.base import ScrapedListing
from catalog_sync.retailers.platforms import _PlatformSource
from catalog_sync.retailers.vijaysales import current_shard

logger = logging.getLogger(__name__)

BASE_URL = "https://modxcomputers.com"
_PRODUCT_START = re.compile(r'\{"@context":\s*"https?://schema\.org",\s*"@type":\s*"Product"')

#: A run confirms one part out of this many.
STOCK_PARTS = 2

_BRAND_KEYBOARDS = ["razer", "logitech", "hyperx", "redragon", "corsair", "ant-esports", "cosmicbyte"]


def product_blocks(page: str) -> list[dict[str, Any]]:
    """Every schema.org Product object written into the page."""
    decoder = json.JSONDecoder()
    found: list[dict[str, Any]] = []
    for m in _PRODUCT_START.finditer(page):
        try:
            obj, _end = decoder.raw_decode(page, m.start())
        except ValueError:
            continue
        if isinstance(obj, dict):
            found.append(obj)
    return found


def stock_part(url: str) -> int:
    """Which part a product belongs to; always the same for the same address."""
    return zlib.crc32(url.rstrip("/").encode()) % STOCK_PARTS


def product_page_stock(page: str, url: str) -> bool:
    """Whether the product's own page says it can be bought."""
    for block in product_blocks(page):
        offers = block.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0] if offers else {}
        address = str(offers.get("url") or block.get("url") or "")
        availability = str(offers.get("availability") or "").lower()
        if address.rstrip("/") == url.rstrip("/") and availability:
            return availability.endswith("instock")
    raise RuntimeError("no stock on product page (blocked or layout changed)")


class ModxScraper(_PlatformSource):
    slug: RetailerSlug = "modx"
    name: str = "Modx Computers"
    base_url: str = BASE_URL
    FULL_CATALOG: ClassVar[bool] = True
    MAX_PAGES: ClassVar[int] = 1  # one page per route: the rest needs the forbidden API
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["pc-components/processor", "pc-components/processor/intel-processor", "pc-components/processor/amd-processor"],
        "gpu": ["pc-components/graphics-card"],
        "motherboard": [
            "pc-components/motherboard",
            "pc-components/motherboard/intel-motherboard",
            "pc-components/motherboard/amd-motherboard",
        ],
        "ram": ["pc-components/ram", "pc-components/ram/ddr5-memory", "pc-components/ram/ddr4-memory"],
        "psu": ["pc-components/power-supply"],
        "case": ["pc-components/cabinets"],
        "ssd": ["pc-components/internal-ssd"],
        "hdd": ["pc-components/hard-drive"],
        "cooler": ["pc-components/cpu-cooler", "pc-components/cpu-cooler/air-cooler", "pc-components/cpu-cooler/aio-liquid-cooler"],
        "fan": ["pc-components/case-fans"],
        "monitor": ["peripherals/monitor"],
        "keyboard": ["peripherals/keyboard", "wired-gaming-keyboard", "wireless-gaming-keyboard"]
        + [f"{b}-gaming-keyboard" for b in _BRAND_KEYBOARDS],
        "mouse": ["peripherals/mouse", "wired-gaming-mouse", "wireless-gaming-mouse"]
        + [f"{b}-gaming-mouse" for b in _BRAND_KEYBOARDS],
        "headset": ["peripherals/headset"],
        "controller": ["peripherals/controller", "claw-controllers", "ant-esports-controllers", "cosmic-byte-controllers"],
    }
    EXTRA_SKIP: ClassVar[dict[CategorySlug, re.Pattern[str]]] = {
        "ram": re.compile(r"\b(?:laptop|notebook|so-?dimm)\b", re.I),
        "monitor": re.compile(r"\bmonitor\s+(?:arm|stand|mount)\b", re.I),
        "mouse": re.compile(r"\bmouse\s*(?:pad|mat)\b", re.I),
    }

    @classmethod
    def parse_category_page(cls, page: str, category: CategorySlug) -> tuple[list[ScrapedListing], int]:
        listings: list[ScrapedListing] = []
        skipped = 0
        for block in product_blocks(page):
            offers = block.get("offers") or {}
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            title = " ".join(str(block.get("name") or "").split())
            url = str(offers.get("url") or block.get("url") or "").strip()
            if not title or not url.startswith(BASE_URL + "/product/") or cls._skip_title(title, category):
                skipped += 1
                continue
            try:
                price_paise = int(round(float(str(offers.get("price"))) * 100))
            except (TypeError, ValueError):
                skipped += 1
                continue
            if price_paise <= 0:
                skipped += 1
                continue
            images = block.get("image")
            image = images[0] if isinstance(images, list) and images else images if isinstance(images, str) else None
            brand = block.get("brand")
            brand_name = brand.get("name") if isinstance(brand, dict) else brand if isinstance(brand, str) else None
            listings.append(
                ScrapedListing(
                    retailer=cls.slug,
                    category=category,
                    url=url,
                    external_id=str(block.get("sku") or "") or None,
                    raw_title=title,
                    raw_brand=str(brand_name) if brand_name else None,
                    price_paise=price_paise,
                    in_stock="instock" in str(offers.get("availability") or "").lower(),
                    image_url=str(image) if image else None,
                )
            )
        return listings, skipped

    def _fetch_page(self, category: CategorySlug, route: str, page: int):  # type: ignore[override]
        resp = self.fetcher.get(f"{BASE_URL}/product-category/{route}/", extra_headers={"Accept": "text/html"})
        if resp.status_code == 404:
            return [], 0, False
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")
        listings, skipped = self.parse_category_page(resp.text, category)
        if not listings and not skipped:
            raise RuntimeError("no product data on page (blocked or layout changed)")
        return listings, skipped, False

    def _fetch_live(self, category: CategorySlug, want: int) -> list[ScrapedListing]:
        part = current_shard() % STOCK_PARTS
        confirmed: list[ScrapedListing] = []
        failed = 0
        for item in super()._fetch_live(category, want):
            if stock_part(item.url) != part:
                continue
            if item.in_stock:
                try:
                    item = item.model_copy(update={"in_stock": self._really_in_stock(item.url)})
                except Exception as exc:
                    # Unknown stock is never saved as "in stock": the last confirmed state stays.
                    failed += 1
                    self.last_category_notes[category] = f"stock check: {exc}"
                    logger.warning("[modx] Stock check failed for %s: %s", item.url, exc)
                    if "Stopping after" in str(exc):
                        break
                    continue
            confirmed.append(item)
        logger.info(
            "[modx] %s: %d confirmed, %d of them sold out, %d checks failed",
            category, len(confirmed), sum(not i.in_stock for i in confirmed), failed,
        )
        return confirmed

    def _really_in_stock(self, url: str) -> bool:
        # The page's data without its HTML shell: the same address, a much smaller answer. Saved
        # addresses have no final slash; asking with it saves a redirect.
        resp = self.fetcher.get(url.rstrip("/") + "/", extra_headers={"RSC": "1", "Accept": "*/*"})
        if resp.status_code in (404, 410):
            return False
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")
        return product_page_stock(resp.text, url)

    def _load_fixture(self, category: CategorySlug) -> list[ScrapedListing]:
        path = self.fixtures_dir / f"{category}_category.html"  # type: ignore[operator]
        if not path.exists():
            return []
        listings, skipped = self.parse_category_page(path.read_text(encoding="utf-8"), category)
        self.last_skipped_counts[category] = skipped
        return listings
