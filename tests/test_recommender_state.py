"""Regression tests for findings 5.5 and 5.7.

5.5: _unload_model ran only on the success return path — the no-profile
early return, any exception from score_listings, and the CLI
--profile-only path all left the Ollama model loaded in memory. Unload
now runs on every exit path of run_recommender and of the CLI profile
build (_unload_model itself is a no-op when the model was never loaded).

5.7: the running flag was checked in the request handler but set inside
the background thread — two simultaneous POSTs could both pass the
check and start two runs. The claim is now atomic: running=True is set
under a lock before the response is sent.
"""

import json
import logging
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).parent.parent))

import recommender
import settings as settings_mod
import storage
import viewer_shared
from routes.recommender import recommender_bp
from viewer_shared import _recommender_state


@pytest.fixture()
def scratch_env(tmp_path, monkeypatch):
    """Isolated DB, profile cache, and settings file."""
    db_path = tmp_path / "listings.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setattr(recommender, "PROFILE_FILE", tmp_path / "taste_profile.json")
    monkeypatch.setattr(settings_mod, "_SETTINGS_FILE", tmp_path / "settings.json")
    storage.init_db()
    return db_path


@pytest.fixture()
def unload_recorder(monkeypatch):
    calls = []
    monkeypatch.setattr(recommender, "_unload_model", lambda cfg: calls.append(cfg))
    return calls


# ── 5.5: unload on every exit path ──────────────────────────────────────────

def test_early_return_unloads_model(scratch_env, unload_recorder):
    """No saved listings → clean error AND the unload step still runs."""
    result = recommender.run_recommender()
    assert result["ok"] is False
    assert unload_recorder, "unload skipped on the early-return path (5.5)"


def test_cli_profile_only_unloads_model(scratch_env, unload_recorder, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["recommender.py", "--profile-only"])
    recommender.main()
    capsys.readouterr()  # discard the "Failed to build profile" output
    assert unload_recorder, "CLI --profile-only never unloaded the model (5.5)"


def test_success_path_unloads_model(scratch_env, unload_recorder, monkeypatch):
    now = datetime.now(UTC).isoformat()
    with viewer_shared._connect() as conn:
        conn.execute(
            "INSERT INTO listings (listing_id, title, interested, scraped_at, first_seen_at) "
            "VALUES ('s1', 'Saved shirt', 1, ?, ?)", (now, now),
        )

    profile_json = json.dumps({"style": "minimalist", "avoided_brands": []})
    score_json = json.dumps({"score": 8, "reason": "fits"})

    class FakeClient:
        def chat(self, **kwargs):
            system = kwargs["messages"][0]["content"]
            content = profile_json if "fashion assistant" in system else score_json
            return {"message": {"content": content}}

    class FakeOllama:
        @staticmethod
        def Client(timeout=None):
            return FakeClient()

    monkeypatch.setattr(recommender, "ollama", FakeOllama)

    result = recommender.run_recommender(force_profile=True)
    assert result["ok"] is True and result["scored"] == 1
    assert unload_recorder, "success path must unload (regression guard)"


# ── 5.7: atomic claim of the running flag ───────────────────────────────────

@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "listings.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    storage.init_db()
    _recommender_state.update({
        "running": False, "status": "idle", "progress": 0, "total": 0, "message": "",
    })
    app = Flask(__name__)
    app.register_blueprint(recommender_bp)
    yield app.test_client()
    _recommender_state.update({
        "running": False, "status": "idle", "progress": 0, "total": 0, "message": "",
    })


def test_second_request_rejected_while_running(client, monkeypatch):
    def slow_run(**kwargs):
        time.sleep(1.5)
        return {"ok": True, "scored": 0, "skipped": 0, "profile": {}}

    monkeypatch.setattr(recommender, "run_recommender", slow_run)

    first = client.post("/api/recommend", json={})
    assert first.status_code == 200
    # The claim is set synchronously before the response, so the second
    # request lands while the first run is still sleeping.
    second = client.post("/api/recommend", json={})
    assert second.status_code == 409

    # Let the background run finish so state resets cleanly for other tests.
    deadline = time.time() + 5
    while _recommender_state["running"] and time.time() < deadline:
        time.sleep(0.1)
    assert _recommender_state["status"] == "done"


# ── _unload_model guard: real client return shapes (found post-merge) ──────
#
# The guard that skips the unload when the model isn't loaded crashed on the
# current ollama client's typed ProcessResponse: iterating it yields
# (key, value) tuples instead of model entries, so the check raised, the
# failure was logged at debug level (invisible under INFO logging), and the
# unload request was never sent — the model stayed resident until Ollama's
# own keep-alive timer fired. These tests pin the guard against every shape
# the client can return.


class _FakeOllamaModule:
    """Stand-in for the ollama module: canned ps() result, recorded generate()."""

    def __init__(self, ps_result):
        self._ps_result = ps_result
        self.generate_calls = []

    def ps(self):
        return self._ps_result

    def generate(self, **kwargs):
        self.generate_calls.append(kwargs)
        return {}


@pytest.fixture()
def unload_cfg():
    return {"OLLAMA_MODEL": "qwen3.5:9b"}


def test_unload_fires_for_typed_response(unload_cfg, monkeypatch):
    # New-style client: typed object with a .models attribute of Model entries.
    fake = _FakeOllamaModule(
        SimpleNamespace(models=[SimpleNamespace(name="qwen3.5:9b", model="qwen3.5:9b")])
    )
    monkeypatch.setattr(recommender, "ollama", fake)
    recommender._unload_model(unload_cfg)
    assert len(fake.generate_calls) == 1
    assert fake.generate_calls[0]["keep_alive"] == "0s"


def test_unload_fires_for_dict_response(unload_cfg, monkeypatch):
    # Old-style client: plain dict with a "models" key.
    fake = _FakeOllamaModule({"models": [{"name": "qwen3.5:9b"}]})
    monkeypatch.setattr(recommender, "ollama", fake)
    recommender._unload_model(unload_cfg)
    assert len(fake.generate_calls) == 1


def test_unload_skips_when_model_absent(unload_cfg, monkeypatch):
    # A different model is loaded — no unload request for ours.
    fake = _FakeOllamaModule(
        SimpleNamespace(models=[SimpleNamespace(name="llama3:8b", model="llama3:8b")])
    )
    monkeypatch.setattr(recommender, "ollama", fake)
    recommender._unload_model(unload_cfg)
    assert fake.generate_calls == []


def test_unload_skips_when_nothing_loaded(unload_cfg, monkeypatch):
    fake = _FakeOllamaModule(SimpleNamespace(models=[]))
    monkeypatch.setattr(recommender, "ollama", fake)
    recommender._unload_model(unload_cfg)
    assert fake.generate_calls == []


def test_unload_failure_is_logged_at_warning(unload_cfg, monkeypatch, caplog):
    # A failed unload leaves VRAM occupied — it must be visible in the log.
    class _Boom:
        def ps(self):
            raise RuntimeError("connection refused")

    monkeypatch.setattr(recommender, "ollama", _Boom())
    with caplog.at_level(logging.WARNING, logger="recommender"):
        recommender._unload_model(unload_cfg)  # must not raise
    assert "unload failed" in caplog.text