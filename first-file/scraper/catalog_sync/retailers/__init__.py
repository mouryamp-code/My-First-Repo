"""Retailer registry and factory."""

from __future__ import annotations

from pathlib import Path

from catalog_sync.config import RetailerSlug, TargetsConfig
from catalog_sync.retailers.amazon import AmazonScraper
from catalog_sync.retailers.base import RetailerSource, ScrapedListing
from catalog_sync.retailers.computech import ComputechScraper
from catalog_sync.retailers.elitehubs import EliteHubsScraper
from catalog_sync.retailers.flipkart import FlipkartScraper
from catalog_sync.retailers.flipkart_web import FlipkartWebScraper
from catalog_sync.retailers.mdcomputers import MDComputersScraper
from catalog_sync.retailers.modx import ModxScraper
from catalog_sync.retailers.stores import (
    EZPZScraper,
    GamesNCompsScraper,
    MehtaBrothersScraper,
    PCStudioScraper,
    PrimeABGBScraper,
    SCLGamingScraper,
    TPSTechScraper,
    VarietyInfotechScraper,
    VishalPeripheralsScraper,
)
from catalog_sync.retailers.theitdepot import TheITDepotScraper
from catalog_sync.retailers.vedant import VedantScraper
from catalog_sync.retailers.vijaysales import VijaySalesScraper

SCRAPER_CLASSES: dict[str, type[RetailerSource]] = {
    "vedant": VedantScraper,
    "elitehubs": EliteHubsScraper,
    "mdcomputers": MDComputersScraper,
    "computech": ComputechScraper,
    # Flipkart's affiliate API is closed: read its public peripherals pages instead.
    "flipkart": FlipkartWebScraper,
    "amazon": AmazonScraper,
    "pcstudio": PCStudioScraper,
    "primeabgb": PrimeABGBScraper,
    "sclgaming": SCLGamingScraper,
    "tpstech": TPSTechScraper,
    "vishal": VishalPeripheralsScraper,
    "ezpz": EZPZScraper,
    "mehta": MehtaBrothersScraper,
    "vijaysales": VijaySalesScraper,
    "gamesncomps": GamesNCompsScraper,
    "theitdepot": TheITDepotScraper,
    "varietyinfotech": VarietyInfotechScraper,
    "modx": ModxScraper,
}


def get_retailer_source(
    slug: RetailerSlug | str,
    targets: TargetsConfig | None = None,
    fixtures_root: Path | None = None,
) -> RetailerSource:
    """Instantiate a RetailerSource by slug."""
    cls = SCRAPER_CLASSES.get(slug)
    if cls is None:
        raise ValueError(
            f"Unsupported retailer '{slug}'. Available sources: {sorted(SCRAPER_CLASSES)}"
        )
    fixtures_dir = (fixtures_root / slug) if fixtures_root is not None else None
    return cls(targets=targets, fixtures_dir=fixtures_dir)  # type: ignore[call-arg]


__all__ = [
    "SCRAPER_CLASSES",
    "AmazonScraper",
    "ComputechScraper",
    "EliteHubsScraper",
    "EZPZScraper",
    "FlipkartScraper",
    "FlipkartWebScraper",
    "MDComputersScraper",
    "MehtaBrothersScraper",
    "PCStudioScraper",
    "PrimeABGBScraper",
    "SCLGamingScraper",
    "TPSTechScraper",
    "VishalPeripheralsScraper",
    "RetailerSource",
    "ScrapedListing",
    "VedantScraper",
    "VijaySalesScraper",
    "GamesNCompsScraper",
    "TheITDepotScraper",
    "VarietyInfotechScraper",
    "ModxScraper",
    "get_retailer_source",
]
