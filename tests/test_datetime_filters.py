"""Regression tests for finding 2.1 — the 'since' filter and the new_today
stat must compare timestamps correctly even though scraped_at is stored as
ISO-8601 with a 'T' separator and timezone offset (parser.py format).

Historical bug: plain string comparison against SQLite's space-separated
datetime('now', ...) output let every row from the boundary date through,
because 'T' (0x54) sorts above any digit or space on equal date prefixes.
"""

import sys
from datetime import UTC, datetime, timedelta
from datetime import time as dtime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import storage
import viewer
import viewer_shared


@pytest.fixture()
def seeded_client(tmp_path, monkeypatch):
    db_path = tmp_path / "listings.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setattr(viewer_shared, "DB_PATH", db_path)
    storage.init_db()

    with viewer_shared._connect() as conn:
        cutoff = conn.execute("SELECT datetime('now','-1 day')").fetchone()[0]
    cutoff_dt = datetime.fromisoformat(cutoff)  # 'YYYY-MM-DD HH:MM:SS', UTC

    # The discriminating rows sit at 00:00:01 on boundary dates; within the
    # first second of a UTC day they would legitimately fall inside the
    # window, so skip those runs rather than assert something false.
    if cutoff_dt.time() <= dtime(0, 0, 1):
        pytest.skip("boundary rows indistinguishable within 1s of midnight UTC")

    cutoff_date = cutoff_dt.date()
    rows = {
        # 1-day window rows
        "today_row": f"{(cutoff_date + timedelta(days=1)).isoformat()}T00:00:01.000000+00:00",
        "boundary_early": f"{cutoff_date.isoformat()}T00:00:01.000000+00:00",
        "boundary_late": f"{cutoff_date.isoformat()}T23:59:59.000000+00:00",
        "older_row": f"{(cutoff_date - timedelta(days=1)).isoformat()}T23:59:59.000000+00:00",
        "recent_row": datetime.now(UTC).isoformat(),
        # 7-day window rows (the 7-day cutoff date is cutoff date - 6 days)
        "d7_boundary": f"{(cutoff_date - timedelta(days=6)).isoformat()}T00:00:01.000000+00:00",
        "d7_inside": f"{(cutoff_date - timedelta(days=5)).isoformat()}T00:00:01.000000+00:00",
        "d7_older": f"{(cutoff_date - timedelta(days=7)).isoformat()}T23:59:59.000000+00:00",
    }
    with viewer_shared._connect() as conn:
        for listing_id, ts in rows.items():
            conn.execute(
                "INSERT INTO listings (listing_id, scraped_at, first_seen_at) "
                "VALUES (?, ?, ?)",
                (listing_id, ts, ts),
            )

    return viewer.app.test_client()


def _ids(client, since):
    resp = client.get(f"/api/listings?since={since}")
    assert resp.status_code == 200
    return {row["listing_id"] for row in resp.get_json()["listings"]}


def test_since_1d_excludes_boundary_day_row(seeded_client):
    got = _ids(seeded_client, "1d")
    # 00:00:01 on the cutoff date is before the cutoff time — must be excluded
    assert "boundary_early" not in got
    assert got == {"today_row", "boundary_late", "recent_row"}


def test_since_7d_excludes_boundary_day_row(seeded_client):
    got = _ids(seeded_client, "7d")
    assert "d7_boundary" not in got
    assert got == {
        "today_row", "boundary_early", "boundary_late",
        "recent_row", "d7_inside", "older_row",
    }


def test_stats_new_today_counts_only_real_window_rows(seeded_client):
    resp = seeded_client.get("/api/stats")
    assert resp.status_code == 200
    # today_row + boundary_late + recent_row; boundary_early and older_row out
    assert resp.get_json()["new_today"] == 3