"""Regression test: viewer on a fresh DB must not 500 on missing columns (Phase 1.2).

Historical bug: viewer.main() created the base schema and review columns but
never the recommender's score/score_reason columns, so /api/listings and
/api/stats failed with "no such column: score" until the recommender happened
to run first.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import recommender
import storage
import viewer
import viewer_shared


@pytest.fixture()
def fresh_viewer_client(tmp_path, monkeypatch):
    db_path = tmp_path / "listings.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setattr(viewer_shared, "DB_PATH", db_path)
    monkeypatch.setattr(recommender, "DB_PATH", db_path)

    viewer._ensure_schema()  # exact startup sequence used by viewer.main()

    return viewer.app.test_client()


def test_listings_endpoint_works_on_fresh_db(fresh_viewer_client):
    resp = fresh_viewer_client.get("/api/listings")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["listings"] == []
    assert data["total"] == 0


def test_stats_endpoint_works_on_fresh_db(fresh_viewer_client):
    resp = fresh_viewer_client.get("/api/stats")
    assert resp.status_code == 200