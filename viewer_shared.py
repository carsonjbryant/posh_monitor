"""Shared state and helpers for viewer blueprints.

Imported by viewer.py and each blueprint module to avoid circular deps.
"""

from pathlib import Path

from config import DATA_DIR
from storage import connect as _connect

SESSION_FILE = DATA_DIR / "posh_session.json"


# ── Recommender state (shared across threads) ──────────────────────────────────
_recommender_state = {
    "running":  False,
    "progress": 0,
    "total":    0,
    "status":   "idle",   # idle | running | done | error
    "message":  "",
}