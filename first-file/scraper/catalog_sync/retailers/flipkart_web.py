"""Flipkart peripherals, read from Flipkart's public category pages.

Flipkart's affiliate programme is closed, so its API keys aren't available. Instead this reads the
same category pages a shopper sees, staying inside Flipkart's robots.txt:

- robots.txt forbids `/search?` and any `page=` URL, so there is no searching and no page 2.
  Each category's first page is read, plus the first page of a few major brands in it
  (`/<category>/<brand>~brand/pr?sid=...`), which robots.txt allows.
- Every request goes through `HttpFetcher`: robots.txt checked, randomized delays, backoff on
  429/5xx, and it stops after repeated failures. No browser and nothing that gets past a block:
  if Flipkart blocks the job, this store simply returns nothing for that run.

Each page embeds its product list as JSON (`window.__INITIAL_STATE__`), so prices, MRP, stock and
the Flipkart product ID are read from data rather than from page layout. Outbound links are made
earning through Cuelinks when its Flipkart campaign is active (see affiliate/cuelinks.py).
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from catalog_sync.config import CategorySlug, RetailerSlug, TargetsConfig
from catalog_sync.fetch.http import HttpFetcher
from catalog_sync.retailers.base import RetailerSource, ScrapedListing
from catalog_sync.retailers.platforms import should_skip_title

logger = logging.getLogger(__name__)

BASE_URL = "https://www.flipkart.com"
_STATE_RE = re.compile(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\});\s*</script>", re.S)
_PRODUCT_PATH_RE = re.compile(r"^(/[^?#]+/p/itm[a-z0-9]+)")

#: (category path, sid) of the listing page, and the brands whose own first page is also read.
CATEGORY_PAGES: dict[CategorySlug, tuple[str, str, tuple[str, ...]]] = {
    "monitor": (
        "/computers/computer-components/monitors-accessories/monitors",
        "6bo,g0i,unb,pp8",
        ("samsung", "lg", "msi", "acer", "asus", "benq", "dell", "lenovo"),
    ),
    "keyboard": (
        "/computers/computer-peripherals/keyboards-mouse-accessories/keyboards",
        "6bo,tia,8pp,wap",
        ("logitech", "redragon", "razer", "hyperx", "cosmic-byte", "ant-esports", "zebronics"),
    ),
    "mouse": (
        "/computers/computer-peripherals/keyboards-mouse-accessories/mouse",
        "6bo,tia,8pp,p0w",
        ("logitech", "redragon", "razer", "hyperx", "cosmic-byte", "ant-esports", "zebronics"),
    ),
    # No separate gaming-headset listing: read the headphones brand pages of gaming brands only.
    "headset": (
        "/audio-video/headphones",
        "0pm,fcn",
        ("hyperx", "razer", "logitech", "corsair", "steelseries", "cosmic-byte", "ant-esports", "redragon"),
    ),
    "controller": (
        "/gaming-accesories/controllers/gamepads/pc",
        "4rr,km5,r39,a7g,y7a",
        ("cosmic-byte", "redgear", "ant-esports", "evofox", "zebronics"),
    ),
}
#: Headphones listing itself is mostly earbuds: only its gaming-brand pages are used.
_BRAND_PAGES_ONLY: frozenset[str] = frozenset({"headset"})


def _iter_products(node: Any):
    """Yield every product card (`productInfo.value`-style dict) in the page state, in page order."""
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if "pricing" in cur and "titles" in cur and "baseUrl" in cur:
                yield cur
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))


def _image(card: dict[str, Any]) -> str | None:
    images = ((card.get("media") or {}).get("images") or []) if isinstance(card.get("media"), dict) else []
    url = images[0].get("url") if images and isinstance(images[0], dict) else None
    if not url:
        return None
    return str(url).replace("{@width}", "416").replace("{@height}", "416").replace("{@quality}", "70").replace("http://", "https://", 1)


def parse_listing_page(html: str, category: CategorySlug) -> tuple[list[ScrapedListing], int]:
    """Products on one Flipkart listing page, and how many cards were skipped."""
    m = _STATE_RE.search(html)
    if not m:
        raise RuntimeError("no product data on page (blocked or layout changed)")
    state = json.loads(m.group(1))
    out: list[ScrapedListing] = []
    skipped = 0
    seen: set[str] = set()
    for card in _iter_products(state):
        title = str(((card.get("titles") or {}).get("title")) or "").strip()
        path_m = _PRODUCT_PATH_RE.match(str(card.get("baseUrl") or ""))
        pid = str(card.get("id") or "").strip() or None
        if not title or not path_m or (pid and pid in seen) or should_skip_title(title, category):
            skipped += 1
            continue
        prices = [p for p in ((card.get("pricing") or {}).get("prices") or []) if isinstance(p, dict)]
        selling = next((p.get("value") for p in prices if not p.get("strikeOff")), None)
        mrp = next((p.get("value") for p in prices if p.get("strikeOff")), None)
        try:
            price_paise = int(round(float(str(selling)) * 100))
        except (TypeError, ValueError):
            skipped += 1
            continue
        mrp_paise = None
        try:
            mrp_paise = int(round(float(str(mrp)) * 100)) if mrp is not None else None
        except (TypeError, ValueError):
            mrp_paise = None
        state_name = str(((card.get("availability") or {}).get("displayState")) or "").upper()
        try:
            listing = ScrapedListing(
                retailer="flipkart",
                category=category,
                url=BASE_URL + path_m.group(1),
                external_id=pid,
                raw_title=title,
                price_paise=price_paise,
                mrp_paise=mrp_paise if mrp_paise and mrp_paise > 0 else None,
                in_stock=state_name == "IN_STOCK",
                image_url=_image(card),
                source_fields={"subtitle": (card.get("titles") or {}).get("subtitle"), "listing_id": card.get("listingId")},
            )
        except Exception as exc:  # one odd card must not lose the page
            skipped += 1
            logger.debug("[flipkart] skipping card %s: %s", pid, exc)
            continue
        if pid:
            seen.add(pid)
        out.append(listing)
    return out, skipped


class FlipkartWebScraper(RetailerSource):
    """Flipkart peripherals from public listing pages (first page of each category and brand)."""

    slug: RetailerSlug = "flipkart"
    name: str = "Flipkart"
    base_url: str = BASE_URL
    supported_categories: tuple[CategorySlug, ...] = tuple(CATEGORY_PAGES)

    def __init__(
        self,
        targets: TargetsConfig | None = None,
        fetcher: HttpFetcher | None = None,
        fixtures_dir: Path | None = None,
    ) -> None:
        super().__init__(targets=targets)
        self._external_fetcher = fetcher is not None
        # No browser fallback: a challenge page means Flipkart doesn't want this, so we stop.
        self.fetcher = fetcher or HttpFetcher(retailer=self.slug, allow_browser_fallback=False, honor_robots=True)
        self.fixtures_dir = fixtures_dir

    def close(self) -> None:
        if not self._external_fetcher:
            self.fetcher.close()

    @staticmethod
    def page_urls(category: CategorySlug) -> list[str]:
        path, sid, brands = CATEGORY_PAGES[category]
        urls = [] if category in _BRAND_PAGES_ONLY else [f"{BASE_URL}{path}/pr?sid={sid}"]
        urls += [f"{BASE_URL}{path}/{brand}~brand/pr?sid={sid}" for brand in brands]
        return urls

    def fetch_category(
        self,
        category: CategorySlug,
        quota: int | None = None,
        seeds: list[str] | None = None,
    ) -> list[ScrapedListing]:
        if category not in CATEGORY_PAGES:
            return []
        if self.fixtures_dir is not None:
            path = self.fixtures_dir / f"{category}_listing.html"
            if not path.exists():
                return []
            items, skipped = parse_listing_page(path.read_text(encoding="utf-8"), category)
            self.last_skipped_counts[category] = skipped
            return items

        found: dict[str, ScrapedListing] = {}
        skipped_total = 0
        for url in self.page_urls(category):
            try:
                resp = self.fetcher.get(url, extra_headers={"Accept": "text/html"})
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}")
                items, skipped = parse_listing_page(resp.text, category)
            except Exception as exc:
                self.last_category_notes[category] = f"{url.split('flipkart.com', 1)[-1]}: {exc}"
                logger.warning("[flipkart] %s failed: %s", url.split("flipkart.com", 1)[-1], exc)
                if "Stopping after" in str(exc):
                    break  # the store stopped answering: leave the rest for the next run
                continue
            skipped_total += skipped
            for item in items:
                found.setdefault(item.url, item)
        self.last_skipped_counts[category] = skipped_total
        return list(found.values())
