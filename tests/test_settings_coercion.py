"""Settings-load coercion: hand-edited settings.json must not break the app.

get_settings() is the chokepoint every process reads through; the web UI's
validator (routes/settings.py) only guards API writes. These tests plant bad
values in an isolated settings file and check that each is coerced to the
default's type or falls back to the default with a logged warning.
"""

import json
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import settings as settings_mod


@pytest.fixture()
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(settings_mod, "_SETTINGS_FILE", path)
    return path


def test_string_booleans_are_coerced(settings_file):
    settings_file.write_text(
        json.dumps({"HEADLESS": "false", "DOWNLOAD_IMAGES": "TRUE"}), encoding="utf-8"
    )
    cfg = settings_mod.get_settings()
    assert cfg["HEADLESS"] is False        # the string "false" is truthy without coercion
    assert cfg["DOWNLOAD_IMAGES"] is True  # "TRUE" must still become a real boolean


def test_numeric_strings_and_floats_are_coerced(settings_file):
    settings_file.write_text(
        json.dumps({"SCRAPE_INTERVAL_HOURS": "8", "SCROLL_ITERATIONS": 12.0}),
        encoding="utf-8",
    )
    cfg = settings_mod.get_settings()
    assert cfg["SCRAPE_INTERVAL_HOURS"] == 8
    assert cfg["SCROLL_ITERATIONS"] == 12


def test_invalid_values_fall_back_to_defaults(settings_file, caplog):
    settings_file.write_text(
        json.dumps({
            "SCRAPE_INTERVAL_HOURS": "abc",
            "HEADLESS": 123,
            "JITTER_SECONDS": [1],
        }),
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING, logger="settings"):
        cfg = settings_mod.get_settings()
    defaults = settings_mod._defaults()
    assert cfg["SCRAPE_INTERVAL_HOURS"] == defaults["SCRAPE_INTERVAL_HOURS"]
    assert cfg["HEADLESS"] is defaults["HEADLESS"]
    assert cfg["JITTER_SECONDS"] == defaults["JITTER_SECONDS"]
    assert caplog.text.count("Invalid value") == 3


def test_unknown_keys_are_ignored_with_warning(settings_file, caplog):
    settings_file.write_text(
        json.dumps({"NOPE_NOT_A_SETTING": 1, "SCROLL_ITERATIONS": 15}), encoding="utf-8"
    )
    with caplog.at_level(logging.WARNING, logger="settings"):
        cfg = settings_mod.get_settings()
    assert "NOPE_NOT_A_SETTING" not in cfg
    assert cfg["SCROLL_ITERATIONS"] == 15
    assert "Ignoring unknown setting" in caplog.text


def test_valid_jitter_passes_through(settings_file):
    settings_file.write_text(
        json.dumps({"JITTER_SECONDS": [10, 60]}), encoding="utf-8"
    )
    assert settings_mod.get_settings()["JITTER_SECONDS"] == [10, 60]


def test_save_self_heals_a_corrupt_file(settings_file):
    settings_file.write_text(
        json.dumps({"HEADLESS": "false-ish", "SCROLL_ITERATIONS": 99}), encoding="utf-8"
    )
    settings_mod.save_settings({"SCRAPE_INTERVAL_HOURS": 6})
    on_disk = json.loads(settings_file.read_text(encoding="utf-8"))
    assert "HEADLESS" not in on_disk           # the bad hand-edited key was dropped
    assert on_disk["SCROLL_ITERATIONS"] == 99  # the valid one survived
    assert on_disk["SCRAPE_INTERVAL_HOURS"] == 6