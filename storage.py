"""
storage.py — SQLite persistence and local image downloading.
Uses Python's built-in sqlite3 so there are no extra ORM dependencies.
"""

import logging
import sqlite3
import urllib.request
from pathlib import Path

from config import DB_PATH, IMAGE_DIR  # paths are not user-configurable
from settings import get_settings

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

def connect() -> sqlite3.Connection:
    """Open a connection to the listings database — the app's single
    source of DB connectivity (finding 3.9).

    Every module (storage, recommender, viewer_shared, backfill_images)
    uses this helper so the Row factory, WAL mode, and busy timeout are
    uniform. Reads storage.DB_PATH at call time; tests patch it there.
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # WAL mode: readers don't block the writer and vice versa.
    conn.execute("PRAGMA journal_mode=WAL")
    # Wait up to 15s for a locked database before raising 'database is
    # locked'. Write transactions are kept short (finding 2.2), so this
    # is headroom for unexpected contention, not a crutch.
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def init_db() -> None:
    """Create tables and guarantee the full listings schema.

    Single migration authority: every entry point (main.py, viewer.py, the
    recommender CLI, the backfill CLI) must call this before querying or
    writing listings — no other module should guarantee schema itself.
    """
    with connect() as conn:
        conn.execute(_CREATE_LISTINGS_SQL)
        conn.execute(_CREATE_RUNS_SQL)
    _ensure_listings_columns()
    log.info("Database ready at %s", DB_PATH)


def _ensure_listings_columns() -> None:
    """Add optional columns to the listings table if they don't already exist.

    Covers every column beyond the base CREATE statement: the review
    columns (viewer), the score columns (recommender), and
    backfill_attempts.
    """
    optional_columns = {
        "backfill_attempts": "INTEGER DEFAULT 0",
        "reviewed":          "INTEGER DEFAULT 0",
        "interested":        "INTEGER DEFAULT 0",
        "notes":             "TEXT DEFAULT ''",
        "downvoted":         "INTEGER DEFAULT 0",
        "description":       "TEXT DEFAULT NULL",
        "score":             "REAL DEFAULT NULL",
        "score_reason":      "TEXT DEFAULT NULL",
    }
    with connect() as conn:
        existing = {
            row[1]
            for row in conn.execute("PRAGMA table_info(listings)").fetchall()
        }
        for name, definition in optional_columns.items():
            if name not in existing:
                conn.execute(
                    f"ALTER TABLE listings ADD COLUMN {name} {definition}"
                )


def save_listings(listings: list[dict]) -> tuple[int, int]:
    """
    Persist a batch of parsed listing dicts.

    - Inserts new listings; on duplicates, patches only image_url,
      local_image, and description (title/price updates belong to
      backfill_images.py, which reads the detail pages).
    - Downloads images only for truly new listings if DOWNLOAD_IMAGES is True.

    Returns (new_count, total_count).
    """
    cfg = get_settings()
    if not listings:
        log.info("No listings to save")
        return 0, 0

    # Batch existence check — one query instead of N (read-only; opens no
    # write transaction).
    with connect() as conn:
        all_ids = [item["listing_id"] for item in listings]
        existing_ids = {
            row[0] for row in conn.execute(
                "SELECT listing_id FROM listings WHERE listing_id IN (" 
                + ",".join("?" * len(all_ids)) + ")",
                all_ids,
            ).fetchall()
        }

    # Image downloads run BEFORE the write transaction opens. Downloading
    # inside the transaction (up to IMAGE_TIMEOUT_S per image) held a write
    # lock across the whole batch, locking out viewer writes with
    # "database is locked" (finding 2.2).
    local_images: dict[str, str | None] = {}
    if cfg["DOWNLOAD_IMAGES"]:
        for item in listings:
            if item["listing_id"] not in existing_ids and item.get("image_url"):
                local_images[item["listing_id"]] = _download_image(
                    item["listing_id"], item["image_url"]
                )

    # Single short write transaction — no network I/O inside.
    with connect() as conn:
        new_count = 0
        for item in listings:
            is_new = item["listing_id"] not in existing_ids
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
                {**item, "local_image": local_images.get(item["listing_id"])},
            )
            if is_new:
                new_count += 1

    log.info("Saved %d new listings (%d total in batch)", new_count, len(listings))
    return new_count, len(listings)


def start_run(started_at: str) -> int:
    """Insert a new scrape_runs row and return its id."""
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO scrape_runs (started_at) VALUES (?)", (started_at,)
        )
        return cur.lastrowid


def finish_run(run_id: int, finished_at: str, new_listings: int,
               total_scraped: int, status: str = "ok") -> None:
    """Update a scrape_runs row when the run completes (or errors)."""
    with connect() as conn:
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
    with connect() as conn:
        rows = conn.execute("SELECT listing_id FROM listings").fetchall()
    return {r[0] for r in rows}


# ── Private helpers ────────────────────────────────────────────────────────────





def _download_image(listing_id: str, url: str) -> str | None:
    """
    Download the image at `url` and save it to IMAGE_DIR.
    Filename is derived from the listing_id for easy cross-reference.
    Returns the relative path (str) or None on failure.
    """
    cfg = get_settings()
    # Determine extension from URL (default to .jpg)
    ext = Path(url.split("?")[0]).suffix or ".jpg"
    filename = f"{listing_id}{ext}"
    dest = IMAGE_DIR / filename

    if dest.exists():
        log.debug("Image already on disk: %s", filename)
        return filename

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=cfg["IMAGE_TIMEOUT_S"]) as resp:
            dest.write_bytes(resp.read())
        log.debug("Downloaded image: %s", filename)
        return filename
    except Exception as exc:  # noqa: BLE001 — per-image resilience: network, PIL, and disk failures skip one image, not the batch
        log.warning("Failed to download image for %s [%s]: %s", listing_id, type(exc).__name__, exc)
        return None
