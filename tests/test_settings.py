"""Tests for settings.py — cross-process config sync."""

import json
import tempfile
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from settings import get_settings, save_settings, needs_restart, RESTART_REQUIRED, _load_overrides, _SETTINGS_FILE


def test_get_settings_returns_defaults():
    """get_settings() returns config.py defaults."""
    settings = get_settings()
    assert "SEARCH_URL" in settings
    assert "SCROLL_ITERATIONS" in settings
    assert "SCRAPE_INTERVAL_HOURS" in settings
    assert "OLLAMA_MODEL" in settings


def test_get_settings_includes_derived_paths():
    """get_settings() includes BASE_DIR, DATA_DIR, DB_PATH, IMAGE_DIR, USER_AGENT."""
    settings = get_settings()
    assert "BASE_DIR" in settings
    assert "DATA_DIR" in settings
    assert "DB_PATH" in settings
    assert "IMAGE_DIR" in settings
    assert "USER_AGENT" in settings


def test_save_settings_persists_overrides():
    """save_settings() writes overrides to settings.json."""
    # Save a test override
    merged = save_settings({"SCROLL_ITERATIONS": 15})
    assert merged["SCROLL_ITERATIONS"] == 15

    # Verify file exists and contains the override
    assert _SETTINGS_FILE.exists()
    data = json.loads(_SETTINGS_FILE.read_text())
    assert data["SCROLL_ITERATIONS"] == 15

    # Clean up
    _SETTINGS_FILE.unlink()


def test_save_settings_merges_with_existing():
    """save_settings() merges with existing overrides, doesn't overwrite unrelated keys."""
    # Save first override
    save_settings({"SCROLL_ITERATIONS": 15})
    # Save second override
    merged = save_settings({"SCROLL_PAUSE_MS": 3000})

    assert merged["SCROLL_ITERATIONS"] == 15
    assert merged["SCROLL_PAUSE_MS"] == 3000

    # Clean up
    _SETTINGS_FILE.unlink()


def test_load_overrides_returns_empty_when_file_missing():
    """_load_overrides() returns {} when settings.json doesn't exist."""
    if _SETTINGS_FILE.exists():
        _SETTINGS_FILE.unlink()
    assert _load_overrides() == {}


def test_load_overrides_returns_empty_on_corrupt_json():
    """_load_overrides() returns {} when settings.json is corrupt."""
    _SETTINGS_FILE.write_text("not valid json", encoding="utf-8")
    assert _load_overrides() == {}
    _SETTINGS_FILE.unlink()


def test_load_overrides_returns_empty_on_non_dict():
    """_load_overrides() returns {} when settings.json is not a dict."""
    _SETTINGS_FILE.write_text('["list", "not", "dict"]', encoding="utf-8")
    assert _load_overrides() == {}
    _SETTINGS_FILE.unlink()


def test_needs_restart_returns_true_for_restart_keys():
    """needs_restart() returns True for keys in RESTART_REQUIRED."""
    assert needs_restart(["SCRAPE_INTERVAL_HOURS"]) is True
    assert needs_restart(["SCRAPE_INTERVAL_HOURS", "SCROLL_ITERATIONS"]) is True


def test_needs_restart_returns_false_for_non_restart_keys():
    """needs_restart() returns False for keys not in RESTART_REQUIRED."""
    assert needs_restart(["SCROLL_ITERATIONS"]) is False
    assert needs_restart([]) is False


def test_restart_required_includes_jitter():
    """JITTER_SECONDS should be in RESTART_REQUIRED (scheduler-only setting)."""
    assert "JITTER_SECONDS" in RESTART_REQUIRED


if __name__ == "__main__":
    test_get_settings_returns_defaults()
    test_get_settings_includes_derived_paths()
    test_save_settings_persists_overrides()
    test_save_settings_merges_with_existing()
    test_load_overrides_returns_empty_when_file_missing()
    test_load_overrides_returns_empty_on_corrupt_json()
    test_load_overrides_returns_empty_on_non_dict()
    test_needs_restart_returns_true_for_restart_keys()
    test_needs_restart_returns_false_for_non_restart_keys()
    test_restart_required_includes_jitter()
    print("All tests passed!")
