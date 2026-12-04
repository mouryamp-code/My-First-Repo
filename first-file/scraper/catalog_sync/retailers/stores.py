"""Store definitions built on the shared platform adapters in `platforms.py`.

Routes were taken from each store's own category listing (Shopify `/collections.json`,
WooCommerce Store API categories, or the category menu). Routes are tried in order until the
category quota is filled, so the most specific collection goes first.
"""

from __future__ import annotations

import re
from typing import ClassVar

from catalog_sync.config import CategorySlug, RetailerSlug
from catalog_sync.retailers.platforms import (
    ShopifyJsonSource,
    WooCategoryHtmlSource,
    WooStoreApiSource,
)


class PCStudioScraper(WooStoreApiSource):
    """PC Studio, Bengaluru (https://www.pcstudio.in). WooCommerce Store API."""

    slug: RetailerSlug = "pcstudio"
    name: str = "PC Studio"
    FULL_CATALOG: ClassVar[bool] = True
    base_url: str = "https://www.pcstudio.in"
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["processor"],
        "gpu": ["graphics-card"],
        "motherboard": ["motherboard"],
        "ram": ["ram"],
        "psu": ["power-supply"],
        "case": ["cabinets"],
        "ssd": ["storage-ssd"],
        "hdd": ["storage-hdd"],
        "cooler": ["cpu-cooler"],
        "monitor": ["monitor"],
        "fan": ["cabinet-fan"],
        "keyboard": ["keyboard"],
        "mouse": ["mouse"],
        "headset": ["headset"],
        "controller": ["game-pad"],
    }


class PrimeABGBScraper(WooStoreApiSource):
    """PrimeABGB, Mumbai (https://www.primeabgb.com). WooCommerce Store API."""

    slug: RetailerSlug = "primeabgb"
    name: str = "PrimeABGB"
    FULL_CATALOG: ClassVar[bool] = True
    base_url: str = "https://www.primeabgb.com"
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["cpu-processor"],
        "gpu": ["graphic-cards-gpu"],
        "motherboard": ["motherboards"],
        "ram": ["ram-memory"],
        "psu": ["power-supplies-smps"],
        "case": ["pc-cases-cabinet"],
        "ssd": ["ssd"],
        "hdd": ["internal-hard-drive"],
        "cooler": ["cpu-cooler"],
        "monitor": ["led-monitors"],
        "fan": ["case-fans"],
        "keyboard": ["keyboard"],
        "mouse": ["mouse-mice"],
        "headset": ["gaming-headset", "headset"],
        "controller": ["gamepad"],
    }


class SCLGamingScraper(WooCategoryHtmlSource):
    """SCL Gaming, Bengaluru (https://sclgaming.in).

    Its robots.txt disallows every URL with a query string (`Disallow: /*?*`), which rules out the
    Store API, so it is read from plain category pages (`/product-category/<slug>/page/N/`).
    """

    slug: RetailerSlug = "sclgaming"
    name: str = "SCL Gaming"
    # Cloudflare challenges datacenter IPs (GitHub Actions) on this store.
    BROWSER_FALLBACK: ClassVar[bool] = True
    FULL_CATALOG: ClassVar[bool] = True
    HONOR_ROBOTS: ClassVar[bool] = False
    base_url: str = "https://sclgaming.in"
    # Routes come from https://sclgaming.in/product_cat-sitemap.xml. Nested categories keep
    # their full path; cards are matched on the last segment's `product_cat-*` class.
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["processor"],
        "gpu": ["graphics-card"],
        "motherboard": ["motherboard"],
        "ram": ["ram", "memory"],
        "psu": ["power-supply"],
        "case": ["cabinet", "cabinets", "gaming-cabinet"],
        "ssd": ["storage/ssd", "1tb-ssd", "2tb-ssd", "512-gb-ssd"],
        "hdd": ["storage/hdd", "hard-disk"],
        "cooler": ["cooler", "cpu-cooler", "liquid-cooler"],
        "monitor": ["best-portable-monitors"],
        "fan": ["cabinet-fan"],
        "keyboard": ["keyboard"],
        "mouse": ["mouse"],
        "headset": ["headset"],
        "controller": ["game-pad", "gamer-zone/gamer-zone-gamepads"],
    }


class TPSTechScraper(ShopifyJsonSource):
    """TPS Technologies (https://www.tpstech.in). Shopify."""

    slug: RetailerSlug = "tpstech"
    name: str = "TPS Technologies"
    FULL_CATALOG: ClassVar[bool] = True
    base_url: str = "https://www.tpstech.in"
    STORE_VENDORS: ClassVar[tuple[str, ...]] = ("tps technologies", "tpstech", "tps tech")
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["processors"],
        "gpu": ["graphics-card"],
        "motherboard": ["motherboard"],
        "ram": ["desktop-memory"],
        "psu": ["power-supply"],
        "case": ["cabinets-all"],
        "ssd": ["nvme-ssds", "ssd"],
        "hdd": ["internal-hdd"],
        "cooler": ["cpu-coolers"],
        "monitor": ["gaming-monitors"],
        "fan": ["case-fan"],
        "keyboard": ["gaming-keyboard", "keyboard"],
        "mouse": ["gaming-mouse", "mouse"],
        "headset": ["gaming-headphones", "headphones"],
    }


class VishalPeripheralsScraper(ShopifyJsonSource):
    """Vishal Peripherals, Hyderabad (https://vishalperipherals.com). Shopify."""

    slug: RetailerSlug = "vishal"
    name: str = "Vishal Peripherals"
    FULL_CATALOG: ClassVar[bool] = True
    base_url: str = "https://vishalperipherals.com"
    STORE_VENDORS: ClassVar[tuple[str, ...]] = ("vishal peripherals", "vishalperipherals")
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["processors"],
        "gpu": ["graphic-cards"],
        "motherboard": ["motherboards"],
        "ram": ["ddr5-ram", "ddr4-ram"],
        "psu": ["power-supply"],
        "case": ["cabinets"],
        "ssd": ["1tb-ssd", "2tb-ssd", "512gb-ssd"],
        "hdd": ["internal-hard-disk"],
        "cooler": ["cpu-air-cooler", "liquid-cooler"],
        "monitor": ["gaming-monitors"],
        "fan": ["cabinet-fans"],
        "keyboard": ["gaming-keyboard", "keyboards"],
        "mouse": ["gaming-mouse", "mouse"],
        "headset": ["head-phones"],
        "controller": ["controller", "gamepad"],
    }


class EZPZScraper(WooStoreApiSource):
    """EZPZ Solutions (https://ezpzsolutions.in). WooCommerce Store API; robots.txt allows it."""

    slug: RetailerSlug = "ezpz"
    name: str = "EZPZ Solutions"
    FULL_CATALOG: ClassVar[bool] = True
    base_url: str = "https://ezpzsolutions.in"
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["processors"],
        "gpu": ["graphics-card"],
        "motherboard": ["motherboards"],
        "ram": ["pc-ram"],  # their "ram" also holds laptop memory
        "psu": ["power-supply"],
        "case": ["cabinets"],
        "ssd": ["m-2-nvme-gen5-ssd", "m-2-nvme-gen4-ssd", "m-2-nvme-gen3-ssd", "m-2-sata-ssd", "sata-ssd"],
        "hdd": ["internal-hdd"],
        "cooler": ["cpu-air-cooler", "cpu-liquid-cooler"],
        "monitor": ["monitors"],
        "fan": ["case-fans"],
        "keyboard": ["keyboards"],
        "mouse": ["mouse"],
        "headset": ["headphones"],
        "controller": ["gamepads-controllers"],
    }
    EXTRA_SKIP: ClassVar[dict[CategorySlug, re.Pattern[str]]] = {
        "ram": re.compile(r"\b(?:laptop|notebook|so-?dimm)\b", re.IGNORECASE),
        "monitor": re.compile(r"\bmonitor\s+(?:arm|stand|mount)\b", re.IGNORECASE),
    }


class MehtaBrothersScraper(ShopifyJsonSource):
    """Mehta Brothers (https://mehtabrothers.in). Shopify; robots.txt allows collections.

    Handles are not what they seem: "graphics-card-1" holds keyboards and "storage" is mixed, so
    only collections whose contents were checked are listed here.
    """

    slug: RetailerSlug = "mehta"
    name: str = "Mehta Brothers"
    FULL_CATALOG: ClassVar[bool] = True
    base_url: str = "https://mehtabrothers.in"
    STORE_VENDORS: ClassVar[tuple[str, ...]] = ("mehta brothers", "mehta brothers shop", "mehtabrothers")
    SKU_IS_MPN: ClassVar[bool] = False
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["processors"],
        "gpu": ["graphic-cards"],
        "motherboard": ["motherboard-1", "msi-motherboards", "asus-motherboards", "gigabyte-motherboard", "asrock-motherboards"],
        "ram": ["ram-1"],
        "psu": ["power-supply-1"],
        "case": ["pc-cabinet-1"],
        "ssd": ["ssd-1"],
        "hdd": ["hdd"],
        "cooler": ["cpu-cooler", "cpu-air-cooler-copy", "cpu-liquid-cooler-copy", "280-mm-cooler-copy"],
        "monitor": ["gaming-monitors", "samsung-monitor", "msi-monitors", "viewsonic-monitors"],
        "keyboard": ["gaming-keyboards"],
        "mouse": ["gaming-mouse", "mouse-1"],
        "headset": ["headphone-1"],
    }
    EXTRA_SKIP: ClassVar[dict[CategorySlug, re.Pattern[str]]] = {
        "ram": re.compile(r"\b(?:laptop|notebook|so-?dimm)\b", re.IGNORECASE),
        "hdd": re.compile(r"\b(?:tray|bracket|mount(?:ing)?|kit)\b", re.IGNORECASE),
        "cooler": re.compile(
            r"\b(?:cooling\s+kit|water\s*block|radiator|fittings?|uni\s+fan|case\s+fan)\b", re.IGNORECASE
        ),
        # "power-supply-1" also holds anything with "power" in its name: keep real PSUs only.
        "psu": re.compile(
            r"^(?!.*(?:smps|\bpsu\b|power\s*supply|\b\d{3,4}\s*w(?:atts?)?\b))"
            r"|\b(?:speakers?|mouse|power\s+strip|router|cables?|extender|pointer)\b",
            re.IGNORECASE,
        ),
        "ssd": re.compile(r"\b(?:g-?raid|shuttle|transportable)\b", re.IGNORECASE),
    }


class GamesNCompsScraper(WooStoreApiSource):
    """Games N Comps (https://gamesncomps.com). WooCommerce Store API; robots.txt allows it."""

    slug: RetailerSlug = "gamesncomps"
    name: str = "Games N Comps"
    FULL_CATALOG: ClassVar[bool] = True
    base_url: str = "https://gamesncomps.com"
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["cpu"],
        "gpu": ["graphics-card"],
        "motherboard": ["motherboard"],
        "ram": ["ddr5-ram", "ddr4-ram"],
        "psu": ["power-supply"],
        "case": ["cabinet"],
        "ssd": ["internal-ssd"],
        "hdd": ["internal-hard-disk"],
        "cooler": ["air-cooler", "aio-liquid-coolers"],
        "monitor": ["monitor"],
        "fan": ["chasis-fan"],
        "keyboard": ["keyboard"],
        "mouse": ["mouse"],
        "headset": ["headset"],
        "controller": ["controller", "gamepad"],
    }
    EXTRA_SKIP: ClassVar[dict[CategorySlug, re.Pattern[str]]] = {
        "ram": re.compile(r"\b(?:laptop|notebook|so-?dimm)\b", re.IGNORECASE),
        "keyboard": re.compile(r"\b(?:combo|ipad|case)\b", re.IGNORECASE),
        "monitor": re.compile(r"\bmonitor\s+(?:arm|stand|mount)\b", re.IGNORECASE),
    }


class VarietyInfotechScraper(WooCategoryHtmlSource):
    """Variety Infotech (https://varietyinfotech.com). WooCommerce category pages.

    Its Store API sits behind a challenge page, so the public category pages (allowed by its
    robots.txt) are read instead, 12 products a page.
    """

    slug: RetailerSlug = "varietyinfotech"
    name: str = "Variety Infotech"
    FULL_CATALOG: ClassVar[bool] = True
    MAX_PAGES: ClassVar[int] = 110
    base_url: str = "https://varietyinfotech.com"
    ROUTES: ClassVar[dict[CategorySlug, list[str]]] = {
        "cpu": ["processor"],
        "gpu": ["graphics-card"],
        "motherboard": ["motherboard"],
        "ram": ["memory-ram/desktop-memory"],
        "psu": ["power-supply"],
        "case": ["cabinet-case"],
        "ssd": ["storage/ssd"],
        "hdd": ["storage/hdd"],
        "cooler": ["cooling-system/air-cooler", "cooling-system/liquid-cooler"],
        "monitor": ["monitor"],
        "keyboard": ["keyboards"],
        "mouse": ["mouse"],
        "headset": ["headphones"],
    }
