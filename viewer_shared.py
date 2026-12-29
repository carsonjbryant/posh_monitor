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


# ── Recommender state (shared across threads) ──────────────────────────────────
_recommender_state = {
    "running":  False,
    "progress": 0,
    "total":    0,
    "status":   "idle",   # idle | running | done | error
    "message":  "",
}
