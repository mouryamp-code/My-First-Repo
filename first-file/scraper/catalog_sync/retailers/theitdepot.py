"""TheITDepot, Chennai (https://www.theitdepot.com). OpenCart category pages.

Read from its category pages, 12 products a page, following `?page=N` (allowed by its robots.txt,
which only forbids sort, limit and filter links). One product can sit under several category paths,
so products are told apart by their product number and keep the first address seen.
"""

from __future__ import annotations

import re
from typing import ClassVar
from urllib.parse import quote, urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from catalog_sync.config import CategorySlug, RetailerSlug
from catalog_sync.normalize.text import parse_price_paise
from catalog_sync.retailers.base import ScrapedListing
from catalog_sync.retailers.platforms import _PlatformSource

BASE_URL = "https://www.theitdepot.com"


def _clean_url(url: str) -> str:
    """Store addresses with spaces and brackets in them, encoded once and consistently."""
    return quote(url, safe=":/?=&%_,-.~()")


class TheITDepotScraper(_PlatformSource):
    slug: RetailerSlug = "theitdepot"
    name: str = "TheITDepot"
    base_url: str = BASE_URL
    FULL_CATALOG: ClassVar[bool] = True
    MAX_PAGES: ClassVar[int] = 60
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["Processor"],
        "gpu": ["Graphic_Card/Nvidia", "Graphic_Card/Radeon", "Graphic_Card"],
        "motherboard": ["Motherboard"],
        "ram": ["Memory/DDR5_Memory", "Memory/DDR4_Memory"],
        "psu": ["Power_Supply (PSU)"],
        "case": ["Cabinet (Case)"],
        "ssd": ["All_Storage/Solid_State_Drive_(SSD)/Internal_SSD"],
        "hdd": ["All_Storage/Internal_HDD"],
        "cooler": [
            "Cooling_system/AIO_Liquid_Cooling_Kit",
            "Cooling_system/ARGB_Air_coolers",
            "Cooling_system/RGB_Air_Coolers",
            "Cooling_system/LED_Air_Cooler",
            "Cooling_system/Non_LED_Air_coolers",
            "Cooling_system/Low_Profile_Air_cooler",
            "Cooling_system/CPU_Fans_and_Heatsink",
        ],
        "fan": ["Cabinet (Case)/Accessories/Case_Fans", "Cooling_system/Cooling_accessories/Cooling_Fans"],
        "monitor": ["Monitor"],
        "keyboard": ["GamingProducts/GamingKeyboard", "Brand_Accessories/Keyboards"],
        "mouse": ["GamingProducts/GamingMouse", "Brand_Accessories/Mice"],
        "headset": ["GamingProducts/GamingHeadset", "Brand_Accessories/Headphones"],
        "controller": ["GamingProducts/GamePads", "GamingProducts/Joysticks"],
    }
    EXTRA_SKIP: ClassVar[dict[CategorySlug, re.Pattern[str]]] = {
        "case": re.compile(r"\b(?:fans?|fan\s*hub|controller|riser|bracket|cable|kit|stand|holder|dust\s*filter)\b", re.I),
        "ram": re.compile(r"\b(?:laptop|notebook|so-?dimm)\b", re.I),
        "keyboard": re.compile(r"\b(?:combo|mouse)\b", re.I),
        "monitor": re.compile(r"\bmonitor\s+(?:arm|stand|mount)\b", re.I),
        "headset": re.compile(r"\b(?:in[-\s]?ear|earbuds?|tws|neckband)\b", re.I),
    }

    def __init__(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
        super().__init__(*args, **kwargs)
        self._seen_ids: dict[CategorySlug, set[str]] = {}

    @classmethod
    def parse_category_html(cls, page_html: str, category: CategorySlug) -> tuple[list[ScrapedListing], int, bool]:
        tree = HTMLParser(page_html)
        listings: list[ScrapedListing] = []
        skipped = 0
        for card in tree.css("div.product-layout"):
            classes = (card.attributes.get("class") or "").split()
            link = card.css_first(".name a")
            if link is None:
                continue
            title = " ".join(link.text(strip=True).split())
            href = _clean_url(urljoin(BASE_URL, (link.attributes.get("href") or "").strip()))
            if not title or not href or cls._skip_title(title, category):
                skipped += 1
                continue
            price_node = card.css_first(".price-new") or card.css_first(".price-normal") or card.css_first(".price")
            old_node = card.css_first(".price-old")
            price_paise = parse_price_paise(price_node.text(strip=True)) if price_node is not None else None
            if not price_paise:
                skipped += 1
                continue
            mrp_paise = parse_price_paise(old_node.text(strip=True)) if old_node is not None else None
            brand_node = card.css_first(".stat-1 a")
            img = card.css_first("img.img-first") or card.css_first("img")
            image_url = None
            if img is not None:
                src = (img.attributes.get("data-src") or img.attributes.get("src") or "").strip()
                if src and not src.startswith("data:"):
                    image_url = _clean_url(urljoin(BASE_URL, src))
            listings.append(
                ScrapedListing(
                    retailer=cls.slug,
                    category=category,
                    url=href,
                    external_id=card.attributes.get("data-product-id") or None,
                    raw_title=title,
                    raw_brand=brand_node.text(strip=True) if brand_node is not None else None,
                    price_paise=price_paise,
                    mrp_paise=mrp_paise if mrp_paise and mrp_paise > price_paise else None,
                    in_stock="out-of-stock" not in classes,
                    image_url=image_url,
                )
            )
        has_more = tree.css_first("ul.pagination a.next") is not None
        return listings, skipped, has_more

    def _fetch_page(self, category: CategorySlug, route: str, page: int):  # type: ignore[override]
        url = _clean_url(f"{BASE_URL}/{route}") + (f"?page={page}" if page > 1 else "")
        resp = self.fetcher.get(url, extra_headers={"Accept": "text/html"})
        if resp.status_code == 404:
            return [], 0, False
        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}")
        listings, skipped, has_more = self.parse_category_html(resp.text, category)
        seen = self._seen_ids.setdefault(category, set())
        fresh = []
        for item in listings:
            key = item.external_id or item.url
            if key not in seen:
                seen.add(key)
                fresh.append(item)
        return fresh, skipped, has_more

    def _load_fixture(self, category: CategorySlug) -> list[ScrapedListing]:
        path = self.fixtures_dir / f"{category}_category.html"  # type: ignore[operator]
        if not path.exists():
            return []
        listings, skipped, _ = self.parse_category_html(path.read_text(encoding="utf-8"), category)
        self.last_skipped_counts[category] = skipped
        return listings
