"""
backfill_images.py — Revisit listing detail pages to recover any missing fields.

Targets listings where ANY of the following are absent:
  - local_image
  - image_url
  - title
  - price
  - post_url
  - description

Run once manually:
    python backfill_images.py

Flags:
    --dry-run   Print what would be updated without writing to DB
    --limit N   Only process the first N listings (useful for testing)
"""

import argparse
import asyncio
import logging
import re

from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

from browser import launch_stealth
from settings import get_settings
from storage import _download_image, connect, init_db

log = logging.getLogger("backfill")
log.addHandler(logging.NullHandler())


# ── Extraction helpers ─────────────────────────────────────────────────────────

def extract_image_url(soup: BeautifulSoup) -> str | None:
    """
    Extract the best primary image URL from a parsed Poshmark listing page.
    Prefers <source srcset> inside <picture>, falls back to <img src>.
    """
    picture = soup.find("picture")
    if picture:
        for source in picture.find_all("source"):
            srcset = source.get("srcset")
            if srcset:
                first_url = srcset.split(",")[0].strip().split(" ")[0].strip()
                if first_url:
                    return first_url
        img = picture.find("img")
        if img and img.get("src"):
            return img["src"]

    # Fallback: any Cloudfront image URL on the page
    img = soup.find("img", src=re.compile(r"di2ponv0v5otw\.cloudfront\.net"))
    if img and img.get("src"):
        return img["src"]

    return None


def extract_title(soup: BeautifulSoup) -> str | None:
    """
    Extract listing title from the detail page.
    Poshmark renders it in an <h1> or a specific title class.
    """
    # Strategy 1: <h1> with a title class
    for candidate in [
        soup.find("h1"),
        soup.find(class_=re.compile(r"title", re.IGNORECASE)),
        soup.find("meta", {"property": "og:title"}),
    ]:
        if candidate is None:
            continue
        # og:title is a meta tag — read the content attribute
        if candidate.name == "meta":
            val = candidate.get("content", "").strip()
        else:
            val = candidate.get_text(strip=True)
        if val and len(val) > 3:
            return val

    return None


def extract_price(soup: BeautifulSoup) -> float | None:
    """
    Extract the listed price from the detail page.
    Looks for common price patterns: '$24', '24.00', etc.
    """
    # Strategy 1: og:price meta tag (most reliable)
    og_price = soup.find("meta", {"property": "product:price:amount"})
    if og_price and og_price.get("content"):
        try:
            return float(og_price["content"])
        except ValueError:
            pass

    # Strategy 2: any element whose text looks like a dollar amount
    price_pattern = re.compile(r"^\$?\d+(\.\d{1,2})?$")
    for tag in soup.find_all(string=price_pattern):
        raw = tag.strip().replace("$", "").replace(",", "")
        try:
            val = float(raw)
            if 1 <= val <= 10_000:   # sanity range — ignore obviously wrong values
                return val
        except ValueError:
            continue

    return None


def extract_post_url(soup: BeautifulSoup, listing_id: str) -> str | None:
    """
    Extract the canonical post URL from the detail page.
    Falls back to constructing it from the listing_id if og:url is absent.
    """
    og_url = soup.find("meta", {"property": "og:url"})
    if og_url and og_url.get("content"):
        return og_url["content"].strip()

    # Fallback: reconstruct from the <a> that contains the listing_id in its href
    link = soup.find("a", href=re.compile(listing_id))
    if link:
        href = link["href"]
        if href.startswith("http"):
            return href
        return f"https://poshmark.com{href}"

    return None


def extract_description(soup: BeautifulSoup) -> str | None:
    """
    Extract listing description text from the detail page.
    Poshmark wraps it in <div class="listing__description fw--light">.
    """
    desc_div = soup.find("div", class_=re.compile(r"listing__description"))
    if desc_div:
        text = desc_div.get_text(strip=True)
        return text if text else None
    return None


def extract_all_fields(html: str, listing_id: str) -> dict:
    """
    Parse a listing detail page and return a dict of recoverable fields.
    Values are None if extraction failed.
    """
    soup = BeautifulSoup(html, "lxml")
    return {
        "image_url":     extract_image_url(soup),
        "title":         extract_title(soup),
        "price":         extract_price(soup),
        "post_url":      extract_post_url(soup, listing_id),
        "description":   extract_description(soup),
    }


# ── Main backfill logic ────────────────────────────────────────────────────────

async def backfill(dry_run: bool = False, limit: int | None = None) -> None:
    cfg = get_settings()
    conn = connect()

    # Fetch all listings missing ANY recoverable field, not yet at max attempts
    rows = conn.execute(
        """
        SELECT listing_id, title, price, post_url, image_url, local_image, description, backfill_attempts
          FROM listings
          WHERE (
                (local_image IS NULL OR local_image = '')
                OR (image_url  IS NULL OR image_url  = '')
                OR (title      IS NULL OR title      = '')
                OR (price      IS NULL)
                OR (post_url   IS NULL OR post_url   = '')
                OR (description IS NULL OR description = '')
              )
          AND backfill_attempts < ?
          ORDER BY scraped_at DESC
        """,
        (cfg["BACKFILL_MAX_ATTEMPTS"],),
    ).fetchall()

    if limit is not None:
        rows = rows[:limit]

    log.info("Found %d listings with at least one missing field", len(rows))
    if dry_run:
        log.info("DRY RUN — no changes will be written")

    async with async_playwright() as p:
        browser, context = await launch_stealth(p)

        for i, row in enumerate(rows, 1):
            listing_id = row["listing_id"]
            # Always construct the detail URL from the listing_id
            detail_url = f"https://poshmark.com/listing/{listing_id}"

            log.info("[%d/%d] Processing %s (backfill attempt %d/%d)", i, len(rows), listing_id, row["backfill_attempts"] + 1, cfg["BACKFILL_MAX_ATTEMPTS"])

            page = await context.new_page()
            try:
                await page.goto(detail_url, wait_until="networkidle", timeout=20_000)
                html = await page.content()
            except Exception as exc:  # noqa: BLE001 — per-listing resilience: one bad page must not stop the whole run
                log.error("  ✗ Failed to load page [%s]: %s", type(exc).__name__, exc)
                # Page load failed — don't count this as a backfill attempt.
                # The listing didn't get a fair shot.
                continue
            finally:
                await page.close()

            # Count this as a genuine attempt — we successfully loaded the page
            # and tried to recover data, regardless of whether anything was found.
            new_attempts = row["backfill_attempts"] + 1

            # Extract all fields from the detail page
            extracted = extract_all_fields(html, listing_id)

            # Decide which fields actually need updating
            updates: dict = {}

            if not row["title"] and extracted["title"]:
                updates["title"] = extracted["title"]
                log.info("  title    → %s", extracted["title"][:60])

            if not row["price"] and extracted["price"] is not None:
                updates["price"] = extracted["price"]
                log.info("  price    → $%.0f", extracted["price"])

            if not row["post_url"] and extracted["post_url"]:
                updates["post_url"] = extracted["post_url"]
                log.info("  post_url → %s", extracted["post_url"])

            if not row["image_url"] and extracted["image_url"]:
                updates["image_url"] = extracted["image_url"]
                log.info("  image_url found")

            if not row["description"] and extracted["description"]:
                updates["description"] = extracted["description"]
                log.info("  description  → %s", extracted["description"][:80])

            # Download image if we have a URL but no local file
            effective_image_url = updates.get("image_url") or row["image_url"]
            if effective_image_url and not row["local_image"]:
                if not dry_run:
                    local_image = _download_image(listing_id, effective_image_url)
                    if local_image:
                        updates["local_image"] = local_image
                        log.info("  image    → %s", local_image)
                    else:
                        log.warning("  ✗ Image download failed")
                else:
                    log.info("  [dry-run] would download image from %s", effective_image_url)

            if not updates:
                if new_attempts >= cfg["BACKFILL_MAX_ATTEMPTS"]:
                    log.info("  — nothing recoverable on this page (%d/%d backfills attempted, giving up)", new_attempts, cfg["BACKFILL_MAX_ATTEMPTS"])
                else:
                    log.info("  — nothing recoverable on this page (%d/%d backfills attempted)", new_attempts, cfg["BACKFILL_MAX_ATTEMPTS"])
                if not dry_run:
                    conn.execute(
                        "UPDATE listings SET backfill_attempts = ? WHERE listing_id = ?",
                        (new_attempts, listing_id),
                    )
                    conn.commit()
                continue

            if dry_run:
                log.info("  [dry-run] would update: %s", list(updates.keys()))
                continue

            # Write updates to DB (always bump backfill_attempts, even on success)
            set_clause = ", ".join(f"{k} = ?" for k in updates) + ", backfill_attempts = ?"
            conn.execute(
                f"UPDATE listings SET {set_clause} WHERE listing_id = ?",
                [*updates.values(), new_attempts, listing_id],
            )
            conn.commit()
            log.info("  ✓ Updated %d field(s)", len(updates))

        await browser.close()

    conn.close()
    log.info("Backfill complete")


# ── CLI ────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Configure logging only when run directly: importing this module must
    # never touch the root logger (main.py configures its own logging).
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    parser = argparse.ArgumentParser(description="Backfill missing listing fields from detail pages")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without writing to DB")
    parser.add_argument("--limit",   type=int, default=None, help="Only process first N listings")
    args = parser.parse_args()

    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be >= 1; omit the flag to process all listings")

    # Single migration authority: guarantee the full schema before querying.
    init_db()

    asyncio.run(backfill(dry_run=args.dry_run, limit=args.limit))