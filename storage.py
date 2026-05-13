"""
storage.py — SQLite persistence and local image downloading.
Uses Python's built-in sqlite3 so there are no extra ORM dependencies.
"""

import logging
import sqlite3
import urllib.request
from pathlib import Path

from config import DB_PATH, IMAGE_DIR, DOWNLOAD_IMAGES, IMAGE_TIMEOUT_S

log = logging.getLogger(__name__)


# ── Schema ─────────────────────────────────────────────────────────────────────

_CREATE_LISTINGS_SQL = """
CREATE TABLE IF NOT EXISTS listings (
    listing_id      TEXT PRIMARY KEY,
    lister_id       TEXT,
    title           TEXT,
    price           REAL,
    size            TEXT,
    is_nwt          INTEGER NOT NULL DEFAULT 0,   -- 1 = True, 0 = False
    title_says_nwt  INTEGER NOT NULL DEFAULT 0,
    post_url        TEXT,
    image_url       TEXT,
    local_image     TEXT,                          -- relative path inside data/images/
    scraped_at      TEXT NOT NULL,
    first_seen_at   TEXT NOT NULL,
    description     TEXT,
    backfill_attempts INTEGER NOT NULL DEFAULT 0   -- count of failed backfill tries
);
"""

_CREATE_RUNS_SQL = """
CREATE TABLE IF NOT EXISTS scrape_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    new_listings    INTEGER DEFAULT 0,
    total_scraped   INTEGER DEFAULT 0,
    status          TEXT DEFAULT 'running'   -- running | ok | error
);
"""


# ── Public API ─────────────────────────────────────────────────────────────────

def init_db() -> None:
    """Create tables if they don't already exist."""
    with _connect() as conn:
        conn.execute(_CREATE_LISTINGS_SQL)
        conn.execute(_CREATE_RUNS_SQL)
    _ensure_backfill_columns()
    log.info("Database ready at %s", DB_PATH)


def _ensure_backfill_columns() -> None:
    """Add backfill columns to listings table if they don't already exist."""
    with _connect() as conn:
        existing = {
            row[1]
            for row in conn.execute("PRAGMA table_info(listings)").fetchall()
        }
        if "backfill_attempts" not in existing:
            conn.execute(
                "ALTER TABLE listings ADD COLUMN backfill_attempts INTEGER DEFAULT 0"
            )


def save_listings(listings: list[dict]) -> tuple[int, int]:
    """
    Persist a batch of parsed listing dicts.

    - Skips listings already present (deduplication via PRIMARY KEY).
    - Downloads images for new listings if DOWNLOAD_IMAGES is True.

    Returns (new_count, total_count).
    """
    new_count = 0

    with _connect() as conn:
        for item in listings:
            if _already_exists(conn, item["listing_id"]):
                continue

            # Download image before inserting the row
            local_image = None
            if DOWNLOAD_IMAGES and item.get("image_url"):
                local_image = _download_image(item["listing_id"], item["image_url"])

            # conn.execute(
            #     """
            #     INSERT OR IGNORE INTO listings
            #         (listing_id, lister_id, title, price, size,
            #          is_nwt, title_says_nwt, post_url,
            #          image_url, local_image, scraped_at, first_seen_at)
            #     VALUES
            #         (:listing_id, :lister_id, :title, :price, :size,
            #          :is_nwt, :title_says_nwt, :post_url,
            #          :image_url, :local_image, :scraped_at, :scraped_at)
            #     """,
            #     {**item, "local_image": local_image},
            # )
            
            # Replace INSERT OR IGNORE with an upsert that patches incomplete rows
            conn.execute(
                """
                INSERT INTO listings
                    (listing_id, lister_id, title, price, size,
                    is_nwt, title_says_nwt, post_url,
                    image_url, local_image, scraped_at, first_seen_at,
                    description)
                VALUES
                    (:listing_id, :lister_id, :title, :price, :size,
                    :is_nwt, :title_says_nwt, :post_url,
                    :image_url, :local_image, :scraped_at, :scraped_at,
                    :description)
                ON CONFLICT(listing_id) DO UPDATE SET
                    image_url   = CASE WHEN excluded.image_url IS NOT NULL
                                    AND (listings.image_url IS NULL OR listings.image_url = '')
                                    THEN excluded.image_url ELSE listings.image_url END,
                    local_image = CASE WHEN excluded.local_image IS NOT NULL
                                    AND (listings.local_image IS NULL OR listings.local_image = '')
                                    THEN excluded.local_image ELSE listings.local_image END,
                    description = CASE WHEN excluded.description IS NOT NULL
                                    AND (listings.description IS NULL OR listings.description = '')
                                    THEN excluded.description ELSE listings.description END
                """,
                {**item, "local_image": local_image},
            )
            new_count += 1

    log.info("Saved %d new listings (%d total in batch)", new_count, len(listings))
    return new_count, len(listings)


def start_run(started_at: str) -> int:
    """Insert a new scrape_runs row and return its id."""
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO scrape_runs (started_at) VALUES (?)", (started_at,)
        )
        return cur.lastrowid


def finish_run(run_id: int, finished_at: str, new_listings: int,
               total_scraped: int, status: str = "ok") -> None:
    """Update a scrape_runs row when the run completes (or errors)."""
    with _connect() as conn:
        conn.execute(
            """
            UPDATE scrape_runs
               SET finished_at   = ?,
                   new_listings  = ?,
                   total_scraped = ?,
                   status        = ?
             WHERE id = ?
            """,
            (finished_at, new_listings, total_scraped, status, run_id),
        )


def get_all_listing_ids() -> set[str]:
    """Return the set of every listing_id already stored (for quick lookups)."""
    with _connect() as conn:
        rows = conn.execute("SELECT listing_id FROM listings").fetchall()
    return {r[0] for r in rows}


# ── Private helpers ────────────────────────────────────────────────────────────

def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # Enable WAL mode for better concurrent read performance
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _already_exists(conn: sqlite3.Connection, listing_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM listings WHERE listing_id = ?", (listing_id,)
    ).fetchone()
    return row is not None


def _download_image(listing_id: str, url: str) -> str | None:
    """
    Download the image at `url` and save it to IMAGE_DIR.
    Filename is derived from the listing_id for easy cross-reference.
    Returns the relative path (str) or None on failure.
    """
    # Determine extension from URL (default to .jpg)
    ext = Path(url.split("?")[0]).suffix or ".jpg"
    filename = f"{listing_id}{ext}"
    dest = IMAGE_DIR / filename

    if dest.exists():
        log.debug("Image already on disk: %s", filename)
        return filename

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=IMAGE_TIMEOUT_S) as resp:
            dest.write_bytes(resp.read())
        log.debug("Downloaded image: %s", filename)
        return filename
    except Exception as exc:
        log.warning("Failed to download image for %s: %s", listing_id, exc)
        return None
