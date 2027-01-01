"""Regression tests for findings 3.1 and 3.5 — analytics ignoring user settings.

3.1: the "recommended" breakdown count hardcoded `score >= 7` while the
settings page lets users change RECOMMEND_THRESHOLD (and the JS threshold
line already used the configured value). The SQL now takes the threshold
as a bound parameter from get_settings().

3.5: the Bayesian Blocks cache TTL was computed once at import time from
config.py (`from config import SCRAPE_INTERVAL_HOURS`), so a settings.json
override of the scrape interval never took effect. The TTL is now read
per call via get_settings().
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parent.parent))

import routes.analytics as analytics_routes
import settings as settings_mod
import storage
import viewer_shared
from routes.analytics import _get_cached_bayes_bins, analytics_bp


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Isolated DB with four scored listings (6, 6, 8, 8) and a Flask client."""
    db_path = tmp_path / "listings.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    storage.init_db()

    with viewer_shared._connect() as conn:
        for listing_id, score in [("s6a", 6.0), ("s6b", 6.0), ("s8a", 8.0), ("s8b", 8.0)]:
            conn.execute(
                "INSERT INTO listings (listing_id, score, scraped_at, first_seen_at) "
                "VALUES (?, ?, datetime('now'), datetime('now'))",
                (listing_id, score),
            )

    app = Flask(__name__)
    app.register_blueprint(analytics_bp)
    return app.test_client()


@pytest.fixture()
def settings_override(tmp_path, monkeypatch):
    """Point the settings module at a temp overrides file."""
    path = tmp_path / "settings.json"
    monkeypatch.setattr(settings_mod, "_SETTINGS_FILE", path)
    return path


# ── 3.1: recommended count follows RECOMMEND_THRESHOLD ─────────────────────

def test_recommended_count_uses_default_threshold(client):
    breakdown = client.get("/api/analytics").get_json()["breakdown"]
    # default threshold is 7: only the two 8.0 scores qualify
    assert breakdown["recommended"] == 2


def test_recommended_count_follows_override(client, settings_override):
    settings_override.write_text(
        json.dumps({"RECOMMEND_THRESHOLD": 6}), encoding="utf-8"
    )
    breakdown = client.get("/api/analytics").get_json()["breakdown"]
    # threshold lowered to 6: all four scores qualify
    assert breakdown["recommended"] == 4


# ── 3.5: Bayes cache TTL follows SCRAPE_INTERVAL_HOURS at call time ────────

@pytest.fixture()
def clean_bayes_cache():
    snapshot = dict(analytics_routes._bayes_cache)
    analytics_routes._bayes_cache.update({"bins": None, "computed_at": 0.0})
    yield analytics_routes._bayes_cache
    analytics_routes._bayes_cache.clear()
    analytics_routes._bayes_cache.update(snapshot)


def test_bayes_ttl_is_read_per_call(clean_bayes_cache, settings_override):
    prices = [float(i) for i in range(1, 30)]

    # Huge interval → the second call must serve from cache
    settings_override.write_text(
        json.dumps({"SCRAPE_INTERVAL_HOURS": 1000}), encoding="utf-8"
    )
    _get_cached_bayes_bins(prices)
    stamp = clean_bayes_cache["computed_at"]
    assert stamp > 0
    _get_cached_bayes_bins(prices)
    assert clean_bayes_cache["computed_at"] == stamp  # cached, not recomputed

    # Zero interval → TTL expired instantly → must recompute
    settings_override.write_text(
        json.dumps({"SCRAPE_INTERVAL_HOURS": 0}), encoding="utf-8"
    )
    _get_cached_bayes_bins(prices)
    assert clean_bayes_cache["computed_at"] != stamp  # recomputed

    # And the old module-level snapshot is gone
    assert not hasattr(analytics_routes, "_BAYES_CACHE_TTL")


# ── 5.9: unscored stat excludes downvoted listings ─────────────────────────

def test_unscored_stat_excludes_downvoted(client):
    """Downvoted listings are never scored by normal runs, so they must not
    inflate the pending-work badge (finding 5.9)."""
    now = datetime.now(UTC).isoformat()
    with viewer_shared._connect() as conn:
        conn.execute(
            "INSERT INTO listings (listing_id, scraped_at, first_seen_at) "
            "VALUES ('u1', ?, ?)", (now, now))
        conn.execute(
            "INSERT INTO listings (listing_id, downvoted, scraped_at, first_seen_at) "
            "VALUES ('u2', 1, ?, ?)", (now, now))
    stats = client.get("/api/stats").get_json()
    assert stats["unscored"] == 1  # u1 counts; u2 (downvoted) does not