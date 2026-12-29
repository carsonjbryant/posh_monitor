"""Regression tests for the recommender error path (Phase 1.1).

Historical bug: build_taste_profile signalled errors via a module-level
_last_build_error variable that was never actually written (missing `global`),
while run_recommender read that name before assigning it — raising
UnboundLocalError instead of returning a clean {"ok": False, ...} response.
build_taste_profile now returns (profile, error) explicitly.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import recommender
import storage
import viewer_shared


@pytest.fixture()
def scratch_env(tmp_path, monkeypatch):
    """Empty temporary DB + profile cache, isolated from the real data dir.

    Schema mirrors what main.py + viewer.py produce (base tables + review
    columns + score columns). NOTE: the recommender CLI run standalone does
    not itself guarantee the review columns — tracked as a follow-up finding.
    """
    db_path = tmp_path / "listings.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setattr(recommender, "DB_PATH", db_path)
    monkeypatch.setattr(viewer_shared, "DB_PATH", db_path)
    monkeypatch.setattr(recommender, "PROFILE_FILE", tmp_path / "taste_profile.json")
    storage.init_db()
    viewer_shared._ensure_review_columns()
    recommender._ensure_score_columns()
    return db_path


def test_run_recommender_no_saved_listings_returns_error(scratch_env):
    """The historical UnboundLocalError path must now return a clean error."""
    result = recommender.run_recommender()
    assert result["ok"] is False
    assert "no saved listings" in result["error"]


def test_build_taste_profile_returns_explicit_error(scratch_env):
    """build_taste_profile surfaces failures via its return value, not globals."""
    profile, error = recommender.build_taste_profile()
    assert profile == {}
    assert "no saved listings" in error


def test_empty_cached_profile_reports_error(scratch_env):
    """Cached-but-empty profile must surface its own error message."""
    recommender.PROFILE_FILE.write_text(
        json.dumps({
            "_meta": {
                "saved_count": 0,
                "downvoted_count": 0,
                "saved_notes_count": 0,
                "downvoted_notes_count": 0,
            },
            "profile": {},
        }),
        encoding="utf-8",
    )
    profile, error = recommender.build_taste_profile()
    assert profile == {}
    assert "cached profile is empty" in error