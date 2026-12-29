"""Regression tests for finding 2.3 — the posh save endpoint blocked the
request for up to 30 s and then reported outright failure ("Timed out
waiting for browser.") even though the background save thread could still
succeed seconds later.

The endpoint now waits at most POSH_SAVE_TIMEOUT_S and, when that expires,
returns status "timeout" ("may still complete") instead of claiming
failure. The frontend shows a neutral warning for that status.
"""

import asyncio
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parent.parent))

import routes.posh as posh_routes
import storage
import viewer_shared
from routes.posh import posh_bp


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "listings.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setattr(viewer_shared, "DB_PATH", db_path)
    storage.init_db()
    now = datetime.now(UTC).isoformat()
    with viewer_shared._connect() as conn:
        conn.execute(
            "INSERT INTO listings (listing_id, post_url, scraped_at, first_seen_at) "
            "VALUES (?, ?, ?, ?)",
            ("L1", "https://poshmark.com/listing/L1", now, now),
        )

    session_file = tmp_path / "posh_session.json"
    session_file.write_text("{}")
    monkeypatch.setattr(posh_routes, "SESSION_FILE", session_file)

    app = Flask(__name__)
    app.register_blueprint(posh_bp)
    return app.test_client()


def test_save_completes_within_timeout(client, monkeypatch):
    async def fake_save(post_url):
        return {"ok": True, "status": "saved", "message": "Saved to Poshmark account."}

    monkeypatch.setattr(posh_routes, "_playwright_save", fake_save)
    monkeypatch.setattr(posh_routes, "POSH_SAVE_TIMEOUT_S", 5)

    resp = client.post("/api/posh_save/L1")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "saved"


def test_timeout_reports_may_still_complete_instead_of_failure(client, monkeypatch):
    clicked = threading.Event()

    async def slow_save(post_url):
        await asyncio.sleep(1.0)  # stands in for slow browser work
        clicked.set()             # the like button lands AFTER the response
        return {"ok": True, "status": "saved", "message": "Saved to Poshmark account."}

    monkeypatch.setattr(posh_routes, "_playwright_save", slow_save)
    monkeypatch.setattr(posh_routes, "POSH_SAVE_TIMEOUT_S", 0.2)

    t0 = time.monotonic()
    resp = client.post("/api/posh_save/L1")
    elapsed = time.monotonic() - t0

    data = resp.get_json()
    assert elapsed < 0.9              # responded at the timeout, not after the save
    assert data["ok"] is False
    assert data["status"] == "timeout"
    assert "may still" in data["message"]
    # The save really did finish — after the response already left
    assert clicked.wait(3)