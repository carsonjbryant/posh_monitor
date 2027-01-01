"""Regression tests for findings 2.7 and 2.8 in routes/recommender.py.

2.7: a string/negative "limit" used to flow straight into the SQL LIMIT
clause — strings crashed the scoring query, negatives silently meant "all
rows". The route now coerces to int (400 on failure) and clamps to
1..MAX_SCORE_LIMIT.

2.8: the old progress heuristic guessed the phase from counters and got
it wrong in both directions. The callback now carries an explicit phase,
and the internal _phase/_last_total keys no longer leak into
/api/recommend/status.

The recommender itself is never called — run_recommender is patched with
a fake, so no Ollama or database access is needed.
"""

import sys
import threading
import time
from pathlib import Path

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parent.parent))

import recommender
from routes.recommender import recommender_bp
from viewer_shared import _recommender_state


@pytest.fixture()
def client():
    app = Flask(__name__)
    app.register_blueprint(recommender_bp)
    return app.test_client()


@pytest.fixture()
def state():
    snapshot = dict(_recommender_state)
    _recommender_state.update({
        "running": False, "progress": 0, "total": 0,
        "status": "idle", "message": "",
    })
    yield _recommender_state
    # Let the background thread finish its finally-block before restoring,
    # so a slow thread can't bleed into the next test.
    for _ in range(100):
        if not _recommender_state["running"]:
            break
        time.sleep(0.02)
    _recommender_state.clear()
    _recommender_state.update(snapshot)


def _fake_runner(monkeypatch, captured, done):
    """Stand in for recommender.run_recommender; records its kwargs."""
    def fake_run(**kwargs):
        captured.update(kwargs)
        done.set()
        return {"ok": True, "scored": 1, "skipped": 0}
    monkeypatch.setattr(recommender, "run_recommender", fake_run)


# ── 2.7: limit validation ────────────────────────────────────────────────

@pytest.mark.parametrize("payload,expected", [
    ({"limit": -5}, 1),        # negatives clamp up to 1 (used to mean "all rows")
    ({"limit": 0}, 1),         # 0 clamps to 1 (used to mean "all rows")
    ({"limit": 10**6}, 500),   # huge values clamp to the cap
    ({"limit": "25"}, 25),     # numeric strings coerce
    ({"limit": 12}, 12),       # ordinary values pass through
])
def test_limit_is_coerced_and_clamped(client, state, monkeypatch, payload, expected):
    captured, done = {}, threading.Event()
    _fake_runner(monkeypatch, captured, done)

    resp = client.post("/api/recommend", json=payload)
    assert resp.status_code == 200
    assert done.wait(5)
    assert captured["limit"] == expected


@pytest.mark.parametrize("payload", [
    {"limit": "abc"},      # used to crash the SQL query downstream
    {"limit": {"x": 1}},
    {"limit": [3]},
])
def test_limit_non_numeric_is_rejected(client, state, monkeypatch, payload):
    captured, done = {}, threading.Event()
    _fake_runner(monkeypatch, captured, done)

    resp = client.post("/api/recommend", json=payload)
    assert resp.status_code == 400
    assert not done.is_set()  # no background thread was started


def test_missing_limit_means_all(client, state, monkeypatch):
    captured, done = {}, threading.Event()
    _fake_runner(monkeypatch, captured, done)

    resp = client.post("/api/recommend", json={})
    assert resp.status_code == 200
    assert done.wait(5)
    assert captured["limit"] is None


# ── 2.8: explicit-phase progress messages ────────────────────────────────

def test_progress_messages_use_explicit_phase(client, state, monkeypatch):
    seen, done = [], threading.Event()

    def fake_run(**kwargs):
        cb = kwargs["progress_cb"]
        # Feed the real call sequence: profile starts at 0, scoring at 1.
        for phase, current, total in [
            ("profile", 0, 4), ("profile", 2, 4),
            ("scoring", 1, 10), ("scoring", 9, 10),
        ]:
            cb(phase, current, total)
            seen.append(state["message"])
        done.set()
        return {"ok": True, "scored": 10, "skipped": 0}

    monkeypatch.setattr(recommender, "run_recommender", fake_run)

    resp = client.post("/api/recommend", json={})
    assert resp.status_code == 200
    assert done.wait(5)

    assert seen == [
        "Building taste profile…",
        "Building taste profile: 2/4 listings…",
        "Scoring listing 1 of 10…",
        "Scoring listing 9 of 10…",
    ]

    # The internal counter keys are gone — the status endpoint can't leak them
    status = client.get("/api/recommend/status").get_json()
    assert "_phase" not in status
    assert "_last_total" not in status


def test_second_request_while_running_is_rejected(client, state):
    _recommender_state["running"] = True
    resp = client.post("/api/recommend", json={})
    assert resp.status_code == 409