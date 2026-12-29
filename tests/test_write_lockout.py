"""Regression tests for finding 2.2 — network I/O (image downloads, Ollama
calls) must not happen inside an open write transaction.

Historical bug: save_listings() held one write transaction across the whole
batch including per-listing image downloads, and score_listings() held one
across the entire Ollama loop. SQLite's default 5s busy timeout meant viewer
writes (/api/review, downvote) failed with "database is locked" while a
scrape or recommend run was in flight.

Both tests stand in for slow network I/O with sleeps and issue a
viewer-style UPDATE partway through; on the old code the UPDATE blocks and
fails once the 5s grace expires.
"""

import sqlite3
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import recommender
import storage
import viewer_shared


@pytest.fixture()
def db(tmp_path, monkeypatch):
    db_path = tmp_path / "listings.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setattr(viewer_shared, "DB_PATH", db_path)
    monkeypatch.setattr(recommender, "DB_PATH", db_path)
    storage.init_db()
    now = datetime.now(UTC).isoformat()
    with viewer_shared._connect() as conn:
        conn.execute(
            "INSERT INTO listings (listing_id, scraped_at, first_seen_at) "
            "VALUES (?, ?, ?)",
            ("target", now, now),
        )
    return db_path


def _viewer_write_after(delay, result):
    """Simulates a viewer request (/api/review) landing `delay` seconds in."""
    def run():
        time.sleep(delay)
        try:
            with viewer_shared._connect() as conn:
                conn.execute(
                    "UPDATE listings SET reviewed=1 WHERE listing_id='target'"
                )
            result["ok"] = True
        except sqlite3.OperationalError as exc:
            result["ok"] = False
            result["error"] = str(exc)
    return run


def test_save_listings_downloads_outside_write_transaction(db, monkeypatch):
    monkeypatch.setattr(
        storage, "get_settings", lambda: {"DOWNLOAD_IMAGES": True}
    )

    def fake_download(listing_id, url):
        time.sleep(0.5)  # stands in for slow network I/O

    monkeypatch.setattr(storage, "_download_image", fake_download)

    result = {}
    writer = threading.Thread(target=_viewer_write_after(0.6, result))
    writer.start()

    batch = [
        {
            "listing_id": f"n{i}", "lister_id": "L", "title": f"T{i}",
            "price": 10.0, "size": "M", "is_nwt": 0, "title_says_nwt": 0,
            "post_url": f"https://poshmark.com/listing/n{i}",
            "image_url": f"https://example.com/{i}.jpg",
            "description": None,
            "scraped_at": datetime.now(UTC).isoformat(),
        }
        for i in range(3)
    ]
    new_count, total = storage.save_listings(batch)
    writer.join()

    assert new_count == 3 and total == 3
    assert result == {"ok": True}, f"viewer write locked out mid-batch: {result}"


def test_score_listings_commits_outside_ollama_calls(db, monkeypatch):
    now = datetime.now(UTC).isoformat()
    with viewer_shared._connect() as conn:
        # 'target' already has a score so only L0-L2 are picked up for scoring
        conn.execute("UPDATE listings SET score = 5.0 WHERE listing_id='target'")
        for i in range(3):
            conn.execute(
                "INSERT INTO listings (listing_id, scraped_at, first_seen_at) "
                "VALUES (?, ?, ?)",
                (f"L{i}", now, now),
            )

    class FakeClient:
        def chat(self, **kwargs):
            time.sleep(0.4)  # stands in for one Ollama call
            return {"message": {"content": '{"score": 8, "reason": "fits"}'}}

    class FakeOllama:
        @staticmethod
        def Client(timeout=None):
            return FakeClient()

    monkeypatch.setattr(recommender, "ollama", FakeOllama)

    result = {}
    writer = threading.Thread(target=_viewer_write_after(0.5, result))
    writer.start()

    scored, skipped = recommender.score_listings({"style": "minimalist"})
    writer.join()

    assert scored == 3 and skipped == 0
    assert result == {"ok": True}, f"viewer write locked out mid-scoring: {result}"
    with viewer_shared._connect() as conn:
        scores = {
            row["listing_id"]: row["score"]
            for row in conn.execute(
                "SELECT listing_id, score FROM listings "
                "WHERE listing_id IN ('L0', 'L1', 'L2')"
            )
        }
    assert scores == {"L0": 8.0, "L1": 8.0, "L2": 8.0}