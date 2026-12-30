"""Regression tests for findings 5.6 and 5.8 — LLM output hardening.

5.6: scores were written to the DB unclamped — a model returning 42
produced histogram buckets outside the 0-10 labels, and NaN (which
json.loads happily parses) slipped through unbounded. Scores are now
clamped to [0, 10]; non-finite values count as malformed output and
skip like bad JSON; reason=null no longer stores the literal string
"None".

5.8: a listing flagged both saved AND downvoted landed in BOTH the
LIKED and DOWNVOTED taste-profile sets — contradictory signal to the
LLM. Downvote now wins: such listings appear only in the DOWNVOTED set.
"""

import sys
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
    storage.init_db()
    return db_path


def _seed(listing_id, **flags):
    now = datetime.now(UTC).isoformat()
    cols = ", ".join(["listing_id", *flags, "scraped_at", "first_seen_at"])
    marks = ", ".join(["?"] * (len(flags) + 3))  # listing_id + flags + 2 timestamps
    with viewer_shared._connect() as conn:
        conn.execute(
            f"INSERT INTO listings ({cols}) VALUES ({marks})",
            [listing_id, *flags.values(), now, now],
        )


def _fake_ollama_for(content):
    """FakeOllama whose every chat response is the given JSON string."""
    class FakeClient:
        def chat(self, **kwargs):
            return {"message": {"content": content}}

    class FakeOllama:
        @staticmethod
        def Client(timeout=None):
            return FakeClient()

    return FakeOllama


def _score_of(listing_id):
    with viewer_shared._connect() as conn:
        return conn.execute(
            "SELECT score FROM listings WHERE listing_id = ?", (listing_id,)
        ).fetchone()["score"]


# ── 5.6: score clamping and malformed output ────────────────────────────────

@pytest.mark.parametrize(
    "raw_score, expected",
    [
        ("42", 10.0),   # far above range → clamped
        ("-3", 0.0),    # negative → clamped
        ("7.5", 7.5),   # in range, fractional → unchanged (plain clamp)
        ("10", 10.0),   # boundary → unchanged
        ("0", 0.0),     # boundary → unchanged
    ],
)
def test_score_clamped_to_range(db, monkeypatch, raw_score, expected):
    _seed("L1")
    monkeypatch.setattr(
        recommender, "ollama",
        _fake_ollama_for(f'{{"score": {raw_score}, "reason": "fits"}}'),
    )
    scored, skipped = recommender.score_listings({"style": "minimalist"})
    assert scored == 1 and skipped == 0
    assert _score_of("L1") == expected


def test_nan_score_skipped_as_malformed(db, monkeypatch):
    _seed("L1")
    # json.loads accepts the NaN literal, so this used to store a NaN score
    monkeypatch.setattr(
        recommender, "ollama",
        _fake_ollama_for('{"score": NaN, "reason": "x"}'),
    )
    scored, skipped = recommender.score_listings({"style": "minimalist"})
    assert scored == 0 and skipped == 1
    assert _score_of("L1") is None


def test_null_reason_stored_as_empty(db, monkeypatch):
    _seed("L1")
    monkeypatch.setattr(
        recommender, "ollama",
        _fake_ollama_for('{"score": 7, "reason": null}'),
    )
    scored, _ = recommender.score_listings({"style": "minimalist"})
    assert scored == 1
    with viewer_shared._connect() as conn:
        reason = conn.execute(
            "SELECT score_reason FROM listings WHERE listing_id = 'L1'"
        ).fetchone()["score_reason"]
    assert reason == ""  # used to store the literal string "None"


# ── 5.8: downvote wins for doubly-flagged listings ──────────────────────────

def test_doubly_flagged_listing_in_downvoted_set_only(db):
    _seed("save_only", interested=1)
    _seed("down_only", downvoted=1)
    _seed("both", interested=1, downvoted=1)

    saved_ids = {r["listing_id"] for r in recommender._saved_listings_for_profile()}
    down_ids = {r["listing_id"] for r in recommender._downvoted_listings_for_profile()}

    assert saved_ids == {"save_only"}
    assert down_ids == {"down_only", "both"}