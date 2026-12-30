"""Analytics API routes (stats + charts data)."""

import time
from threading import Lock

from flask import Blueprint, jsonify, request

from bayesian_blocks import bayesian_blocks_log_transform
from settings import get_settings
from viewer_shared import _connect

analytics_bp = Blueprint("analytics", __name__)

# ── Bayesian Blocks cache ──────────────────────────────────────────────────────
# Price distribution changes slowly (new listings every scrape cycle). Cache
# the adaptive bins and recompute only after SCRAPE_INTERVAL_HOURS elapses.
# The TTL is read per call via get_settings() so settings.json overrides take
# effect (finding 3.5 — a module-level import froze the config.py default).
_bayes_cache = {"bins": None, "computed_at": 0.0}
_bayes_lock = Lock()  # protect concurrent recomputation


def _get_cached_bayes_bins(prices: list[float]) -> list[float]:
    """Return cached bins or compute fresh if TTL expired.

    First call triggers computation (~1s); subsequent calls use cache.
    """
    ttl = get_settings()["SCRAPE_INTERVAL_HOURS"] * 3600
    with _bayes_lock:
        now = time.time()
        if _bayes_cache["bins"] is not None and (now - _bayes_cache["computed_at"] < ttl):
            return _bayes_cache["bins"]
        # Recompute (first call or TTL expired)
        _bayes_cache["bins"] = bayesian_blocks_log_transform(prices)
        _bayes_cache["computed_at"] = now
        return _bayes_cache["bins"]


@analytics_bp.route("/api/stats")
def api_stats():
    with _connect() as conn:
        total     = conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        new_today = conn.execute(
            # julianday() on both sides — scraped_at is ISO-8601 with 'T'+offset;
            # plain string comparison against datetime() miscounts boundary-day
            # rows (finding 2.1, same fix as the 'since' filter in listings.py).
            "SELECT COUNT(*) FROM listings "
            "WHERE julianday(scraped_at) >= julianday('now','-1 day')"
        ).fetchone()[0]
        unreviewed = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE reviewed = 0"
        ).fetchone()[0]
        interested = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE interested = 1"
        ).fetchone()[0]
        # Matches _listings_to_score's selection (finding 5.9): downvoted
        # listings are never scored by normal runs, so counting them
        # overstated the pending work shown in the badge.
        unscored = conn.execute(
            "SELECT COUNT(*) FROM listings "
            "WHERE score IS NULL AND (downvoted IS NULL OR downvoted = 0)"
        ).fetchone()[0]
        last_run = conn.execute(
            "SELECT COALESCE(finished_at, started_at) AS finished_at, status FROM scrape_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()

    return jsonify({
        "total":         total,
        "new_today":     new_today,
        "unreviewed":    unreviewed,
        "interested":    interested,
        "unscored":      unscored,
        "last_run":      dict(last_run) if last_run else None,
    })


@analytics_bp.route("/api/analytics")
def api_analytics():
    with _connect() as conn:

        # ── Score histogram (buckets 0-10) ─────────────────────────────────
        score_rows = conn.execute("""
            SELECT CAST(ROUND(score) AS INTEGER) AS bucket, COUNT(*) AS cnt
              FROM listings
             WHERE score IS NOT NULL
             GROUP BY bucket
             ORDER BY bucket
        """).fetchall()
        score_hist = {str(r["bucket"]): r["cnt"] for r in score_rows}

        # ── Price histogram (variable-width buckets) ────────────────────────
        price_rows = conn.execute("""
            SELECT price FROM listings
             WHERE price IS NOT NULL AND price > 0
             ORDER BY price
        """).fetchall()
        prices = [r["price"] for r in price_rows]

        # Build $10-wide buckets up to $250, then one overflow bucket
        BUCKET_CEILING = 250
        price_buckets_by_key = {}
        overflow_count = 0
        for p in prices:
            if p >= BUCKET_CEILING:
                overflow_count += 1
            else:
                lo = int(p // 10) * 10
                key = f"${lo}–${lo+10}"
                mid = lo + 5
                if key not in price_buckets_by_key:
                    price_buckets_by_key[key] = {"mid": mid, "label": key, "count": 0}
                price_buckets_by_key[key]["count"] += 1
        price_buckets = sorted(price_buckets_by_key.values(), key=lambda x: x["mid"])

        # ── Bayesian Blocks adaptive bins (optional) ────────────────────────
        bayes_bins = None
        if request.args.get("bayes") == "1" and prices:
            edges = _get_cached_bayes_bins(prices)
            # Filter to [0, CEILING] range
            edges = [e for e in edges if 0 <= e <= BUCKET_CEILING]
            if len(edges) >= 2:
                # Count values per bin using bisect (O(n log m) vs O(n*m))
                from bisect import bisect_left, bisect_right
                bayes_bins = []
                num_edges = len(edges)
                for i in range(num_edges - 1):
                    lo, hi = edges[i], edges[i + 1]
                    is_last = (i == num_edges - 2)
                    if is_last:
                        # Last bin is inclusive on both ends: [lo, hi]
                        left = bisect_left(prices, lo)
                        right = bisect_right(prices, hi)
                    else:
                        # Middle bins: [lo, hi)
                        left = bisect_left(prices, lo)
                        right = bisect_left(prices, hi)
                    count = right - left
                    if count > 0:
                        bayes_bins.append({"lo": round(lo, 2), "hi": round(hi, 2), "count": count})

        # ── Cumulative listings over time (by day) ──────────────────────────
        daily_rows = conn.execute("""
            SELECT DATE(first_seen_at) AS day, COUNT(*) AS cnt
              FROM listings
             GROUP BY day
             ORDER BY day
        """).fetchall()
        cumulative = []
        running = 0
        for r in daily_rows:
            running += r["cnt"]
            cumulative.append({"day": r["day"], "total": running, "new": r["cnt"]})

        # ── Scrape run history (last 60 runs) ───────────────────────────────
        run_rows = conn.execute("""
            SELECT id, started_at, finished_at, new_listings,
                   total_scraped, status
              FROM scrape_runs
             WHERE status != 'running'
             ORDER BY id DESC
             LIMIT 60
        """).fetchall()
        runs = [dict(r) for r in reversed(run_rows)]  # chronological order

        # ── Summary breakdown ───────────────────────────────────────────────
        # The "recommended" count uses the configured threshold, not a
        # hardcoded 7 (finding 3.1 — the settings page lets users change it).
        threshold = get_settings()["RECOMMEND_THRESHOLD"]
        breakdown = conn.execute("""
            SELECT
                COUNT(*)                                    AS total,
                SUM(CASE WHEN is_nwt=1 THEN 1 ELSE 0 END) AS nwt,
                SUM(CASE WHEN interested=1 THEN 1 ELSE 0 END) AS saved,
                SUM(CASE WHEN reviewed=1 THEN 1 ELSE 0 END)   AS reviewed,
                SUM(CASE WHEN downvoted=1 THEN 1 ELSE 0 END)  AS downvoted,
                SUM(CASE WHEN score IS NOT NULL THEN 1 ELSE 0 END) AS scored,
                SUM(CASE WHEN score >= ? THEN 1 ELSE 0 END)   AS recommended,
                ROUND(AVG(price), 2)                        AS avg_price,
                MIN(price)                                  AS min_price,
                MAX(price)                                  AS max_price,
                ROUND(AVG(score), 2)                        AS avg_score
              FROM listings
        """, (threshold,)).fetchone()

    return jsonify({
        "score_hist":   score_hist,
        "price_buckets": price_buckets,
        "price_values":  prices,
        "overflow_count": overflow_count,
        "bayes_bins":    bayes_bins,
        "cumulative":   cumulative,
        "runs":         runs,
        "breakdown":    dict(breakdown),
    })
