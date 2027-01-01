"""Regression tests for finding 3.13 — --limit 0 used to mean "everything".

`if limit:` treated 0 as falsy, so `--limit 0` (or a hand-edited
BACKFILL_LIMIT_PER_RUN of 0) silently removed the limit and processed
every listing. Now both CLIs require --limit >= 1, and the library
sites use `if limit is not None:` so an explicit 0 means "do nothing"
instead of "do everything".
"""

import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import recommender
import storage

REPO = Path(__file__).parent.parent


@pytest.fixture()
def seeded_db(tmp_path, monkeypatch):
    db_path = tmp_path / "listings.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    storage.init_db()
    now = datetime.now(UTC).isoformat()
    with storage.connect() as conn:
        for i in range(3):
            conn.execute(
                "INSERT INTO listings (listing_id, scraped_at, first_seen_at) "
                "VALUES (?, ?, ?)",
                (f"L{i}", now, now),
            )
    return db_path


def test_zero_limit_scores_nothing(seeded_db):
    # `if limit:` used to treat 0 as "no limit" and score everything
    assert recommender._listings_to_score(limit=0) == []
    assert len(recommender._listings_to_score(limit=None)) == 3
    assert len(recommender._listings_to_score(limit=2)) == 2


def test_recommender_cli_rejects_bad_limits(monkeypatch):
    for bad in ("0", "-5"):
        monkeypatch.setattr(sys, "argv", ["recommender.py", "--limit", bad])
        with pytest.raises(SystemExit) as exc:
            recommender.main()
        assert exc.value.code == 2


def test_backfill_cli_rejects_zero_limit():
    # backfill has no main() to call in-process; run it as a script.
    # The parse error must fire before init_db, so no database is touched.
    proc = subprocess.run(
        [sys.executable, str(REPO / "backfill_images.py"), "--limit", "0"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 2
    assert "--limit" in proc.stderr