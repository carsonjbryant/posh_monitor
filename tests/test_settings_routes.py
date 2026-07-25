"""Tests for routes/settings.py — validation and coercion."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from routes.settings import _validate


def test_validate_unknown_setting():
    """_validate() rejects unknown settings."""
    err = _validate("UNKNOWN_SETTING", "value")
    assert err is not None
    assert "Unknown setting" in err


def test_validate_search_url_min_length():
    """_validate() rejects SEARCH_URL with min length."""
    err = _validate("SEARCH_URL", "")
    assert err is not None
    assert "at least 1" in err


def test_validate_scroll_iterations_range():
    """_validate() rejects SCROLL_ITERATIONS out of range."""
    err = _validate("SCROLL_ITERATIONS", 0)
    assert err is not None
    assert "at least 1" in err

    err = _validate("SCROLL_ITERATIONS", 51)
    assert err is not None
    assert "at most 50" in err


def test_validate_scroll_iterations_valid():
    """_validate() accepts SCROLL_ITERATIONS in range."""
    err = _validate("SCROLL_ITERATIONS", 10)
    assert err is None


def test_validate_headless_boolean():
    """_validate() accepts boolean for HEADLESS."""
    err = _validate("HEADLESS", True)
    assert err is None
    err = _validate("HEADLESS", False)
    assert err is None


def test_validate_headless_rejects_string():
    """_validate() rejects string for HEADLESS (must be boolean)."""
    err = _validate("HEADLESS", "true")
    assert err is not None
    assert "boolean" in err


def test_validate_jitter_seconds_format():
    """_validate() accepts JITTER_SECONDS as 2-element list."""
    err = _validate("JITTER_SECONDS", [30, 120])
    assert err is None

    err = _validate("JITTER_SECONDS", [1, 2, 3])
    assert err is not None
    assert "2-element" in err


def test_validate_jitter_seconds_negative():
    """_validate() rejects negative JITTER_SECONDS values."""
    err = _validate("JITTER_SECONDS", [-1, 120])
    assert err is not None
    assert "non-negative" in err


def test_validate_recommend_threshold_range():
    """_validate() accepts RECOMMEND_THRESHOLD in range."""
    err = _validate("RECOMMEND_THRESHOLD", 7)
    assert err is None
    err = _validate("RECOMMEND_THRESHOLD", 0)
    assert err is None
    err = _validate("RECOMMEND_THRESHOLD", 10)
    assert err is None

    err = _validate("RECOMMEND_THRESHOLD", -1)
    assert err is not None
    err = _validate("RECOMMEND_THRESHOLD", 11)
    assert err is not None


def test_validate_scrape_interval_hours_min():
    """_validate() rejects SCRAPE_INTERVAL_HOURS below 0.5."""
    err = _validate("SCRAPE_INTERVAL_HOURS", 0.1)
    assert err is not None
    assert "at least 0.5" in err


def test_validate_string_coercion_for_int():
    """_validate() coerces string to int for convenience."""
    # This should pass because the validator coerces strings to int
    err = _validate("SCROLL_ITERATIONS", "10")
    assert err is None


def test_validate_string_coercion_for_float():
    """_validate() coerces string to float for SCRAPE_INTERVAL_HOURS."""
    err = _validate("SCRAPE_INTERVAL_HOURS", "4.0")
    assert err is None


if __name__ == "__main__":
    test_validate_unknown_setting()
    test_validate_search_url_min_length()
    test_validate_scroll_iterations_range()
    test_validate_scroll_iterations_valid()
    test_validate_headless_boolean()
    test_validate_headless_rejects_string()
    test_validate_jitter_seconds_format()
    test_validate_jitter_seconds_negative()
    test_validate_recommend_threshold_range()
    test_validate_scrape_interval_hours_min()
    test_validate_string_coercion_for_int()
    test_validate_string_coercion_for_float()
    print("All tests passed!")
