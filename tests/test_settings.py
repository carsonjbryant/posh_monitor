"""Tests for settings.py — cross-process config sync."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import settings as settings_mod
from settings import (
    RESTART_REQUIRED,
    _load_overrides,
    get_settings,
    needs_restart,
    save_settings,
)


@pytest.fixture()
def isolated_settings(tmp_path, monkeypatch):
    """Point the settings module at a temp file for the duration of a test.

    Without this, the save/load tests write to — and delete — the real
    data/settings.json, destroying a user's actual overrides on any test
    run (review finding 3.12).
    """
    path = tmp_path / "settings.json"
    monkeypatch.setattr(settings_mod, "_SETTINGS_FILE", path)
    return path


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


def test_save_settings_persists_overrides(isolated_settings):
    """save_settings() writes overrides to settings.json."""
    merged = save_settings({"SCROLL_ITERATIONS": 15})
    assert merged["SCROLL_ITERATIONS"] == 15

    # Verify the (temp) file exists and contains the override
    assert isolated_settings.exists()
    data = json.loads(isolated_settings.read_text())
    assert data["SCROLL_ITERATIONS"] == 15


def test_save_settings_merges_with_existing(isolated_settings):
    """save_settings() merges with existing overrides, doesn't overwrite unrelated keys."""
    save_settings({"SCROLL_ITERATIONS": 15})
    merged = save_settings({"SCROLL_PAUSE_MS": 3000})

    assert merged["SCROLL_ITERATIONS"] == 15
    assert merged["SCROLL_PAUSE_MS"] == 3000


def test_load_overrides_returns_empty_when_file_missing(isolated_settings):
    """_load_overrides() returns {} when settings.json doesn't exist."""
    assert not isolated_settings.exists()
    assert _load_overrides() == {}


def test_load_overrides_returns_empty_on_corrupt_json(isolated_settings):
    """_load_overrides() returns {} when settings.json is corrupt."""
    isolated_settings.write_text("not valid json", encoding="utf-8")
    assert _load_overrides() == {}


def test_load_overrides_returns_empty_on_non_dict(isolated_settings):
    """_load_overrides() returns {} when settings.json is not a dict."""
    isolated_settings.write_text('["list", "not", "dict"]', encoding="utf-8")
    assert _load_overrides() == {}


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