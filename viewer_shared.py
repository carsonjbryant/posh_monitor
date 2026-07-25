"""Shared state and helpers for viewer blueprints.

Imported by viewer.py and each blueprint module to avoid circular deps.
"""

import sqlite3
from pathlib import Path

from config import DB_PATH, DATA_DIR

SESSION_FILE = DATA_DIR / "posh_session.json"


# ── DB helpers ─────────────────────────────────────────────────────────────────

def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_review_columns():
    """Add review columns to listings table if they don't already exist."""
    with _connect() as conn:
        existing = {
            row[1]
            for row in conn.execute("PRAGMA table_info(listings)").fetchall()
        }
        if "reviewed" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN reviewed INTEGER DEFAULT 0")
        if "interested" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN interested INTEGER DEFAULT 0")
        if "notes" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN notes TEXT DEFAULT ''")
        if "downvoted" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN downvoted INTEGER DEFAULT 0")
        if "description" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN description TEXT DEFAULT NULL")


# ── Recommender state (shared across threads) ──────────────────────────────────
_recommender_state = {
    "running":  False,
    "progress": 0,
    "total":    0,
    "status":   "idle",   # idle | running | done | error
    "message":  "",
}
