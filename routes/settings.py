"""Settings API routes."""

import json
from pathlib import Path

from flask import Blueprint, jsonify, request

from settings import get_settings, save_settings, RESTART_REQUIRED
from config import DATA_DIR

settings_bp = Blueprint("settings", __name__)


# Type / range validators for each setting
_VALIDATORS = {
    "SEARCH_URL":       {"type": str,    "min": 1},
    "SCROLL_ITERATIONS":{"type": int,    "min": 1,  "max": 50},
    "SCROLL_PAUSE_MS":  {"type": int,    "min": 1000},
    "PAGE_LOAD_TIMEOUT":{"type": int,    "min": 5000},
    "HEADLESS":         {"type": bool},
    "JITTER_SECONDS":   {"type": list},
    "SCRAPE_INTERVAL_HOURS": {"type": (int, float), "min": 0.5},
    "DOWNLOAD_IMAGES":  {"type": bool},
    "IMAGE_TIMEOUT_S":  {"type": int,    "min": 1,  "max": 60},
    "BACKFILL_LIMIT_PER_RUN": {"type": int, "min": 1},
    "BACKFILL_MAX_ATTEMPTS":  {"type": int, "min": 1, "max": 10},
    "OLLAMA_MODEL":     {"type": str,    "min": 1},
    "MAX_PROFILE_IMAGES": {"type": int, "min": 1, "max": 50},
    "RECOMMEND_THRESHOLD": {"type": (int, float), "min": 0, "max": 10},
    "TASTE_PROFILE_TIMEOUT_S": {"type": int, "min": 30},
    "SCORING_TIMEOUT_S":  {"type": int, "min": 10},
}


def _validate(key: str, value) -> str | None:
    """Return an error message string, or None if valid."""
    spec = _VALIDATORS.get(key)
    if spec is None:
        return f"Unknown setting: {key}"

    typ = spec["type"]
    if isinstance(value, bool):
        if typ != bool:
            return f"{key} must be a boolean"
        return None
    if spec.get("type") == bool:
        return f"{key} must be a boolean"

    # Coerce string → int/float for convenience (frontend sometimes sends strings)
    if isinstance(value, str) and typ in (int, (int, float)):
        try:
            value = int(value) if typ is int else float(value)
        except (ValueError, TypeError):
            return f"{key} must be a number"

    if isinstance(typ, tuple):
        if not isinstance(value, typ):
            return f"{key} must be {' or '.join(t.__name__ for t in typ)}"
    else:
        if not isinstance(value, typ):
            return f"{key} must be a {typ.__name__}"

    if "min" in spec:
        if isinstance(value, str):
            if len(value) < spec["min"]:
                return f"{key} must be at least {spec['min']} characters"
        else:
            if value < spec["min"]:
                return f"{key} must be at least {spec['min']}"
    if "max" in spec:
        if isinstance(value, str):
            if len(value) > spec["max"]:
                return f"{key} must be at most {spec['max']} characters"
        else:
            if value > spec["max"]:
                return f"{key} must be at most {spec['max']}"

    if key == "JITTER_SECONDS":
        if not isinstance(value, list) or len(value) != 2:
            return "JITTER_SECONDS must be a 2-element list [min, max]"
        for v in value:
            if not isinstance(v, (int, float)) or v < 0:
                return "JITTER_SECONDS values must be non-negative numbers"

    return None


@settings_bp.route("/api/settings")
def api_get_settings():
    """GET /api/settings — return current settings."""
    settings = get_settings()
    return jsonify({
        "settings": settings,
        "restart_required_keys": list(RESTART_REQUIRED),
    })


@settings_bp.route("/api/settings", methods=["POST"])
def api_save_settings():
    """POST /api/settings — save user overrides.

    Body: {"updates": {"SETTING_KEY": value, ...}}
    """
    data = request.get_json(silent=True) or {}
    updates = data.get("updates", {})

    if not updates:
        return jsonify({"error": "No settings to update"}), 400

    # Validate all keys first
    errors = {}
    for key, value in updates.items():
        err = _validate(key, value)
        if err:
            errors[key] = err

    if errors:
        return jsonify({"error": "Validation failed", "details": errors}), 400

    # Coerce string values to proper types before saving
    coerced = {}
    for key, value in updates.items():
        if key == "JITTER_SECONDS":
            coerced[key] = tuple(value)
        elif key in ("HEADLESS", "DOWNLOAD_IMAGES"):
            # Pass through JSON booleans; handle string "true"/"false" explicitly
            if isinstance(value, bool):
                coerced[key] = value
            elif isinstance(value, str):
                coerced[key] = value.lower() in ("true", "1", "yes")
            else:
                coerced[key] = bool(value)
        elif isinstance(value, str):
            try:
                coerced[key] = int(value)
            except ValueError:
                try:
                    coerced[key] = float(value)
                except ValueError:
                    coerced[key] = value
        else:
            coerced[key] = value

    merged = save_settings(coerced)

    restarted_keys = [k for k in updates if k in RESTART_REQUIRED]

    return jsonify({
        "ok": True,
        "settings": merged,
        "restart_required": restarted_keys,
    })


@settings_bp.route("/api/settings", methods=["DELETE"])
def api_reset_settings():
    """DELETE /api/settings — reset all settings to defaults.

    Deletes data/settings.json so defaults from config.py are used.
    """
    settings_file = DATA_DIR / "settings.json"
    try:
        if settings_file.exists():
            settings_file.unlink()
    except OSError:
        pass  # best-effort deletion
    return jsonify({"ok": True, "message": "Settings reset to defaults"})
