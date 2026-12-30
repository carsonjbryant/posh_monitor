"""
settings.py — Runtime settings layer.

Reads defaults from config.py, merges user overrides from data/settings.json,
and returns a flat dict of all effective settings.

Usage:
    from settings import get_settings, save_settings

    current = get_settings()
    save_settings({"SCROLL_ITERATIONS": 15})
"""

import json

from config import (
    BACKFILL_LIMIT_PER_RUN,
    BACKFILL_MAX_ATTEMPTS,
    BASE_DIR,
    DATA_DIR,
    DB_PATH,
    DEBUG_ARTIFACTS,
    DOWNLOAD_IMAGES,
    HEADLESS,
    IMAGE_DIR,
    IMAGE_TIMEOUT_S,
    JITTER_SECONDS,
    MAX_PROFILE_IMAGES,
    OLLAMA_MODEL,
    PAGE_LOAD_TIMEOUT,
    RECOMMEND_THRESHOLD,
    SCORING_TIMEOUT_S,
    SCRAPE_INTERVAL_HOURS,
    SCROLL_ITERATIONS,
    SCROLL_PAUSE_MS,
    SEARCH_URL,
    TASTE_PROFILE_TIMEOUT_S,
    USER_AGENT,
)

_SETTINGS_FILE = DATA_DIR / "settings.json"

# Settings that require a full scraper restart to take effect.
# Shown as a badge in the UI.
RESTART_REQUIRED = {"SCRAPE_INTERVAL_HOURS", "JITTER_SECONDS"}

# Settings that are excluded from the web UI (config-only).
# Not a list here — simply don't include them in DEFAULTS.


def _defaults() -> dict:
    """Return the full defaults dict, mirroring config.py values."""
    return {
        # Scrape target
        "SEARCH_URL": SEARCH_URL,
        # Scraper behaviour
        "SCROLL_ITERATIONS": SCROLL_ITERATIONS,
        "SCROLL_PAUSE_MS": SCROLL_PAUSE_MS,
        "PAGE_LOAD_TIMEOUT": PAGE_LOAD_TIMEOUT,
        "HEADLESS": HEADLESS,
        "JITTER_SECONDS": list(JITTER_SECONDS),
        # Scheduler
        "SCRAPE_INTERVAL_HOURS": SCRAPE_INTERVAL_HOURS,
        # Image downloads
        "DOWNLOAD_IMAGES": DOWNLOAD_IMAGES,
        "IMAGE_TIMEOUT_S": IMAGE_TIMEOUT_S,
        # Backfill
        "BACKFILL_LIMIT_PER_RUN": BACKFILL_LIMIT_PER_RUN,
        "BACKFILL_MAX_ATTEMPTS": BACKFILL_MAX_ATTEMPTS,
        # Recommender
        "OLLAMA_MODEL": OLLAMA_MODEL,
        "MAX_PROFILE_IMAGES": MAX_PROFILE_IMAGES,
        "RECOMMEND_THRESHOLD": RECOMMEND_THRESHOLD,
        "TASTE_PROFILE_TIMEOUT_S": TASTE_PROFILE_TIMEOUT_S,
        "SCORING_TIMEOUT_S": SCORING_TIMEOUT_S,
        # Debug
        "DEBUG_ARTIFACTS": DEBUG_ARTIFACTS,
    }


def _load_overrides() -> dict:
    """Load user overrides from settings.json, returning {} if missing/corrupt."""
    if not _SETTINGS_FILE.exists():
        return {}
    try:
        raw = _SETTINGS_FILE.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return {}
        return data
    except (json.JSONDecodeError, OSError):
        return {}


def get_settings() -> dict:
    """Return merged settings: defaults + user overrides."""
    defaults = _defaults()
    overrides = _load_overrides()
    merged = {**defaults, **overrides}

    # Attach derived paths (always from config, never overridden)
    merged["BASE_DIR"] = str(BASE_DIR)
    merged["DATA_DIR"] = str(DATA_DIR)
    merged["DB_PATH"] = str(DB_PATH)
    merged["IMAGE_DIR"] = str(IMAGE_DIR)
    merged["USER_AGENT"] = USER_AGENT

    return merged


def save_settings(updates: dict) -> dict:
    """Persist user overrides and return the merged settings dict.

    Only the keys present in `updates` are written to settings.json.
    Returns the full merged settings dict.
    """
    overrides = _load_overrides()
    overrides.update(updates)
    _SETTINGS_FILE.write_text(
        json.dumps(overrides, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return get_settings()


def needs_restart(keys: list[str]) -> bool:
    """Check if any of the given keys require a scraper restart."""
    return bool(set(keys) & RESTART_REQUIRED)
