"""Shared state and helpers for viewer blueprints.

Imported by viewer.py and each blueprint module to avoid circular deps.
"""


from config import DATA_DIR

# _connect is deliberately re-exported here: blueprints and tests import it
# from this module (see the module docstring about circular deps). The noqa
# keeps ruff's F401 from stripping the re-export as "unused" (finding 5.11).
from storage import connect as _connect  # noqa: F401

SESSION_FILE = DATA_DIR / "posh_session.json"


# ── Recommender state (shared across threads) ──────────────────────────────────
_recommender_state = {
    "running":  False,
    "progress": 0,
    "total":    0,
    "status":   "idle",   # idle | running | done | error
    "message":  "",
}