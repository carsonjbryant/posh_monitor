"""Regression tests for finding 3.9 — one connection helper for the whole app.

Before, four modules each carried their own sqlite3 connect code
(storage, recommender, viewer_shared, backfill_images). They had drifted:
viewer_shared's lacked the WAL pragma and none set a busy timeout, so
concurrent writers failed with 'database is locked' after the 5s default.
All modules now share storage.connect(), which sets the Row factory, WAL
mode, and a 15s busy timeout, and reads storage.DB_PATH at call time.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import storage


def test_shared_connect_sets_wal_and_busy_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "listings.db")
    conn = storage.connect()
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 15000
        assert conn.row_factory is not None
    finally:
        conn.close()


def test_all_modules_share_the_one_helper():
    # recommender and viewer_shared alias-import storage.connect so their
    # existing call sites keep working; backfill uses it directly. Pin that
    # they really are the same function — a re-forked helper would
    # silently lose the WAL pragma and busy timeout.
    import backfill_images
    import recommender
    import viewer_shared

    assert recommender._connect is storage.connect
    assert viewer_shared._connect is storage.connect
    assert backfill_images.connect is storage.connect