"""Index template rendering: safe threshold injection and local-only assets.

Guards Phase 4 findings 4.3 (RECOMMEND_THRESHOLD reaches inline JS through
|tojson instead of raw Jinja interpolation) and 4.5 (Chart.js is served from
static/vendor — no public CDN references remain in the template).
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import settings as settings_mod
import storage
import viewer


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "listings.db")
    viewer._ensure_schema()
    return viewer.app.test_client()


def test_index_renders_threshold_and_local_assets(client):
    html = client.get("/").get_data(as_text=True)
    assert "const RECOMMEND_THRESHOLD = 7;" in html    # |tojson of the default int
    assert "/static/vendor/chart.umd.min.js" in html   # vendored Chart.js
    assert '<script src="https://' not in html         # every <script> is local now (4.5)


def test_vendored_chartjs_is_served(client):
    r = client.get("/static/vendor/chart.umd.min.js")
    assert r.status_code == 200
    assert len(r.data) > 100_000                       # the real bundle, not a stub


def test_threshold_override_reaches_template(client, tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.json"
    settings_file.write_text('{"RECOMMEND_THRESHOLD": 6}', encoding="utf-8")
    monkeypatch.setattr(settings_mod, "_SETTINGS_FILE", settings_file)
    html = client.get("/").get_data(as_text=True)
    assert "const RECOMMEND_THRESHOLD = 6;" in html


def test_favicon_is_declared_and_served(client):
    html = client.get("/").get_data(as_text=True)
    assert '/static/favicon.svg' in html
    r = client.get("/static/favicon.svg")
    assert r.status_code == 200
    assert r.data.startswith(b"<svg")