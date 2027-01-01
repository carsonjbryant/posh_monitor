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
import logging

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

log = logging.getLogger(__name__)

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


def _coerce_value(value, default):
    """Coerce one override to the default's type; raise ValueError/TypeError if impossible."""
    if isinstance(default, bool):
        # JSON has real booleans, but a hand-edited file may say "false" —
        # a non-empty string would be truthy and silently enable the flag.
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true"
        raise ValueError
    if isinstance(default, int):
        if isinstance(value, bool):
            raise TypeError  # True is an int in Python, but clearly not the intent
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                raise ValueError from None
        raise ValueError
    if isinstance(default, str):
        if isinstance(value, str):
            return value
        raise ValueError
    if isinstance(default, list):
        # JITTER_SECONDS: exactly two numbers.
        if (isinstance(value, list) and len(value) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)):
            return list(value)
        raise ValueError
    raise ValueError  # unexpected default type — stay strict


def _coerce_overrides(raw: dict, defaults: dict) -> dict:
    """Validate overrides against defaults; unusable entries fall back with a warning.

    The web UI already validates input (routes/settings.py); this is the
    second line of defense for hand-edited settings.json files, which every
    process reads directly. Unknown keys are ignored and bad values fall
    back to the default — never a crash.
    """
    cleaned = {}
    for key, value in raw.items():
        if key not in defaults:
            log.warning("Ignoring unknown setting %r in settings.json", key)
            continue
        try:
            cleaned[key] = _coerce_value(value, defaults[key])
        except (ValueError, TypeError):
            log.warning(
                "Invalid value for %r in settings.json (%r) — using default %r",
                key, value, defaults[key],
            )
    return cleaned


def get_settings() -> dict:
    """Return merged settings: defaults + user overrides."""
    defaults = _defaults()
    overrides = _coerce_overrides(_load_overrides(), defaults)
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
    # Clean whatever is already in the file so a bad hand-edited value
    # self-heals on the next API save (it is dropped with a warning).
    overrides = _coerce_overrides(_load_overrides(), _defaults())
    overrides.update(updates)
    _SETTINGS_FILE.write_text(
        json.dumps(overrides, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return get_settings()


def needs_restart(keys: list[str]) -> bool:
    """Check if any of the given keys require a scraper restart."""
    return bool(set(keys) & RESTART_REQUIRED)
