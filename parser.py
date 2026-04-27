"""
parser.py — Pure HTML extraction using BeautifulSoup.
Receives raw HTML from scraper.py and returns a list of structured dicts.
No browser or network I/O happens here — easy to unit-test independently.
"""

import logging
from datetime import datetime, timezone

from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

BASE_URL = "https://poshmark.com"


def parse_listings(html: str) -> list[dict]:
    """
    Parse all listing tiles found in the rendered search HTML.

    Returns a list of dicts with the following keys:
        listing_id      str  — Poshmark's unique listing identifier
        lister_id       str  — Seller's user identifier
        title           str  — Full listing title as written by the seller
        price           float| None — Listed price in USD
        size            str  — Size string as shown on tile
        is_nwt          bool — True if the official NWT badge is present
        title_says_nwt  bool — True if "nwt" appears anywhere in the title text
        post_url        str  — Absolute URL to the listing page
        image_url       str  — URL of the primary listing image
        description     str  — Full listing description (None during tile scrape)
        scraped_at      str  — ISO-8601 UTC timestamp of extraction
    """
    soup = BeautifulSoup(html, "lxml")

    # Each listing tile is a <div data-et-name="listing"> at the top level.
    # We filter to only the outermost ones (unit_position attribute present)
    # to avoid matching nested elements that share the same attribute.
    raw_tiles = soup.find_all("div", attrs={"data-et-name": "listing"})

    # Deduplicate by listing_id at the DOM level (nested divs repeat the attr)
    seen_ids: set[str] = set()
    tiles = []
    for tile in raw_tiles:
        lid = tile.get("data-et-prop-listing_id")
        if lid and lid not in seen_ids:
            seen_ids.add(lid)
            tiles.append(tile)

    log.info("Found %d unique listing tiles in HTML", len(tiles))

    results = []
    for tile in tiles:
        try:
            result = _extract_tile(tile)
            if result:
                results.append(result)
        except Exception as exc:
            log.warning("Skipping tile due to parse error: %s", exc, exc_info=True)

    log.info("Successfully parsed %d listings", len(results))
    return results


# ── Private helpers ────────────────────────────────────────────────────────────

def _extract_tile(tile) -> dict | None:
    """Extract all fields from a single listing tile element."""

    listing_id = tile.get("data-et-prop-listing_id")
    lister_id  = tile.get("data-et-prop-lister_id")

    if not listing_id:
        return None  # Malformed tile — skip

    # Title
    title_elem = tile.find("span", class_="tile-grid-redesign__title")
    title = title_elem.get_text(strip=True) if title_elem else None

    # Price — strip $ and convert to float
    price_elem = tile.find("span", class_="tile-grid-redesign__price-current")
    price = None
    if price_elem:
        raw_price = price_elem.get_text(strip=True).replace("$", "").replace(",", "")
        try:
            price = float(raw_price)
        except ValueError:
            log.debug("Could not parse price: %r", raw_price)

    # Size
    size_elem = tile.find("div", class_="tile-grid-redesign__size")
    size = size_elem.get_text(strip=True) if size_elem else None

    # NWT — primary signal: official badge div
    nwt_badge = tile.find("div", class_="tile-grid-redesign__condition-nwt")
    is_nwt = nwt_badge is not None

    # NWT — secondary signal: seller wrote it in the title
    title_says_nwt = "nwt" in (title or "").lower()

    # Post URL — use the meta-link anchor (goes to full listing page)
    link_elem = tile.find("a", class_="tile-grid-redesign__meta-link")
    href = link_elem.get("href") if link_elem else None
    post_url = f"{BASE_URL}{href}" if href else None

    # Image — prefer the <img src> inside the covershot block
    img_elem = tile.find("img")
    image_url = img_elem.get("src") if img_elem else None

    return {
        "listing_id":     listing_id,
        "lister_id":      lister_id,
        "title":          title,
        "price":          price,
        "size":           size,
        "is_nwt":         is_nwt,
        "title_says_nwt": title_says_nwt,
        "post_url":       post_url,
        "image_url":      image_url,
        "description":    None,
        "scraped_at":     datetime.now(timezone.utc).isoformat(),
    }
