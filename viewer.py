"""
viewer.py — Local Flask review interface for scraped Poshmark listings.

Usage:
    python viewer.py
    python viewer.py --port 5001
    python viewer.py --host 0.0.0.0   # expose on LAN

Then open http://localhost:5000 in your browser.
"""

import argparse
import asyncio
import json
import logging
import math
import random
import sqlite3
import sys
import threading
from pathlib import Path

from flask import Flask, jsonify, render_template_string, request, send_from_directory

from config import DB_PATH, IMAGE_DIR, DATA_DIR, RECOMMEND_THRESHOLD
from storage import init_db
from bayesian_blocks import bayesian_blocks_log_transform

SESSION_FILE = DATA_DIR / "posh_session.json"
KDE_JS_PATH = DATA_DIR.parent / "kde.js"

# ── Logging setup ──────────────────────────────────────────────────────────────
# Writes to both stdout and data/monitor_viewer.log so recommender logs are
# captured even when run from a Flask background thread.
_MONITOR_LOG = DATA_DIR / "monitor_viewer.log"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(_MONITOR_LOG, encoding="utf-8"),
    ],
)



app = Flask(__name__)

# ── DB helpers ─────────────────────────────────────────────────────────────────

def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_review_columns():
    """Add review columns to listings table if they don't already exist."""
    with _connect() as conn:
        existing = {
            row[1]
            for row in conn.execute("PRAGMA table_info(listings)").fetchall()
        }
        if "reviewed" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN reviewed INTEGER DEFAULT 0")
        if "interested" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN interested INTEGER DEFAULT 0")
        if "notes" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN notes TEXT DEFAULT ''")
        if "downvoted" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN downvoted INTEGER DEFAULT 0")
        if "description" not in existing:
            conn.execute("ALTER TABLE listings ADD COLUMN description TEXT DEFAULT NULL")


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE, recommend_threshold=RECOMMEND_THRESHOLD)


@app.route("/api/listings")
def api_listings():
    nwt        = request.args.get("nwt")           # "1" | "0" | ""
    reviewed   = request.args.get("reviewed")      # "1" | "0" | ""
    interested = request.args.get("interested")    # "1" | "0" | ""
    min_price  = request.args.get("min_price", type=float)
    max_price  = request.args.get("max_price", type=float)
    keyword    = request.args.get("keyword", "").strip()
    since      = request.args.get("since", "all")  # "1d" | "7d" | "all"
    sort       = request.args.get("sort", "newest")  # sort order

    conditions = []
    params     = []

    if nwt in ("0", "1"):
        conditions.append("is_nwt = ?")
        params.append(int(nwt))

    if reviewed in ("0", "1"):
        conditions.append("reviewed = ?")
        params.append(int(reviewed))

    if interested in ("0", "1"):
        conditions.append("interested = ?")
        params.append(int(interested))

    downvoted = request.args.get("downvoted")
    if downvoted in ("0", "1"):
        conditions.append("downvoted = ?")
        params.append(int(downvoted))

    if min_price is not None:
        conditions.append("price >= ?")
        params.append(min_price)

    if max_price is not None:
        conditions.append("price <= ?")
        params.append(max_price)

    if keyword:
        conditions.append("title LIKE ?")
        params.append(f"%{keyword}%")

    if since == "1d":
        conditions.append("scraped_at >= datetime('now', '-1 day')")
    elif since == "7d":
        conditions.append("scraped_at >= datetime('now', '-7 days')")

    # Sort order
    order_by = {
        "newest": "scraped_at DESC",
        "oldest": "scraped_at ASC",
        "price_desc": "price DESC",
        "price_asc": "price ASC",
        "score_desc": "score DESC NULLS LAST, scraped_at DESC",
        "score_asc": "score ASC NULLS FIRST, scraped_at DESC",
    }.get(sort, "scraped_at DESC")

    # Append ORDER BY clause (always include it)
    sql_order = f" ORDER BY {order_by}"

    score_filter = request.args.get("score", "")
    if score_filter == "scored":
        conditions.append("score IS NOT NULL")
    elif score_filter == "unscored":
        conditions.append("score IS NULL")

    score_min = request.args.get("score_min", type=float)
    score_max = request.args.get("score_max", type=float)
    if score_min is not None:
        conditions.append("(score IS NOT NULL AND score >= ?)")
        params.append(score_min)
    if score_max is not None:
        conditions.append("(score IS NOT NULL AND score <= ?)")
        params.append(score_max)

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    sql = f"""
        SELECT listing_id, lister_id, title, price, size,
               is_nwt, title_says_nwt, post_url, image_url,
               local_image, scraped_at, first_seen_at,
               reviewed, interested, notes, description,
               score, score_reason, downvoted
          FROM listings
         {where}
         {sql_order}
    """

    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    return jsonify([dict(r) for r in rows])


@app.route("/api/stats")
def api_stats():
    with _connect() as conn:
        total     = conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        new_today = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE scraped_at >= datetime('now','-1 day')"
        ).fetchone()[0]
        unreviewed = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE reviewed = 0"
        ).fetchone()[0]
        interested = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE interested = 1"
        ).fetchone()[0]
        unscored = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE score IS NULL"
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


@app.route("/api/analytics")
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
            edges = bayesian_blocks_log_transform(prices)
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
        breakdown = conn.execute("""
            SELECT
                COUNT(*)                                    AS total,
                SUM(CASE WHEN is_nwt=1 THEN 1 ELSE 0 END) AS nwt,
                SUM(CASE WHEN interested=1 THEN 1 ELSE 0 END) AS saved,
                SUM(CASE WHEN reviewed=1 THEN 1 ELSE 0 END)   AS reviewed,
                SUM(CASE WHEN downvoted=1 THEN 1 ELSE 0 END)  AS downvoted,
                SUM(CASE WHEN score IS NOT NULL THEN 1 ELSE 0 END) AS scored,
                SUM(CASE WHEN score >= 7 THEN 1 ELSE 0 END)   AS recommended,
                ROUND(AVG(price), 2)                        AS avg_price,
                MIN(price)                                  AS min_price,
                MAX(price)                                  AS max_price,
                ROUND(AVG(score), 2)                        AS avg_score
              FROM listings
        """).fetchone()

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



@app.route("/api/review/<listing_id>", methods=["POST"])
def api_review(listing_id):
    # Whitelist — only these column names are allowed
    ALLOWED_FIELDS = {"reviewed", "interested", "notes"}
    data = request.get_json() or {}
    fields = {}
    if "reviewed"   in data: fields["reviewed"]   = int(bool(data["reviewed"]))
    if "interested" in data: fields["interested"] = int(bool(data["interested"]))
    if "notes"      in data: fields["notes"]       = str(data["notes"])

    # Defensive: strip any keys not in the whitelist (shouldn't happen, but be safe)
    fields = {k: v for k, v in fields.items() if k in ALLOWED_FIELDS}

    if not fields:
        return jsonify({"error": "No valid fields"}), 400

    set_clause = ", ".join(f"{k} = ?" for k in fields)
    with _connect() as conn:
        conn.execute(
            f"UPDATE listings SET {set_clause} WHERE listing_id = ?",
            [*fields.values(), listing_id],
        )

    return jsonify({"ok": True})


@app.route("/api/mark-all-seen", methods=["POST"])
def api_mark_all_seen():
    with _connect() as conn:
        count = conn.execute(
            "UPDATE listings SET reviewed = 1 WHERE reviewed = 0"
        ).rowcount
    return jsonify({"ok": True, "marked": count})


@app.route("/api/downvote/<listing_id>", methods=["POST"])
def api_downvote(listing_id):
    """Toggle the downvoted flag for a listing."""
    data = request.get_json(silent=True) or {}

    with _connect() as conn:
        # Accept explicit value or toggle current state
        if "downvoted" in data:
            new_val = int(bool(data["downvoted"]))
        else:
            row = conn.execute(
                "SELECT downvoted FROM listings WHERE listing_id = ?", (listing_id,)
            ).fetchone()
            new_val = 0 if (row and row["downvoted"]) else 1

        conn.execute(
            "UPDATE listings SET downvoted = ? WHERE listing_id = ?",
            (new_val, listing_id),
        )
    return jsonify({"ok": True, "downvoted": bool(new_val)})


@app.route("/api/open/<listing_id>", methods=["POST"])
def api_open(listing_id):
    with _connect() as conn:
        row = conn.execute(
            "SELECT post_url FROM listings WHERE listing_id = ?", (listing_id,)
        ).fetchone()

    if row and row["post_url"]:
        # Auto-mark as reviewed when opened
        with _connect() as conn:
            conn.execute(
                "UPDATE listings SET reviewed = 1 WHERE listing_id = ?", (listing_id,)
            )
        # Return the URL to the frontend — JS will open it via window.open()
        # (server-side webbrowser.open is unreliable inside Flask threads)
        return jsonify({"ok": True, "url": row["post_url"]})

    return jsonify({"error": "Listing not found"}), 404


@app.route("/api/posh_save/<listing_id>", methods=["POST"])
def api_posh_save(listing_id):
    """
    Headlessly load the listing page using the saved Poshmark session
    and click the like/save button. Runs in a background thread so the
    HTTP response returns immediately while Playwright does its work.
    Returns {ok, status, message} where status is one of:
        saved        — like button clicked successfully
        already_saved — listing was already liked
        no_session   — posh_session.json does not exist
        login_required — session exists but user is not logged in
        error        — unexpected failure
    """
    if not SESSION_FILE.exists():
        return jsonify({
            "ok": False,
            "status": "no_session",
            "message": "No session file found. Run posh_login.py first.",
        })

    with _connect() as conn:
        row = conn.execute(
            "SELECT post_url FROM listings WHERE listing_id = ?", (listing_id,)
        ).fetchone()

    if not row or not row["post_url"]:
        return jsonify({"ok": False, "status": "error", "message": "No post_url for listing."})

    post_url = row["post_url"]

    # Run the Playwright save in a background thread so Flask responds immediately
    result = {}
    event  = threading.Event()

    def _run():
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            outcome = loop.run_until_complete(_playwright_save(post_url))
            result.update(outcome)
        except Exception as exc:
            result.update({"ok": False, "status": "error", "message": str(exc)})
        finally:
            event.set()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    event.wait(timeout=30)   # block up to 30 s then return whatever we have

    if not result:
        return jsonify({"ok": False, "status": "error", "message": "Timed out waiting for browser."})

    return jsonify(result)


async def _playwright_save(post_url: str) -> dict:
    """
    Open the listing page with the saved session and click the like button.
    Returns a result dict with ok / status / message keys.
    """
    from playwright.async_api import async_playwright, TimeoutError as PWTimeout

    session_state = json.loads(SESSION_FILE.read_text(encoding="utf-8"))

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            context = await browser.new_context(
                storage_state=session_state,
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                locale="en-US",
            )

            page = await context.new_page()

            try:
                await page.goto(post_url, wait_until="networkidle", timeout=20_000)
            except PWTimeout:
                return {"ok": False, "status": "error", "message": "Page load timed out."}

            # ── Check login state ──────────────────────────────────────────────
            # Poshmark shows a login modal or redirects if the session expired.
            # A reliable signal is the presence of the user avatar / account menu.
            is_logged_in = await page.locator("[data-et-name='profile_picture']").count() > 0
            if not is_logged_in:
                # Try a secondary signal — the nav bar account link
                is_logged_in = await page.locator("a[href*='/closet/']").count() > 0

            if not is_logged_in:
                return {
                    "ok": False,
                    "status": "login_required",
                    "message": "Session has expired. Run posh_login.py to re-authenticate.",
                }

            # ── Find the like/save button ──────────────────────────────────────
            # Poshmark uses a heart/like icon. Several selectors to try in priority order.
            like_selectors = [
                "[data-et-name='like']",
                ".like-v2",
                "[aria-label='Like']",
                ".social-action-bar__action--like",
            ]

            like_btn = None
            for sel in like_selectors:
                loc = page.locator(sel).first
                if await loc.count() > 0:
                    like_btn = loc
                    break

            if like_btn is None:
                return {"ok": False, "status": "error", "message": "Could not find like button on page."}

            # ── Check if already liked ─────────────────────────────────────────
            # When already liked, the button typically has an 'active' or 'liked' class
            classes = await like_btn.get_attribute("class") or ""
            if "active" in classes or "liked" in classes or "like-v2--liked" in classes:
                return {"ok": True, "status": "already_saved", "message": "Already saved on Poshmark."}

            # ── Click it ───────────────────────────────────────────────────────
            # Small random delay to appear more human
            await page.wait_for_timeout(random.randint(400, 900))
            await like_btn.click()
            # Brief wait to let the action register before closing
            await page.wait_for_timeout(random.randint(600, 1200))

        finally:
            await browser.close()

    return {"ok": True, "status": "saved", "message": "Saved to Poshmark account."}


@app.route("/api/session_status")
def api_session_status():
    """Return whether a saved session file exists."""
    return jsonify({"has_session": SESSION_FILE.exists()})


# ── Recommender state (shared across threads) ──────────────────────────────────
_recommender_state = {
    "running":  False,
    "progress": 0,
    "total":    0,
    "status":   "idle",   # idle | running | done | error
    "message":  "",
}


@app.route("/api/recommend", methods=["POST"])
def api_recommend():
    """
    Kick off the recommender in a background thread.
    Returns immediately — poll /api/recommend/status for progress.
    """
    if _recommender_state["running"]:
        return jsonify({"ok": False, "error": "Recommender is already running."}), 409

    force   = request.get_json(silent=True, force=True) or {}
    force_p = bool(force.get("force_profile", False))
    limit   = force.get("limit", None)

    def _run():
        from recommender import run_recommender
        _recommender_state.update({
            "running": True, "progress": 0, "total": 0,
            "status": "running", "message": "Building taste profile…",
        })
        try:
            def _progress(current, total):
                _recommender_state["progress"] = current
                _recommender_state["total"]    = total
                if current == 0:
                    _recommender_state["message"] = "Building taste profile…"
                elif current > _recommender_state.get("_last_total", 0):
                    _recommender_state["_phase"] = "scoring"
                    _recommender_state["message"] = f"Scoring listing {current} of {total}…"
                else:
                    _recommender_state["message"] = f"Building taste profile: {current}/{total} listings…"
                _recommender_state["_last_total"] = total

            result = run_recommender(
                force_profile=force_p,
                limit=limit,
                progress_cb=_progress,
                rescore_all=False,
            )
            if result["ok"]:
                _recommender_state["status"]  = "done"
                _recommender_state["message"] = (
                    f"Done — scored {result['scored']} listings, "
                    f"{result['skipped']} skipped."
                )
            else:
                _recommender_state["status"]  = "error"
                _recommender_state["message"] = result.get("error", "Unknown error")
        except Exception as exc:
            _recommender_state["status"]  = "error"
            _recommender_state["message"] = str(exc)
        finally:
            _recommender_state["running"] = False

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "message": "Recommender started."})


@app.route("/api/recommend/status")
def api_recommend_status():
    """Return current recommender progress."""
    return jsonify(dict(_recommender_state))


@app.route("/images/<path:filename>")
def serve_image(filename):
    return send_from_directory(IMAGE_DIR, filename)


@app.route("/viewer/kde.js")
def serve_kde_js():
    from pathlib import Path
    kde_path = Path(__file__).parent / "kde.js"
    return kde_path.read_text(encoding="utf-8"), 200, {"Content-Type": "application/javascript"}


# ── HTML Template ──────────────────────────────────────────────────────────────

HTML_TEMPLATE = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>POSH MONITOR</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Playfair+Display:ital,wght@0,400;0,700;0,900;1,400;1,700&family=DM+Mono:wght@300;400;500&family=DM+Sans:wght@300;400;500&display=swap" rel="stylesheet">
<style>
  /* ── Tokens ── */
  :root {
    --ink:       #1a1008;
    --paper:     #f5f0e8;
    --cream:     #ede7d8;
    --rule:      #c8b89a;
    --accent:    #b5341a;
    --gold:      #c9962a;
    --sage:      #4a6741;
    --ghost:     #8a7a68;
    --teal:      #1a8a8a;
    --purple:    #7b4ab5;
    --card-bg:   #faf7f2;
    --shadow:    0 2px 12px rgba(26,16,8,0.10);
    --shadow-lg: 0 8px 32px rgba(26,16,8,0.16);
  }

  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

  body {
    background: var(--paper);
    color: var(--ink);
    font-family: 'DM Sans', sans-serif;
    font-weight: 300;
    min-height: 100vh;
  }

  /* ── Masthead ── */
  .masthead {
    border-bottom: 3px double var(--ink);
    padding: 0 2.5rem;
    background: var(--paper);
    position: sticky;
    top: 0;
    z-index: 100;
  }
  .masthead__top {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    padding: 1.2rem 0 0.4rem;
    border-bottom: 1px solid var(--rule);
  }
  .masthead__logo {
    font-family: 'Playfair Display', serif;
    font-size: 2.2rem;
    font-weight: 900;
    letter-spacing: -0.02em;
    line-height: 1;
    color: var(--ink);
    text-decoration: none;
    transition: color 0.15s;
  }
  .masthead__logo:hover { color: var(--accent); }
  .masthead__logo span { color: var(--accent); font-style: italic; }
  .masthead__logo:hover span { color: var(--accent); }
  /* Underline animation on hover */
  .masthead__logo {
    position: relative;
    margin-bottom: 0.5rem;
  }
  .masthead__logo::after {
    content: '';
    position: absolute;
    bottom: 0.25rem;
    left: 0;
    width: 0;
    height: 2px;
    background: var(--accent);
    transition: width 0.3s ease;
  }
  .masthead__logo:hover::after {
    width: 100%;
  }
  .masthead__tagline {
    font-family: 'DM Mono', monospace;
    font-size: 0.68rem;
    letter-spacing: 0.18em;
    text-transform: uppercase;
    color: var(--ghost);
  }
  .masthead__right {
    display: flex;
    align-items: center;
    gap: 1.5rem;
  }
  .masthead__stats {
    display: flex;
    gap: 2rem;
    padding: 0.55rem 0;
  }
  .stat {
    display: flex;
    flex-direction: column;
    align-items: center;
  }
  .stat__num {
    font-family: 'Playfair Display', serif;
    font-size: 1.4rem;
    font-weight: 700;
    line-height: 1;
  }
  .stat__label {
    font-family: 'DM Mono', monospace;
    font-size: 0.58rem;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: var(--ghost);
    margin-top: 2px;
  }
 .stat--accent .stat__num { color: var(--accent); }
  .stat--gold   .stat__num { color: var(--gold); }
  .stat--sage   .stat__num { color: var(--sage); }
  .stat__num--beige { color: var(--cream); }

  .stat--unseen-active {
    animation: unseen-pulse 2.4s ease-in-out infinite;
    cursor: pointer;
  }
  .stat--unseen-active:hover { opacity: 0.85; }
  .stat--unseen-active:active { opacity: 0.7; }

  @keyframes unseen-pulse {
    0%   { box-shadow: 0 0 0 0 rgba(181,52,26,0.35); }
    60%  { box-shadow: 0 0 0 7px rgba(181,52,26,0.00); }
    100% { box-shadow: 0 0 0 0 rgba(181,52,26,0.00); }
  }

  /* ── Mode toggle button ── */
  .btn-mode {
    background: var(--ink);
    color: var(--paper);
    border: none;
    border-radius: 2px;
    padding: 0.4rem 1rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.68rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    cursor: pointer;
    white-space: nowrap;
    transition: background 0.15s;
    align-self: center;
  }
  .btn-mode:hover { background: var(--accent); }

  /* ── Filter bar ── */
  .filter-bar {
    background: var(--cream);
    border-bottom: 1px solid var(--rule);
    padding: 0.75rem 2.5rem;
    display: flex;
    flex-wrap: wrap;
    gap: 0.75rem;
    align-items: center;
  }
  .filter-group {
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }
  .filter-label {
    font-family: 'DM Mono', monospace;
    font-size: 0.62rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: var(--ghost);
  }
  .filter-bar input[type="text"],
  .filter-bar input[type="number"],
  .filter-bar select {
    background: var(--card-bg);
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.3rem 0.6rem;
    font-family: 'DM Sans', sans-serif;
    font-size: 0.82rem;
    color: var(--ink);
    outline: none;
    transition: border-color 0.15s;
  }
  .filter-bar input:focus,
  .filter-bar select:focus { border-color: var(--accent); }
  .filter-bar input[type="number"] { width: 5rem; }
  .filter-bar input[type="text"]   { width: 12rem; }
  .btn-filter {
    background: var(--ink);
    color: var(--paper);
    border: none;
    border-radius: 2px;
    padding: 0.35rem 1rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.68rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    cursor: pointer;
    transition: background 0.15s;
  }
  .btn-filter:hover { background: var(--accent); }
  .btn-reset {
    background: transparent;
    color: var(--ghost);
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.3rem 0.8rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.65rem;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    cursor: pointer;
    transition: all 0.15s;
  }
  .btn-reset:hover { border-color: var(--ink); color: var(--ink); }

  /* ── Results bar ── */
  .results-bar {
    padding: 0.6rem 2.5rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    border-bottom: 1px solid var(--rule);
    position: sticky;
    top: var(--header-h);
    z-index: 50;
    background: var(--card-bg);
  }
  .results-count {
    font-family: 'DM Mono', monospace;
    font-size: 0.68rem;
    letter-spacing: 0.1em;
    color: var(--ghost);
    text-transform: uppercase;
  }
  .results-count strong { color: var(--ink); }
  .last-run {
    font-family: 'DM Mono', monospace;
    font-size: 0.62rem;
    color: var(--ghost);
  }
  .run-ok   { color: var(--sage); }
  .run-err  { color: var(--accent); }

  /* ── Grid mode ── */
  #grid-view {
    position: relative;
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
    gap: 1.5rem;
    padding: 1.8rem 2.5rem 3rem;
  }

  /* ── Card ── */
  .card {
    background: var(--card-bg);
    border: 1px solid var(--rule);
    border-radius: 3px;
    overflow: hidden;
    box-shadow: var(--shadow);
    display: flex;
    flex-direction: column;
    transition: box-shadow 0.2s, transform 0.2s;
    animation: fadeUp 0.35s ease both;
  }
  .card:hover {
    box-shadow: var(--shadow-lg);
    transform: translateY(-3px);
  }
  .card.is-reviewed   { opacity: 0.72; }
  .card.is-interested { border-color: var(--gold); }

  @keyframes fadeUp {
    from { opacity: 0; transform: translateY(12px); }
    to   { opacity: 1; transform: translateY(0); }
  }

  .card__image-wrap {
    display: block;
    position: relative;
    aspect-ratio: 3 / 4;
    overflow: hidden;
    background: var(--cream);
    cursor: pointer;
    text-decoration: none;
  }
  .card__image-wrap img {
    width: 100%;
    height: 100%;
    object-fit: cover;
    transition: transform 0.4s ease;
    display: block;
  }
  .card__image-wrap:hover img { transform: scale(1.04); }
  .card__image-placeholder {
    width: 100%;
    height: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--rule);
    font-family: 'DM Mono', monospace;
    font-size: 0.7rem;
    letter-spacing: 0.1em;
  }

  .card__badges {
    position: absolute;
    top: 0.6rem;
    left: 0.6rem;
    display: flex;
    gap: 0.3rem;
    flex-wrap: wrap;
  }
  .badge {
    font-family: 'DM Mono', monospace;
    font-size: 0.58rem;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    padding: 0.2rem 0.45rem;
    border-radius: 1px;
    font-weight: 500;
  }
  .badge--nwt      { background: var(--accent); color: #fff; }
  .badge--reviewed { background: var(--ink);    color: var(--paper); }
  .badge--interest { background: var(--gold);   color: var(--ink); }

  .card__body {
    padding: 0.85rem 1rem 0.6rem;
    flex: 1;
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
  }
  .card__title {
    font-family: 'Playfair Display', serif;
    font-size: 0.92rem;
    font-weight: 400;
    line-height: 1.35;
    color: var(--ink);
  }
  .card__meta {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    margin-top: auto;
    padding-top: 0.4rem;
  }
  .card__price {
    font-family: 'Playfair Display', serif;
    font-size: 1.25rem;
    font-weight: 700;
    color: var(--accent);
  }
  .card__size {
    font-family: 'DM Mono', monospace;
    font-size: 0.65rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: var(--ghost);
    background: var(--cream);
    padding: 0.18rem 0.45rem;
    border-radius: 2px;
  }
  .card__date {
    font-family: 'DM Mono', monospace;
    font-size: 0.6rem;
    color: var(--rule);
    letter-spacing: 0.06em;
  }
  .card__actions {
    display: flex;
    border-top: 1px solid var(--rule);
  }
  .card__actions button {
    flex: 1;
    background: transparent;
    border: none;
    border-right: 1px solid var(--rule);
    padding: 0.55rem 0.25rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.6rem;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    color: var(--ghost);
    cursor: pointer;
    transition: background 0.15s, color 0.15s;
  }
  .card__actions button:last-child { border-right: none; }
  .card__actions button:hover { background: var(--cream); color: var(--ink); }
  .card__actions button.active-interest  { color: var(--gold); }
  .card__actions button.active-reviewed  { color: var(--sage); }
  .card__actions button.active-downvote  { color: var(--accent); }
  .focus-btn.is-active-accent { background: var(--accent); color: #fff; border-color: var(--accent); }
  .card.is-downvoted { opacity: 0.45; border-color: var(--accent); }
  .badge--downvote { background: var(--accent); color: #fff; }

  .card__notes { padding: 0 1rem 0.7rem; }
  .card__notes textarea {
    width: 100%;
    background: var(--cream);
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.4rem 0.5rem;
    font-family: 'DM Sans', sans-serif;
    font-size: 0.78rem;
    color: var(--ink);
    resize: vertical;
    min-height: 52px;
    outline: none;
    transition: border-color 0.15s;
  }
  .card__notes textarea:focus { border-color: var(--accent); }

  /* ── Empty state ── */
  .empty {
    grid-column: 1 / -1;
    text-align: center;
    padding: 5rem 2rem;
  }
  .empty__headline {
    font-family: 'Playfair Display', serif;
    font-size: 2rem;
    font-style: italic;
    color: var(--rule);
    margin-bottom: 0.5rem;
  }
  .empty__sub {
    font-family: 'DM Mono', monospace;
    font-size: 0.7rem;
    color: var(--rule);
    letter-spacing: 0.1em;
  }

  /* ════════════════════════════════════════════
     FOCUS MODE
  ════════════════════════════════════════════ */
  #focus-view {
    display: none;
    height: calc(100vh - var(--header-h, 160px));
    overflow: hidden;
  }
  body.focus-mode #focus-view  { display: flex; flex-direction: column; }
  body.focus-mode #grid-view   { display: none; }
  body.focus-mode .results-bar { display: none; }

  /* ── Focus layout: image left, details right ── */
  .focus-stage {
    flex: 1;
    display: grid;
    grid-template-columns: 1fr 1fr;
    overflow: hidden;
  }

  /* Image panel */
  .focus-image {
    background: var(--cream);
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;
    border-right: 1px solid var(--rule);
    position: relative;
  }
  .focus-image img {
    max-width: 100%;
    max-height: 100%;
    object-fit: contain;
    display: block;
    transition: opacity 0.2s;
  }
  .focus-image__placeholder {
    font-family: 'DM Mono', monospace;
    font-size: 0.8rem;
    color: var(--rule);
    letter-spacing: 0.12em;
  }
  .focus-image__badges {
    position: absolute;
    top: 1rem;
    left: 1rem;
    display: flex;
    gap: 0.4rem;
    flex-wrap: wrap;
  }

  /* Details panel */
  .focus-details {
    display: flex;
    flex-direction: column;
    padding: 2.5rem 2.8rem;
    overflow-y: auto;
    gap: 1.2rem;
  }
  .focus-counter {
    font-family: 'DM Mono', monospace;
    font-size: 0.65rem;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: var(--ghost);
  }
  .focus-title {
    font-family: 'Playfair Display', serif;
    font-size: 1.55rem;
    font-weight: 700;
    line-height: 1.3;
    color: var(--ink);
  }
  .focus-price-row {
    display: flex;
    align-items: center;
    gap: 1rem;
  }
  .focus-price {
    font-family: 'Playfair Display', serif;
    font-size: 2.4rem;
    font-weight: 900;
    color: var(--accent);
    line-height: 1;
  }
  .focus-size {
    font-family: 'DM Mono', monospace;
    font-size: 0.75rem;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    background: var(--cream);
    border: 1px solid var(--rule);
    padding: 0.3rem 0.7rem;
    border-radius: 2px;
    color: var(--ghost);
  }
  .focus-date {
    font-family: 'DM Mono', monospace;
    font-size: 0.65rem;
    color: var(--rule);
    letter-spacing: 0.08em;
  }
  .focus-rule {
    height: 1px;
    background: var(--rule);
    margin: 0.2rem 0;
  }

  /* Focus action buttons */
  .focus-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 0.6rem;
  }
  .focus-btn {
    font-family: 'DM Mono', monospace;
    font-size: 0.68rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    padding: 0.5rem 1.1rem;
    border-radius: 2px;
    border: 1px solid var(--rule);
    background: transparent;
    color: var(--ghost);
    cursor: pointer;
    transition: all 0.15s;
  }
  .focus-btn:hover        { border-color: var(--ink); color: var(--ink); }
  .focus-btn.btn-open     { background: var(--ink); color: var(--paper); border-color: var(--ink); }
  .focus-btn.btn-open:hover { background: var(--accent); border-color: var(--accent); }
  .focus-btn.is-active-gold  { background: var(--gold);  color: var(--ink); border-color: var(--gold); }
  .focus-btn.is-active-sage  { background: var(--sage);  color: #fff;       border-color: var(--sage); }

  /* Focus notes */
  .focus-notes textarea {
    width: 100%;
    background: var(--cream);
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.6rem 0.75rem;
    font-family: 'DM Sans', sans-serif;
    font-size: 0.85rem;
    color: var(--ink);
    resize: vertical;
    min-height: 72px;
    outline: none;
    transition: border-color 0.15s;
  }
  .focus-notes textarea:focus { border-color: var(--accent); }

  /* ── Keyboard shortcut bar ── */
  .shortcut-bar {
    border-top: 1px solid var(--rule);
    background: var(--cream);
    padding: 0.5rem 2rem;
    display: flex;
    gap: 1.8rem;
    align-items: center;
    flex-wrap: wrap;
  }
  .shortcut-bar__label {
    font-family: 'DM Mono', monospace;
    font-size: 0.58rem;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    color: var(--ghost);
    margin-right: -0.8rem;
  }
  .sc {
    display: flex;
    align-items: center;
    gap: 0.35rem;
  }
  .sc kbd {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    background: var(--card-bg);
    border: 1px solid var(--rule);
    border-bottom-width: 2px;
    border-radius: 3px;
    padding: 0.12rem 0.4rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.68rem;
    color: var(--ink);
    line-height: 1.4;
    min-width: 1.4rem;
    text-align: center;
  }
  .sc span {
    font-family: 'DM Mono', monospace;
    font-size: 0.6rem;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--ghost);
  }

  /* ── Focus nav arrows (prev/next) ── */
  .focus-nav {
    position: absolute;
    top: 50%;
    transform: translateY(-50%);
    background: rgba(250,247,242,0.85);
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.6rem 0.5rem;
    cursor: pointer;
    font-size: 1.1rem;
    line-height: 1;
    color: var(--ink);
    backdrop-filter: blur(4px);
    transition: background 0.15s;
    z-index: 10;
  }
  .focus-nav:hover { background: var(--paper); }
  .focus-nav--prev { left: 0.6rem; }
  .focus-nav--next { right: 0.6rem; }
  .focus-nav:disabled { opacity: 0.25; cursor: default; }

  /* ── Score dual-handle slider ── */
  .score-slider-wrap {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    min-width: 160px;
  }
  .score-slider-label {
    font-family: 'DM Mono', monospace;
    font-size: 0.62rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: var(--ghost);
    white-space: nowrap;
  }
  .score-slider-vals {
    font-family: 'DM Mono', monospace;
    font-size: 0.65rem;
    color: var(--ink);
    white-space: nowrap;
    min-width: 2.8rem;
    text-align: right;
  }
  /* The dual-range track container */
  .dual-range {
    position: relative;
    width: 110px;
    height: 20px;
    flex-shrink: 0;
  }
  /* Filled track segment drawn by JS */
  .dual-range__fill {
    position: absolute;
    top: 50%;
    transform: translateY(-50%);
    height: 3px;
    background: var(--gold);
    border-radius: 2px;
    pointer-events: none;
    z-index: 1;
  }
  /* Base track (unfilled) */
  .dual-range::before {
    content: '';
    position: absolute;
    top: 50%;
    left: 0;
    right: 0;
    height: 3px;
    transform: translateY(-50%);
    background: var(--rule);
    border-radius: 2px;
  }
  /* Both range inputs sit on top of each other */
  .dual-range input[type="range"] {
    position: absolute;
    top: 0;
    left: 0;
    width: 100%;
    height: 100%;
    margin: 0;
    padding: 0;
    background: transparent;
    -webkit-appearance: none;
    appearance: none;
    pointer-events: none;
  }
  /* Only the thumb is interactive */
  .dual-range input[type="range"]::-webkit-slider-thumb {
    -webkit-appearance: none;
    appearance: none;
    width: 14px;
    height: 14px;
    border-radius: 50%;
    background: var(--gold);
    border: 2px solid var(--paper);
    box-shadow: 0 1px 4px rgba(26,16,8,0.25);
    cursor: pointer;
    pointer-events: all;
    position: relative;
    z-index: 2;
  }
  .dual-range input[type="range"]::-moz-range-thumb {
    width: 14px;
    height: 14px;
    border-radius: 50%;
    background: var(--gold);
    border: 2px solid var(--paper);
    box-shadow: 0 1px 4px rgba(26,16,8,0.25);
    cursor: pointer;
    pointer-events: all;
  }
  /* Hide the webkit track — we draw our own */
  .dual-range input[type="range"]::-webkit-slider-runnable-track {
    background: transparent;
    height: 3px;
  }
  .dual-range input[type="range"]::-moz-range-track {
    background: transparent;
    height: 3px;
  }

  /* ── Score badges ── */
  .score-badge {
    position: absolute;
    top: 0.6rem;
    right: 0.6rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.62rem;
    font-weight: 500;
    letter-spacing: 0.08em;
    padding: 0.18rem 0.45rem;
    border-radius: 2px;
    line-height: 1.4;
  }
  .score-badge--high   { background: var(--gold);   color: var(--ink); }
  .score-badge--mid    { background: var(--cream);  color: var(--ghost); border: 1px solid var(--rule); }
  .focus-score {
    font-family: 'DM Mono', monospace;
    font-size: 0.72rem;
    color: var(--ghost);
    font-style: italic;
    line-height: 1.5;
  }
  .focus-score strong { color: var(--gold); }

  /* Focus description */
  .focus-description {
    font-family: 'DM Sans', sans-serif;
    font-size: 0.85rem;
    line-height: 1.55;
    color: var(--ink);
  }
  .focus-description__label {
    font-family: 'DM Mono', monospace;
    font-size: 0.6rem;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: var(--ghost);
    display: block;
    margin-bottom: 0.35rem;
  }
  .focus-description__text {
    white-space: pre-wrap;
    word-break: break-word;
  }

  /* ── Analytics button ── */
  .btn-analytics {
    background: transparent;
    color: var(--ghost);
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.35rem 0.9rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.65rem;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    cursor: pointer;
    white-space: nowrap;
    transition: all 0.15s;
    align-self: center;
  }
  .btn-analytics:hover      { border-color: var(--ink); color: var(--ink); }
  .btn-analytics.is-active  { background: var(--ink); color: var(--paper); border-color: var(--ink); }

  /* ── Analytics panel ── */
  #analytics-view {
    display: none;
    overflow-y: auto;
    height: calc(100vh - var(--header-h, 160px));
    padding: 1.8rem 2.5rem 3rem;
    background: var(--paper);
  }
  body.analytics-mode #analytics-view { display: block; }
  body.analytics-mode #grid-view      { display: none; }
  body.analytics-mode #focus-view     { display: none; }

  .analytics-header {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    border-bottom: 3px double var(--ink);
    padding-bottom: 0.75rem;
    margin-bottom: 1.5rem;
  }
  .analytics-title {
    font-family: 'Playfair Display', serif;
    font-size: 1.6rem;
    font-weight: 900;
    font-style: italic;
    letter-spacing: -0.02em;
  }
  .analytics-close {
    font-family: 'DM Mono', monospace;
    font-size: 0.65rem;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    background: transparent;
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.3rem 0.8rem;
    cursor: pointer;
    color: var(--ghost);
    transition: all 0.15s;
  }
  .analytics-close:hover { border-color: var(--accent); color: var(--accent); }

  /* Summary stat cards */
  .an-summary {
    display: flex;
    flex-wrap: wrap;
    gap: 0.75rem;
    margin-bottom: 1.5rem;
  }
  .an-stat {
    background: var(--card-bg);
    border: 1px solid var(--rule);
    border-radius: 3px;
    padding: 0.8rem 1.2rem;
    min-width: 110px;
    box-shadow: var(--shadow);
  }
  .an-stat__num {
    font-family: 'Playfair Display', serif;
    font-size: 1.6rem;
    font-weight: 700;
    line-height: 1;
  }
  .an-stat__label {
    font-family: 'DM Mono', monospace;
    font-size: 0.58rem;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: var(--ghost);
    margin-top: 3px;
  }
  .an-stat--accent .an-stat__num { color: var(--accent); }
  .an-stat--gold   .an-stat__num { color: var(--gold); }
  .an-stat--sage   .an-stat__num { color: var(--sage); }

  /* Chart layout */
  .an-row {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 1.2rem;
    margin-bottom: 1.2rem;
  }
  .an-card {
    background: var(--card-bg);
    border: 1px solid var(--rule);
    border-radius: 3px;
    padding: 1.1rem 1.3rem 1rem;
    box-shadow: var(--shadow);
  }
  .an-card__label {
    font-family: 'Playfair Display', serif;
    font-size: 1rem;
    font-weight: 700;
    color: var(--ink);
    margin-bottom: 0.15rem;
  }
  .an-card__sub {
    font-family: 'DM Mono', monospace;
    font-size: 0.6rem;
    letter-spacing: 0.08em;
    color: var(--ghost);
    margin-bottom: 0.8rem;
  }
  .an-chart-wrap {
    position: relative;
    height: 220px;
  }
  .an-chart-wrap canvas {
    width: 100% !important;
    height: 100% !important;
  }
  .btn-recommend {
    background: transparent;
    color: var(--ghost);
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.35rem 0.9rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.65rem;
    letter-spacing: 0.1em;
    text-transform: uppercase;
    cursor: pointer;
    white-space: nowrap;
    transition: all 0.2s;
    align-self: center;
    position: relative;
  }
  .btn-recommend:hover:not(:disabled)  { border-color: var(--gold); color: var(--gold); }
  .btn-recommend:disabled { opacity: 0.5; cursor: wait; }
  .btn-recommend.is-running { border-color: var(--gold); color: var(--gold); }

  /* Accent state when there are unscored listings */
  .btn-recommend.has-unscored {
    background: var(--accent);
    color: #fff;
    border-color: var(--accent);
    box-shadow: 0 0 0 0 rgba(181,52,26,0.4);
    animation: rec-pulse 2.4s ease-in-out infinite;
  }
  .btn-recommend.has-unscored:hover:not(:disabled) {
    background: #9b2a13;
    border-color: #9b2a13;
    color: #fff;
    animation: none;
    box-shadow: 0 2px 10px rgba(181,52,26,0.45);
  }
  @keyframes rec-pulse {
    0%   { box-shadow: 0 0 0 0   rgba(181,52,26,0.40); }
    60%  { box-shadow: 0 0 0 7px rgba(181,52,26,0.00); }
    100% { box-shadow: 0 0 0 0   rgba(181,52,26,0.00); }
  }

  /* Badge pill inside the button for the count */
  .btn-recommend .rec-count {
    display: inline-block;
    background: rgba(255,255,255,0.95);
    color: var(--accent);
    border-radius: 20px;
    padding: 0.05rem 0.45rem;
    font-size: 0.72rem;
    font-weight: 700;
    letter-spacing: 0.04em;
    margin-right: 0.35rem;
    vertical-align: middle;
    line-height: 1.5;
  }

  /* ── Price chart method toggles ── */
  .an-price-toggle {
    display: flex; gap: 0.3rem; align-items: center;
    margin-bottom: 0.6rem;
  }
  .an-price-toggle .an-btn {
    background: transparent;
    border: 1px solid var(--rule);
    border-radius: 2px;
    padding: 0.2rem 0.6rem;
    font-family: 'DM Mono', monospace;
    font-size: 0.58rem;
    letter-spacing: 0.08em;
    text-transform: none;
    color: var(--ghost);
    cursor: pointer;
    transition: all 0.15s;
    white-space: nowrap;
  }
  .an-price-toggle .an-btn:hover { border-color: var(--ink); color: var(--ink); }
  .an-price-toggle .an-btn.active-gaussian { background: var(--gold); color: #fff; border-color: var(--gold); }
  .an-price-toggle .an-btn.active-logkde   { background: var(--teal); color: #fff; border-color: var(--teal); }
  .an-price-toggle .an-btn.active-lognormal { background: var(--purple); color: #fff; border-color: var(--purple); }

  /* ── Adaptive bins pill toggle ── */
  .an-bin-toggle-wrap {
    display: flex; align-items: center; gap: 0.5rem;
    margin-left: auto;
    font-family: 'DM Mono', monospace;
    font-size: 0.58rem;
    letter-spacing: 0.06em;
    text-transform: none;
    color: var(--ghost);
    white-space: nowrap;
    user-select: none;
  }
  .an-bin-toggle-wrap > span {
    color: var(--ghost);
  }
  .an-bin-toggle {
    position: relative;
    height: 22px;
    display: flex;
    align-items: center;
  }
  .an-bin-toggle input[type="checkbox"] {
    position: absolute;
    left: 0; top: 0;
    z-index: 10;
    width: 100%; height: 100%;
    cursor: pointer;
    opacity: 0;
    margin: 0;
  }
  .an-bin-toggle label {
    position: relative;
    display: flex;
    height: 100%;
    align-items: center;
    pointer-events: none;
  }
  /* The pill track */
  .an-bin-toggle label:before {
    content: '';
    background: var(--rule);
    height: 22px;
    width: 116px;
    display: inline-block;
    border-radius: 3px;
    box-sizing: border-box;
    transition: background 0.18s ease-in;
  }
  /* The sliding thumb with text */
  .an-bin-toggle label:after {
    content: 'Fixed';
    position: absolute;
    top: 3px;
    left: 3px;
    width: 54px;
    height: 16px;
    z-index: 2;
    display: grid;
    place-content: center;
    font-family: 'DM Mono', monospace;
    font-size: 0.56rem;
    font-weight: 700;
    letter-spacing: 0.07em;
    text-transform: none;
    color: #fff;
    background: var(--ghost);
    border-radius: 2px;
    box-sizing: border-box;
    transition: transform 0.22s ease-in-out, background 0.18s ease-in-out;
  }
  .an-bin-toggle input[type="checkbox"]:checked + label:before {
    background: color-mix(in srgb, var(--purple) 18%, var(--cream));
  }
  .an-bin-toggle input[type="checkbox"]:checked + label:after {
    content: 'Adaptive';
    background: var(--purple);
    transform: translateX(59px);
  }

  /* ── Toast notifications ── */
  #toast-container {
    position: fixed;
    bottom: 1.5rem;
    right: 1.5rem;
    z-index: 9999;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    align-items: flex-end;
  }
  .toast {
    font-family: 'DM Mono', monospace;
    font-size: 0.72rem;
    letter-spacing: 0.08em;
    padding: 0.65rem 1rem;
    border-radius: 3px;
    border: 1px solid transparent;
    max-width: 320px;
    line-height: 1.4;
    box-shadow: var(--shadow-lg);
    animation: toastIn 0.2s ease both;
    cursor: pointer;
  }
  .toast--ok      { background: var(--sage);   color: #fff; border-color: var(--sage); }
  .toast--info    { background: var(--ink);    color: var(--paper); border-color: var(--ink); }
  .toast--warn    { background: var(--gold);   color: var(--ink); border-color: var(--gold); }
  .toast--error   { background: var(--accent); color: #fff; border-color: var(--accent); }
  .toast--spinner { background: var(--cream);  color: var(--ghost); border-color: var(--rule); }
  @keyframes toastIn {
    from { opacity: 0; transform: translateX(12px); }
    to   { opacity: 1; transform: translateX(0); }
  }

  /* Session status dot in masthead */
  .session-dot {
    display: inline-block;
    width: 8px;
    height: 8px;
    border-radius: 50%;
    margin-left: 0.4rem;
    vertical-align: middle;
    background: var(--rule);
    transition: background 0.3s;
    cursor: help;
  }
  .session-dot--ok  { background: var(--sage); }
  .session-dot--bad { background: var(--accent); }
</style>
</head>
<body>

<!-- ═══════════════════════════════════════════
     MASTHEAD (shared by both modes)
═══════════════════════════════════════════ -->
<header class="masthead" id="masthead">
  <div class="masthead__top">
    <div>
      <a href="/" class="masthead__logo" title="Home">POSH <span>Monitor</span></a>
      <div class="masthead__tagline">Men &mdash; Shirts &mdash; XXS &mdash; New York City
        <span class="session-dot" id="session-dot" title="Poshmark session status"></span>
      </div>
    </div>
    <div class="masthead__right">
      <div class="masthead__stats" id="stats">
        <div class="stat">
          <div class="stat__num" id="s-total">—</div>
          <div class="stat__label">Total</div>
        </div>
        <div class="stat stat--gold">
          <div class="stat__num" id="s-interest">—</div>
          <div class="stat__label">Saved</div>
        </div>
        <div class="stat stat--sage">
          <div class="stat__num" id="s-today">—</div>
          <div class="stat__label">Today</div>
        </div>
     <div class="stat stat--accent stat--unseen-active" id="s-unrev-wrap" onclick="markAllSeen()" style="cursor:pointer" title="Click to mark all as seen">
        <div class="stat__num" id="s-unrev"><span id="s-unrev-num">—</span></div>
        <div class="stat__label">Unseen</div>
      </div>
      </div>
      <button class="btn-recommend" id="btn-recommend" onclick="startRecommender()">✦ Recommend</button>
      <button class="btn-analytics" id="btn-analytics" onclick="toggleAnalytics()">↗ Analytics</button>
      <button class="btn-mode" id="btn-mode" onclick="toggleMode()">⊞ Focus Mode</button>
    </div>
  </div>

  <!-- Filters (shared) -->
  <div class="filter-bar">
    <div class="filter-group">
      <span class="filter-label">Keyword</span>
      <input type="text" id="f-keyword" placeholder="brand, style…">
    </div>
    <div class="filter-group">
      <span class="filter-label">Price $</span>
      <input type="number" id="f-min" placeholder="min" min="0">
      <span class="filter-label">–</span>
      <input type="number" id="f-max" placeholder="max" min="0">
    </div>
    <div class="filter-group">
      <span class="filter-label">NWT</span>
      <select id="f-nwt">
        <option value="" selected>All</option>
        <option value="1">Yes</option>
        <option value="0">No</option>
      </select>
    </div>
    <div class="filter-group">
      <span class="filter-label">Reviewed</span>
      <select id="f-reviewed">
        <option value="" selected>All</option>
        <option value="0">Unseen</option>
        <option value="1">Seen</option>
      </select>
    </div>
    <div class="filter-group">
      <span class="filter-label">Saved</span>
      <select id="f-interested">
        <option value="" selected>All</option>
        <option value="1">Yes</option>
        <option value="0">No</option>
      </select>
    </div>
    <div class="filter-group">
      <span class="filter-label">Downvoted</span>
      <select id="f-downvoted">
        <option value="" selected>All</option>
        <option value="1">Yes</option>
        <option value="0">No</option>
      </select>
    </div>
    <div class="filter-group">
      <span class="filter-label">Since</span>
      <select id="f-since">
        <option value="all" selected>All time</option>
        <option value="1d">24 hours</option>
        <option value="7d">7 days</option>
      </select>
    </div>
    <div class="filter-group">
      <span class="filter-label">Sort</span>
      <select id="f-sort">
        <option value="newest" selected>Newest</option>
        <option value="oldest">Oldest</option>
        <option value="price_desc">Price: High → Low</option>
        <option value="price_asc">Price: Low → High</option>
        <option value="score_desc">Score: High → Low</option>
        <option value="score_asc">Score: Low → High</option>
      </select>
    </div>
    <div class="filter-group">
      <span class="filter-label">Score</span>
      <select id="f-score">
        <option value="" selected>All</option>
        <option value="scored">Scored</option>
        <option value="unscored">Unscored</option>
      </select>
    </div>
    <div class="filter-group">
      <div class="score-slider-wrap">
        <span class="score-slider-label">Score</span>
        <div class="dual-range" id="dual-range">
          <div class="dual-range__fill" id="score-range-fill"></div>
          <input type="range" id="f-score-min" min="0" max="10" step="1" value="0"
                 oninput="onScoreSlider()">
          <input type="range" id="f-score-max" min="0" max="10" step="1" value="10"
                 oninput="onScoreSlider()">
        </div>
        <span class="score-slider-vals" id="score-slider-vals">0 – 10</span>
      </div>
    </div>
    <button class="btn-filter" onclick="loadListings()">Apply</button>
    <button class="btn-reset"  onclick="resetFilters()">Reset</button>
  </div>
</header>

<!-- ═══════════════════════════════════════════
     GRID MODE
═══════════════════════════════════════════ -->
<div id="grid-view">
  <div class="results-bar">
    <div class="results-count" id="results-label">Loading…</div>
    <div class="last-run" id="last-run"></div>
  </div>
  <main class="grid" id="grid"></main>
</div>

<!-- ═══════════════════════════════════════════
     FOCUS MODE
═══════════════════════════════════════════ -->
<div id="focus-view">

  <!-- Image + details split -->
  <div class="focus-stage">

    <!-- Left: image -->
    <div class="focus-image" id="focus-img-wrap">
      <button class="focus-nav focus-nav--prev" id="btn-prev" onclick="focusNav(-1)">&#8592;</button>
      <a id="focus-img-link" href="" target="_blank" rel="noopener noreferrer"
         onclick="if(!event.ctrlKey && !event.metaKey && event.button === 0){ focusOpen(); return false; }">
        <img id="focus-img" src="" alt="" style="display:none">
      </a>
      <div id="focus-img-placeholder" class="focus-image__placeholder">NO IMAGE</div>
      <div class="focus-image__badges" id="focus-badges"></div>
      <button class="focus-nav focus-nav--next" id="btn-next" onclick="focusNav(1)">&#8594;</button>
    </div>

    <!-- Right: details -->
    <div class="focus-details">
      <div class="focus-counter" id="focus-counter">— / —</div>
      <div class="focus-title"   id="focus-title">—</div>

      <div class="focus-price-row">
        <div class="focus-price" id="focus-price">—</div>
        <div class="focus-size"  id="focus-size">—</div>
      </div>

      <div class="focus-date"  id="focus-date"></div>
      <div class="focus-score" id="focus-score" style="display:none"></div>
      <div class="focus-description" id="focus-description" style="display:none">
        <span class="focus-description__label">Description</span>
        <span class="focus-description__text" id="focus-description-text"></span>
      </div>
      <div class="focus-rule"></div>

      <div class="focus-actions">
        <button class="focus-btn btn-open"  id="f-btn-open"      onclick="focusOpen()">Open ↗</button>
        <button class="focus-btn"           id="f-btn-reviewed"  onclick="focusToggleReviewed()">Mark Seen</button>
        <button class="focus-btn"           id="f-btn-interest"  onclick="focusToggleInterested()">☆ Save</button>
        <button class="focus-btn"           id="f-btn-downvote"  onclick="focusToggleDownvote()">✕ Downvote</button>
      </div>

      <div class="focus-notes">
        <textarea id="focus-notes" placeholder="Notes…" oninput="focusNoteInput()"></textarea>
      </div>
    </div>
  </div>

  <!-- Keyboard shortcut bar -->
  <div class="shortcut-bar">
    <span class="shortcut-bar__label">Keys</span>
    <div class="sc"><kbd>←</kbd><kbd>→</kbd><span>Navigate</span></div>
    <div class="sc"><kbd>O</kbd><span>Open listing</span></div>
    <div class="sc"><kbd>S</kbd><span>Save / unsave</span></div>
    <div class="sc"><kbd>R</kbd><span>Mark seen</span></div>
    <div class="sc"><kbd>N</kbd><span>Focus notes</span></div>
    <div class="sc"><kbd>D</kbd><span>Downvote</span></div>
    <div class="sc"><kbd>Esc</kbd><span>Back to grid</span></div>
  </div>
</div>

<script>
// ══════════════════════════════════════════════════════════════════
// Config
// ══════════════════════════════════════════════════════════════════
const RECOMMEND_THRESHOLD = {{ recommend_threshold }};

// ══════════════════════════════════════════════════════════════════
// State
// ══════════════════════════════════════════════════════════════════
const noteTimers = {};
let allListings  = [];
let focusIndex   = 0;
let isFocusMode  = false;

// ══════════════════════════════════════════════════════════════════
// Boot
// ══════════════════════════════════════════════════════════════════
document.addEventListener('DOMContentLoaded', async () => {
  loadStats();
  await loadListings();   // wait for allListings to be populated
  handleUrlParams();      // then jump to listing+mode if specified in URL
  checkSession();
  onScoreSlider();   // initialise dual-range fill and label on page load

  // Calculate masthead height for sticky positioning on initial load
  const h = document.getElementById('masthead').offsetHeight;
  document.documentElement.style.setProperty('--header-h', h + 'px');

  setInterval(loadStats, 120_000);
  setInterval(checkSession, 5 * 60_000);  // re-check session every 5 min
});

// ══════════════════════════════════════════════════════════════════
// URL parameter handler — used when opening a listing in a new tab
// e.g. /?listing=<id>&mode=focus
// ══════════════════════════════════════════════════════════════════
function handleUrlParams() {
  const params    = new URLSearchParams(window.location.search);
  const listingId = params.get('listing');
  const mode      = params.get('mode');
  if (listingId && mode === 'focus') {
    // Remove params from URL bar without reloading (keeps it clean)
    window.history.replaceState({}, '', '/');
    openInFocus(listingId);
  }
}

// ══════════════════════════════════════════════════════════════════
// Toast notifications
// ══════════════════════════════════════════════════════════════════
function toast(message, type = 'info', duration = 4000) {
  // type: ok | info | warn | error | spinner
  const el = document.createElement('div');
  el.className = `toast toast--${type}`;
  el.textContent = message;
  el.onclick = () => el.remove();
  document.getElementById('toast-container').appendChild(el);
  if (duration > 0) setTimeout(() => el.remove(), duration);
  return el;  // caller can hold ref to remove a spinner manually
}

// ══════════════════════════════════════════════════════════════════
// Session status
// ══════════════════════════════════════════════════════════════════
async function checkSession() {
  try {
    const r = await fetch('/api/session_status');
    const d = await r.json();
    const dot = document.getElementById('session-dot');
    if (d.has_session) {
      dot.classList.add('session-dot--ok');
      dot.classList.remove('session-dot--bad');
      dot.title = 'Poshmark session active';
    } else {
      dot.classList.add('session-dot--bad');
      dot.classList.remove('session-dot--ok');
      dot.title = 'No session — run posh_login.py to enable auto-save';
    }
  } catch (_) {}
}

// ══════════════════════════════════════════════════════════════════
// Poshmark auto-save
// ══════════════════════════════════════════════════════════════════
async function poshSave(listing_id, saving) {
  // Only trigger when saving (not when un-saving)
  if (!saving) return;

  const spinner = toast('Saving to Poshmark…', 'spinner', 0);

  try {
    const r    = await fetch(`/api/posh_save/${listing_id}`, { method: 'POST' });
    const data = await r.json();
    spinner.remove();

    switch (data.status) {
      case 'saved':
        toast('✓ Saved to your Poshmark account', 'ok');
        break;
      case 'already_saved':
        toast('Already saved on Poshmark', 'info');
        break;
      case 'no_session':
        toast('⚠ No session — run posh_login.py first', 'error', 8000);
        break;
      case 'login_required':
        toast('⚠ Session expired — run posh_login.py to re-login', 'error', 8000);
        // Update session dot
        const dot = document.getElementById('session-dot');
        dot.classList.add('session-dot--bad');
        dot.classList.remove('session-dot--ok');
        break;
      default:
        toast(`⚠ Poshmark save failed: ${data.message}`, 'error', 8000);
    }
  } catch (err) {
    spinner.remove();
    toast('⚠ Save request failed — is the viewer running?', 'error');
  }
}

// ══════════════════════════════════════════════════════════════════
// Stats
// ══════════════════════════════════════════════════════════════════
let _lastUnscored = 0;

async function loadStats() {
   const r = await fetch('/api/stats');
   const d = await r.json();
   document.getElementById('s-total').textContent    = d.total;
   document.getElementById('s-today').textContent    = d.new_today;
   document.getElementById('s-interest').textContent = d.interested;
   const unrevEl = document.getElementById('s-unrev');
   const numEl   = document.getElementById('s-unrev-num');
   const wrapEl  = document.getElementById('s-unrev-wrap');
   numEl.textContent   = d.unreviewed;
   if (d.unreviewed > 0) {
     wrapEl.classList.add('stat--accent', 'stat--unseen-active');
     wrapEl.classList.remove('stat--beige');
     unrevEl.classList.remove('stat__num--beige');
   } else {
     wrapEl.classList.remove('stat--accent', 'stat--unseen-active');
     wrapEl.classList.add('stat--beige');
     unrevEl.classList.add('stat__num--beige');
   }
   _lastUnscored = d.unscored || 0;
   _updateRecommendBtn();

  if (d.last_run) {
    const dt  = new Date(d.last_run.finished_at).toLocaleString();
    const cls = d.last_run.status === 'ok' ? 'run-ok' : 'run-err';
    document.getElementById('last-run').innerHTML =
      `Last scrape: <span class="${cls}">${dt} &mdash; ${d.last_run.status}</span>`;
  }
}

function _updateRecommendBtn() {
  const btn = document.getElementById('btn-recommend');
  if (!btn) return;
  if (_lastUnscored > 0) {
    btn.classList.add('has-unscored');
    btn.innerHTML = `<span class="rec-count">${_lastUnscored}</span>✦ Recommend`;
  } else {
    btn.classList.remove('has-unscored');
    btn.textContent = '✦ Recommend';
  }
}

// ══════════════════════════════════════════════════════════════════
// Load listings (shared by both modes)
// ══════════════════════════════════════════════════════════════════
async function loadListings() {
  const params = buildFilterParams();
  const r      = await fetch('/api/listings?' + params);
  allListings  = await r.json();

  document.getElementById('results-label').innerHTML =
    `<strong>${allListings.length}</strong> listing${allListings.length !== 1 ? 's' : ''}`;

  if (isFocusMode) {
    focusIndex = 0;
    renderFocus();
  } else {
    renderGrid();
  }
}

function buildFilterParams() {
  const params = new URLSearchParams();
  const val = id => document.getElementById(id).value;
  if (val('f-keyword'))         params.set('keyword',    val('f-keyword'));
  if (val('f-min'))             params.set('min_price',  val('f-min'));
  if (val('f-max'))             params.set('max_price',  val('f-max'));
  if (val('f-nwt') !== '')      params.set('nwt',        val('f-nwt'));
  if (val('f-reviewed') !== '') params.set('reviewed',   val('f-reviewed'));
  if (val('f-interested') !== '')params.set('interested',val('f-interested'));
  if (val('f-downvoted') !== '')params.set('downvoted', val('f-downvoted'));
  if (val('f-since') !== 'all') params.set('since',  val('f-since'));
  if (val('f-sort') !== 'newest') params.set('sort',  val('f-sort'));
  if (val('f-score') !== '')    params.set('score',  val('f-score'));
  // Score sliders — only send if not at defaults (0 and 10)
  const scoreMin = document.getElementById('f-score-min').value;
  const scoreMax = document.getElementById('f-score-max').value;
  if (scoreMin !== '0')  params.set('score_min', scoreMin);
  if (scoreMax !== '10') params.set('score_max', scoreMax);
  return params;
}

// ══════════════════════════════════════════════════════════════════
// Grid rendering
// ══════════════════════════════════════════════════════════════════
function renderGrid() {
  const grid = document.getElementById('grid');
  grid.innerHTML = '';

  if (allListings.length === 0) {
    grid.innerHTML = `
      <div class="empty">
        <div class="empty__headline">Nothing here yet.</div>
        <div class="empty__sub">Try adjusting your filters, or run a scrape.</div>
      </div>`;
    return;
  }
  allListings.forEach((item, i) => grid.appendChild(buildCard(item, i)));
}

function buildCard(item, i) {
  const el = document.createElement('div');
  el.className = ['card', item.reviewed ? 'is-reviewed' : '', item.interested ? 'is-interested' : ''].join(' ').trim();
  el.dataset.id = item.listing_id;
  el.style.animationDelay = `${Math.min(i * 0.04, 0.6)}s`;

  if (i === 0) console.log('[POSH] First listing raw data:', item);

  // Escape listing_id for safe embedding in JS strings and HTML attributes
  const id = esc(item.listing_id);

  const imgSrc  = item.local_image ? `/images/${item.local_image}` : (item.image_url || '');
  const dateStr = item.scraped_at ? new Date(item.scraped_at).toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}) : '';
  const price   = (item.price !== null && item.price !== undefined) ? `$${Number(item.price).toFixed(0)}` : 'No price';
  const title   = item.title || '(No title)';

  el.innerHTML = `
    <a class="card__image-wrap" href="/?listing=${id}&mode=focus" target="_blank" rel="noopener noreferrer"
       title="Middle-click or right-click to open in new tab"
       onclick="if(!event.ctrlKey && !event.metaKey && event.button===0){ openInFocus('${id}'); return false; }">
      ${imgSrc ? `<img src="${imgSrc}" alt="${esc(title)}" loading="lazy">` : `<div class="card__image-placeholder">NO IMAGE</div>`}
      <div class="card__badges">
        ${item.is_nwt     ? `<span class="badge badge--nwt">NWT</span>` : ''}
        ${item.interested ? `<span class="badge badge--interest">★ Saved</span>` : ''}
        ${item.reviewed   ? `<span class="badge badge--reviewed">Seen</span>` : ''}
      </div>
      ${item.score != null ? `<div class="score-badge ${item.score >= RECOMMEND_THRESHOLD ? 'score-badge--high' : 'score-badge--mid'}">${Number(item.score).toFixed(0)}/10</div>` : ''}
      ${item.downvoted ? `<div style="position:absolute;bottom:0.6rem;right:0.6rem;font-family:'DM Mono',monospace;font-size:0.58rem;letter-spacing:0.12em;background:var(--accent);color:#fff;padding:0.18rem 0.45rem;border-radius:1px">✕ DOWN</div>` : ''}
    </a>
    <div class="card__body">
      <div class="card__title">${esc(title)}</div>
      <div class="card__meta">
        <div class="card__price">${price}</div>
        <div class="card__size">${esc(item.size || '—')}</div>
      </div>
      <div class="card__date">${dateStr}</div>
    </div>
    <div class="card__notes">
      <textarea placeholder="Notes…" onchange="saveNote('${id}', this.value)">${esc(item.notes || '')}</textarea>
    </div>
    <div class="card__actions">
      <button class="${item.reviewed  ? 'active-reviewed' : ''}" onclick="toggleReviewed('${id}', this)">${item.reviewed ? '✓ Seen' : 'Mark seen'}</button>
      <button class="${item.interested? 'active-interest' : ''}" onclick="toggleInterested('${id}', this)">${item.interested ? '★ Saved' : '☆ Save'}</button>
      <button class="${item.downvoted  ? 'active-downvote' : ''}" onclick="toggleDownvote('${id}', this)">${item.downvoted ? '✕ Down' : '✕'}</button>
      <button onclick="openListing('${id}')">Open ↗</button>
    </div>`;
  return el;
}

// ══════════════════════════════════════════════════════════════════
// Focus mode rendering
// ══════════════════════════════════════════════════════════════════
function renderFocus() {
  if (allListings.length === 0) {
    document.getElementById('focus-title').textContent   = 'No listings match your filters.';
    document.getElementById('focus-counter').textContent = '0 / 0';
    document.getElementById('focus-price').textContent   = '';
    document.getElementById('focus-size').textContent    = '';
    document.getElementById('focus-date').textContent    = '';
    document.getElementById('focus-img').style.display   = 'none';
    document.getElementById('focus-img-placeholder').style.display = 'flex';
    document.getElementById('focus-badges').innerHTML    = '';
    document.getElementById('focus-notes').value         = '';
    document.getElementById('btn-prev').disabled         = true;
    document.getElementById('btn-next').disabled         = true;
    return;
  }

  const item    = allListings[focusIndex];
  const imgSrc  = item.local_image ? `/images/${item.local_image}` : (item.image_url || '');
  const price   = (item.price !== null && item.price !== undefined) ? `$${Number(item.price).toFixed(0)}` : 'No price';
  const title   = item.title || '(No title)';
  const dateStr = item.scraped_at ? new Date(item.scraped_at).toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'}) : '';

  // Counter
  document.getElementById('focus-counter').textContent = `${focusIndex + 1} / ${allListings.length}`;

  // Image
  const imgEl  = document.getElementById('focus-img');
  const linkEl = document.getElementById('focus-img-link');
  const phEl   = document.getElementById('focus-img-placeholder');
  // Keep anchor href current so right-click / ctrl+click works
  linkEl.href = item.post_url || '';
  if (imgSrc) {
    imgEl.src             = imgSrc;
    imgEl.alt             = title;
    imgEl.style.display   = 'block';
    phEl.style.display    = 'none';
  } else {
    imgEl.style.display   = 'none';
    phEl.style.display    = 'flex';
  }

  // Badges
  document.getElementById('focus-badges').innerHTML = [
    item.is_nwt     ? `<span class="badge badge--nwt">NWT</span>`      : '',
    item.interested ? `<span class="badge badge--interest">★ Saved</span>` : '',
    item.reviewed   ? `<span class="badge badge--reviewed">Seen</span>` : '',
  ].join('');

  // Text fields
  document.getElementById('focus-title').textContent = title;
  document.getElementById('focus-price').textContent = price;
  document.getElementById('focus-size').textContent  = item.size || '—';
  document.getElementById('focus-date').textContent  = dateStr ? `Scraped ${dateStr}` : '';

  // Score line in focus mode
  const scoreEl = document.getElementById('focus-score');
  if (scoreEl) {
    if (item.score != null) {
      const label = item.score >= RECOMMEND_THRESHOLD ? 'Recommended' : 'Score';
      scoreEl.innerHTML = `<strong>${label}: ${Number(item.score).toFixed(0)}/10</strong>${item.score_reason ? ' — ' + esc(item.score_reason) : ''}`;
      scoreEl.style.display = 'block';
    } else {
      scoreEl.style.display = 'none';
    }
  }

  // Description
  const descEl = document.getElementById('focus-description');
  const descText = document.getElementById('focus-description-text');
  if (descEl && descText) {
    const d = item.description || '';
    descText.textContent = d;
    descEl.style.display = d ? 'block' : 'none';
  }

  document.getElementById('focus-notes').value       = item.notes || '';

  // Action button states
  const btnR = document.getElementById('f-btn-reviewed');
  const btnI = document.getElementById('f-btn-interest');
  const btnD = document.getElementById('f-btn-downvote');
  btnR.textContent = item.reviewed   ? '✓ Seen'   : 'Mark Seen';
  btnR.classList.toggle('is-active-sage',   !!item.reviewed);
  btnI.textContent = item.interested ? '★ Saved'  : '☆ Save';
  btnI.classList.toggle('is-active-gold',   !!item.interested);
  btnD.textContent = item.downvoted  ? '✕ Downvoted' : '✕ Downvote';
  btnD.classList.toggle('is-active-accent', !!item.downvoted);

  // Prev / next arrows
  document.getElementById('btn-prev').disabled = focusIndex === 0;
  document.getElementById('btn-next').disabled = focusIndex === allListings.length - 1;
}

// Navigate focus mode
function focusNav(dir) {
  const next = focusIndex + dir;
  if (next < 0 || next >= allListings.length) return;
  focusIndex = next;
  const item = allListings[focusIndex];
  if (item && !item.reviewed) {
    item.reviewed = 1;
    patch(item.listing_id, { reviewed: true });
  }
  renderFocus();
  loadStats();
}

// Focus mode actions
async function focusOpen() {
  const item = allListings[focusIndex];
  if (!item) return;
  const r    = await fetch(`/api/open/${item.listing_id}`, { method: 'POST' });
  const data = await r.json();
  if (data.url) window.open(data.url, '_blank', 'noopener,noreferrer');
}

async function focusToggleReviewed() {
  const item = allListings[focusIndex];
  if (!item) return;
  item.reviewed = item.reviewed ? 0 : 1;
  await patch(item.listing_id, { reviewed: !!item.reviewed });
  renderFocus();
  loadStats();
}

async function focusToggleDownvote() {
  const item = allListings[focusIndex];
  if (!item) return;
  item.downvoted = item.downvoted ? 0 : 1;
  const r    = await fetch(`/api/downvote/${item.listing_id}`, { method: 'POST' });
  const data = await r.json();
  if (data.ok) renderFocus();
}

async function focusToggleInterested() {
  const item = allListings[focusIndex];
  if (!item) return;
  const saving = !item.interested;  // true = we are saving, false = un-saving
  item.interested = saving ? 1 : 0;
  await patch(item.listing_id, { interested: saving });
  renderFocus();
  loadStats();
  poshSave(item.listing_id, saving);  // fire-and-forget; result shown via toast
}

function focusNoteInput() {
  const item = allListings[focusIndex];
  if (!item) return;
  const val = document.getElementById('focus-notes').value;
  item.notes = val;
  clearTimeout(noteTimers['focus']);
  noteTimers['focus'] = setTimeout(() => patch(item.listing_id, { notes: val }), 600);
}

// ══════════════════════════════════════════════════════════════════
// Mode toggle
// ══════════════════════════════════════════════════════════════════
function toggleMode(startIndex = 0) {
  isFocusMode = !isFocusMode;
  document.body.classList.toggle('focus-mode', isFocusMode);
  document.getElementById('btn-mode').textContent = isFocusMode ? '⊞ Grid Mode' : '⊞ Focus Mode';

  // Set CSS variable for header height so sticky bar and focus-view calculate correctly
  const h = document.getElementById('masthead').offsetHeight;
  document.documentElement.style.setProperty('--header-h', h + 'px');

  if (isFocusMode) {
    focusIndex = startIndex;
    const item = allListings[focusIndex];
    if (item && !item.reviewed) {
      item.reviewed = 1;
      patch(item.listing_id, { reviewed: true });
    }
    renderFocus();
    loadStats();
  } else {
    renderGrid();
    loadStats();
  }
}

function openInFocus(id) {
  // Find the listing's index in the current filtered set
  const idx = allListings.findIndex(l => l.listing_id === id);
  if (idx === -1) return;
  // If already in focus mode just jump to it, otherwise switch modes
  if (isFocusMode) {
    focusIndex = idx;
    const item = allListings[focusIndex];
    if (item && !item.reviewed) {
      item.reviewed = 1;
      patch(item.listing_id, { reviewed: true });
    }
    renderFocus();
    loadStats();
  } else {
    toggleMode(idx);
  }
}

// ══════════════════════════════════════════════════════════════════
// Keyboard shortcuts (focus mode only, except Esc)
// ══════════════════════════════════════════════════════════════════
document.addEventListener('keydown', e => {
  // Never intercept when user is typing in a text field
  const tag = document.activeElement.tagName;
  if (tag === 'INPUT' || tag === 'SELECT') return;

  // Esc from focus mode → back to grid
  if (e.key === 'Escape' && isFocusMode) {
    toggleMode();
    return;
  }

  if (!isFocusMode) return;

  // Allow notes textarea to capture N and other keys when focused
  if (tag === 'TEXTAREA' && e.key !== 'Escape') return;

  switch (e.key) {
    case 'ArrowLeft':
      e.preventDefault();
      focusNav(-1);
      break;
    case 'ArrowRight':
      e.preventDefault();
      focusNav(1);
      break;
    case 'o':
    case 'O':
      focusOpen();
      break;
    case 's':
    case 'S':
      focusToggleInterested();
      break;
    case 'r':
    case 'R':
      focusToggleReviewed();
      break;
    case 'n':
    case 'N':
      e.preventDefault();
      document.getElementById('focus-notes').focus();
      break;
    case 'd':
    case 'D':
      focusToggleDownvote();
      break;
  }
});

// ══════════════════════════════════════════════════════════════════
// Shared actions (grid mode)
// ══════════════════════════════════════════════════════════════════
async function openListing(id) {
  const r    = await fetch(`/api/open/${id}`, { method: 'POST' });
  const data = await r.json();
  if (data.url) window.open(data.url, '_blank', 'noopener,noreferrer');
  else console.warn('No URL returned for listing', id);

  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) {
    card.classList.add('is-reviewed');
    const btn = card.querySelector('.card__actions button:first-child');
    if (btn) { btn.textContent = '✓ Seen'; btn.classList.add('active-reviewed'); }
    const badges = card.querySelector('.card__badges');
    if (badges && !badges.querySelector('.badge--reviewed'))
      badges.insertAdjacentHTML('beforeend', `<span class="badge badge--reviewed">Seen</span>`);
  }
  // Sync in-memory state
  const item = allListings.find(l => l.listing_id === id);
  if (item) item.reviewed = 1;
  loadStats();
}

async function toggleReviewed(id, btn) {
  const item = allListings.find(l => l.listing_id === id);
  const next = item ? !item.reviewed : true;
  if (item) item.reviewed = next ? 1 : 0;
  await patch(id, { reviewed: next });
  btn.classList.toggle('active-reviewed', next);
  btn.textContent = next ? '✓ Seen' : 'Mark seen';
  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) card.classList.toggle('is-reviewed', next);
  loadStats();
}

async function toggleDownvote(id, btn) {
  const item = allListings.find(l => l.listing_id === id);
  const next = item ? !item.downvoted : true;
  if (item) item.downvoted = next ? 1 : 0;
  const r    = await fetch(`/api/downvote/${id}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ downvoted: next }),
  });
  btn.classList.toggle('active-downvote', next);
  btn.textContent = next ? '✕ Down' : '✕';
  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) card.classList.toggle('is-downvoted', next);
}

async function toggleInterested(id, btn) {
  const item = allListings.find(l => l.listing_id === id);
  const next = item ? !item.interested : true;
  if (item) item.interested = next ? 1 : 0;
  await patch(id, { interested: next });
  btn.classList.toggle('active-interest', next);
  btn.textContent = next ? '★ Saved' : '☆ Save';
  const card = document.querySelector(`[data-id="${id}"]`);
  if (card) card.classList.toggle('is-interested', next);
  loadStats();
  poshSave(id, next);  // fire-and-forget; result shown via toast
}

function saveNote(id, value) {
  clearTimeout(noteTimers[id]);
  noteTimers[id] = setTimeout(() => patch(id, { notes: value }), 600);
}

async function patch(id, data) {
   await fetch(`/api/review/${id}`, {
     method:  'POST',
     headers: { 'Content-Type': 'application/json' },
     body:    JSON.stringify(data),
   });
 }

async function markAllSeen() {
    const unrevEl = document.getElementById('s-unrev');
    const numEl   = document.getElementById('s-unrev-num');
    const wrapEl  = document.getElementById('s-unrev-wrap');
    const unrev = parseInt(numEl.textContent) || 0;
    if (unrev === 0) return;
    const spinner = toast('Marking all as seen…', 'spinner', 0);
    try {
      const r = await fetch('/api/mark-all-seen', { method: 'POST' });
      const data = await r.json();
      spinner.remove();
      if (data.ok) {
        toast(`✓ Marked ${data.marked} as seen`, 'ok');
        numEl.textContent = '0';
        wrapEl.classList.remove('stat--accent', 'stat--unseen-active');
        wrapEl.classList.add('stat--beige');
        unrevEl.classList.add('stat__num--beige');
        loadListings();
        loadStats();
      } else {
        toast('⚠ Failed to mark all as seen', 'error');
      }
    } catch (err) {
      spinner.remove();
      toast('⚠ Failed to mark all as seen', 'error');
    }
  }

 // ══════════════════════════════════════════════════════════════════
 // Score dual-handle slider
// ══════════════════════════════════════════════════════════════════
function onScoreSlider() {
  const minEl = document.getElementById('f-score-min');
  const maxEl = document.getElementById('f-score-max');
  let minVal  = parseInt(minEl.value, 10);
  let maxVal  = parseInt(maxEl.value, 10);

  // Allow handles to meet (equal values OK) but not cross
  if (minVal > maxVal) {
    // Whichever handle moved last takes priority — clamp the other
    if (document.activeElement === minEl) {
      minEl.value = maxVal;
      minVal = maxVal;
    } else {
      maxEl.value = minVal;
      maxVal = minVal;
    }
  }

  // Z-index: promote whichever handle needs to escape its edge
  // — at right edge (both=10): min on top so it can drag left
  // — everywhere else (incl. both=0): max on top so it can drag right
  minEl.style.zIndex = (minVal === maxVal && minVal === 10) ? '5' : '3';
  maxEl.style.zIndex = '4';

  // Update label
  const label = minVal === maxVal ? `${minVal}` : `${minVal} – ${maxVal}`;
  document.getElementById('score-slider-vals').textContent = label;

  // Update the gold fill segment on the track
  const fill  = document.getElementById('score-range-fill');
  const pct   = (v) => (v / 10) * 100;
  fill.style.left  = `${pct(minVal)}%`;
  fill.style.width = `${pct(maxVal) - pct(minVal)}%`;
}

// ══════════════════════════════════════════════════════════════════
// Recommender
// ══════════════════════════════════════════════════════════════════
let _recPollTimer = null;

async function startRecommender() {
  const btn = document.getElementById('btn-recommend');
  btn.disabled = true;
  btn.classList.add('is-running');
  btn.classList.remove('has-unscored');

  btn.textContent = 'Running…';

  const spinner = toast('Starting recommender…', 'spinner', 0);

  try {
    const r    = await fetch('/api/recommend', {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({}),
    });
    const data = await r.json();
    spinner.remove();

    if (!data.ok) {
      toast(`⚠ ${data.error}`, 'error', 8000);
      _resetRecommendBtn();
      return;
    }

    toast('Recommender running in background…', 'info', 3000);
    _pollRecommender();

  } catch (err) {
    spinner.remove();
    toast('⚠ Could not start recommender — is Ollama running?', 'error', 8000);
    _resetRecommendBtn();
  }
}

function _pollRecommender() {
  clearTimeout(_recPollTimer);
  _recPollTimer = setTimeout(async () => {
    try {
      const r    = await fetch('/api/recommend/status');
      const data = await r.json();
      const btn  = document.getElementById('btn-recommend');

      if (data.status === 'running') {
        // Update button with progress if scoring has started
        btn.textContent = 'Running…';
        _pollRecommender();   // keep polling every 2s

      } else if (data.status === 'done') {
        toast(`✓ ${data.message}`, 'ok', 6000);
        _resetRecommendBtn();
        loadListings();       // refresh grid to show scores
        loadStats();

      } else if (data.status === 'error') {
        toast(`⚠ Recommender error: ${data.message}`, 'error', 10000);
        _resetRecommendBtn();
      } else {
        // idle — shouldn't happen mid-run but handle gracefully
        _resetRecommendBtn();
      }
    } catch (_) {
      _pollRecommender();     // network blip — keep polling
    }
  }, 2000);
}

function _resetRecommendBtn() {
  const btn = document.getElementById('btn-recommend');
  btn.disabled  = false;
  btn.classList.remove('is-running');
  _updateRecommendBtn();
}

// ══════════════════════════════════════════════════════════════════
// Analytics
// ══════════════════════════════════════════════════════════════════
let _analyticsOpen   = false;
let _togglesInitialized = false;
let _chartInstances       = {};   // keyed by canvas id — destroyed on reload
let _lastPriceBuckets     = null;
let _lastPriceValues      = null;
let _lastOverflowCount    = 0;
let _lastBreakdown        = null;

function toggleAnalytics() {
  _analyticsOpen = !_analyticsOpen;
  document.body.classList.toggle('analytics-mode', _analyticsOpen);
  document.getElementById('btn-analytics').classList.toggle('is-active', _analyticsOpen);

  // Exit other modes if open
  if (_analyticsOpen) {
    if (isFocusMode) toggleMode();   // return to grid first
    loadAnalytics();
    if (!_togglesInitialized) {
      _initPriceToggles();
      _togglesInitialized = true;
    }
  }
}

async function loadAnalytics() {
  // Always fetch bayes=1 so adaptive bins are pre-cached — toggle never needs a re-fetch
  const r    = await fetch('/api/analytics?bayes=1');
  const data = await r.json();
  _lastBayesBins = data.bayes_bins ?? null;   // cache once; never wiped by re-renders
  renderSummary(data.breakdown);
  renderScoreHist(data.score_hist, data.breakdown);
  renderPriceHist(data.price_buckets, data.price_values, data.overflow_count, data.breakdown,
                  _useBayesBlocks ? _lastBayesBins : null);
  renderGrowth(data.cumulative);
  renderRuns(data.runs);
}

// ── Chart.js shared defaults ───────────────────────────────────────
function _chartDefaults() {
  const style = getComputedStyle(document.documentElement);
  return {
    ink:    style.getPropertyValue('--ink').trim()    || '#1a1008',
    ghost:  style.getPropertyValue('--ghost').trim()  || '#8a7a68',
    rule:   style.getPropertyValue('--rule').trim()   || '#c8b89a',
    gold:   style.getPropertyValue('--gold').trim()   || '#c9962a',
    teal:   style.getPropertyValue('--teal').trim()   || '#1a8a8a',
    purple: style.getPropertyValue('--purple').trim() || '#7b4ab5',
    accent: style.getPropertyValue('--accent').trim() || '#b5341a',
    sage:   style.getPropertyValue('--sage').trim()   || '#4a6741',
    cream:  style.getPropertyValue('--cream').trim()  || '#ede7d8',
  };
}

function _destroyChart(id) {
  if (_chartInstances[id]) {
    _chartInstances[id].destroy();
    delete _chartInstances[id];
  }
  if (id === 'chart-price') {
    const c = document.getElementById('chart-price');
    if (c && c._priceHistHandler) {
      c.removeEventListener('mousemove', c._priceHistHandler);
      c._priceHistHandler = null;
    }
    const t = document.getElementById('price-hist-tooltip');
    if (t) t.style.display = 'none';
  }
}

function _baseOpts(c) {
  return {
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: { display: false },
      tooltip: {
        backgroundColor: c.ink,
        titleFont: { family: "'DM Mono', monospace", size: 11 },
        bodyFont:  { family: "'DM Mono', monospace", size: 11 },
        padding: 8,
      },
    },
    scales: {
      x: {
        ticks: { color: c.ghost, font: { family: "'DM Mono', monospace", size: 10 } },
        grid:  { color: c.rule + '44' },
      },
      y: {
        ticks: { color: c.ghost, font: { family: "'DM Mono', monospace", size: 10 } },
        grid:  { color: c.rule + '44' },
        beginAtZero: true,
      },
    },
  };
}

// ── Summary stat row ──────────────────────────────────────────────
function renderSummary(b) {
  const fmt = (v) => v == null ? '—' : v;
  const reviewed = b.reviewed ?? 0;
  const saved = b.saved ?? 0;
  const downvoted = b.downvoted ?? 0;
  const total = b.total ?? 0;
  const pct = (n) => total > 0 ? ((n / total) * 100).toFixed(1) : '0.0';
  const items = [
    { num: `${reviewed} / ${total}`,   label: `${pct(reviewed)}% reviewed`,   cls: '' },
    { num: `${saved} / ${total}`,      label: `${pct(saved)}% saved`,         cls: 'an-stat--gold' },
    { num: `${downvoted} / ${total}`,  label: `${pct(downvoted)}% downvoted`, cls: 'an-stat--accent' },
    { num: fmt(b.nwt),                 label: 'NWT',                         cls: 'an-stat--sage' },
  ];
  document.getElementById('an-summary').innerHTML = items.map(i => `
    <div class="an-stat ${i.cls}">
      <div class="an-stat__num">${i.num}</div>
      <div class="an-stat__label">${i.label}</div>
    </div>`).join('');
}

// ── Score histogram ───────────────────────────────────────────────
function renderScoreHist(hist, b) {
  _destroyChart('chart-score');
  const c      = _chartDefaults();
  const labels = ['0','1','2','3','4','5','6','7','8','9','10'];
  const data   = labels.map(l => hist[l] || 0);
  const colors = labels.map(l => parseInt(l) >= 7 ? c.gold : c.rule);

  document.getElementById('an-score-sub').textContent =
    `${b.scored} scored listings`;

  // ── Compute median from histogram ──────────────────────────────
  const total = data.reduce((s, v) => s + v, 0);
  let half = total / 2, median = 0;
  for (let i = 0; i < data.length; i++) {
    half -= data[i];
    if (half <= 0) { median = i; break; }
  }
  const recommended = b.recommended ?? 0;
  const medLinePlugin = {
    id: 'medianLine',
    afterDraw: (chart) => {
      const { ctx, chartArea, scales } = chart;
      const xMin = scales.x.getPixelForValue(RECOMMEND_THRESHOLD - 0.5);
      const xMax = scales.x.getPixelForValue(10.5);
      const barH = 18;
      const barY = chartArea.top + 2;
      // ── Thick gold horizontal line from threshold to 10 ────────
      if (xMax > xMin) {
        ctx.save();
        ctx.strokeStyle = c.gold;
        ctx.lineWidth = 3;
        ctx.beginPath();
        ctx.moveTo(xMin, barY + barH / 2);
        ctx.lineTo(xMax, barY + barH / 2);
        ctx.stroke();
        // ── Recommended count label pill centered above the line ───
        if (recommended > 0) {
          const label = `Recommended: ${recommended}`;
          const metrics = ctx.measureText(label);
          const pad = 4;
          const pillW = metrics.width + pad * 2;
          const pillH = 14;
          const pillX = (xMin + xMax) / 2 - pillW / 2;
          const pillY = barY + barH / 2 - 1.5 - pillH - 2;
          ctx.fillStyle = c.cream;
          ctx.fillRect(pillX, pillY, pillW, pillH);
          ctx.fillStyle = c.ink;
          ctx.font = "10px 'DM Mono', monospace";
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(label, pillX + pillW / 2, pillY + pillH / 2);
        }
        ctx.restore();
      }
      // ── Vertical dashed line for median ────────────────────────
      const x = scales.x.getPixelForValue(median);
      if (x < chartArea.left || x > chartArea.right) return;
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = c.gold;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(x, chartArea.top + barH + 2);
      ctx.lineTo(x, chartArea.bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      // Label pill inside chart area below the bar
      const label = `Median: ${median}`;
      const metrics = ctx.measureText(label);
      const pillPad = 4;
      const pillW = metrics.width + pillPad * 2;
      const pillH = 14;
      const pillX = Math.max(chartArea.left + 2, Math.min(x - pillW / 2, chartArea.right - pillW - 2));
      const pillY = chartArea.top + barH + 2;
      ctx.fillStyle = c.cream;
      ctx.fillRect(pillX, pillY, pillW, pillH);
      ctx.fillStyle = c.ink;
      ctx.font = "10px 'DM Mono', monospace";
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(label, pillX + pillW / 2, pillY + pillH / 2);
      ctx.restore();
    },
  };

  _chartInstances['chart-score'] = new Chart(
    document.getElementById('chart-score'),
    {
      type: 'bar',
      data: { labels, datasets: [{ data, backgroundColor: colors, borderWidth: 0 }] },
      options: {
        ..._baseOpts(c),
        barPercentage: 1.0,
        categoryPercentage: 1.0,
        plugins: { ..._baseOpts(c).plugins,
          tooltip: { ..._baseOpts(c).plugins.tooltip,
            callbacks: { label: ctx => ` ${ctx.raw} listing${ctx.raw !== 1 ? 's' : ''}` }
          }
        },
      },
      plugins: [medLinePlugin],
    }
  );
}

// ── Native Chart.js plugin: vertical marker line ───────────────────
function _markerPlugin(ceiling, color, overflowCount) {
  return {
    id: 'priceMarker',
    afterDraw(chart) {
      const { ctx, scales, chartArea } = chart;
      const xScale = scales.x;
      if (!xScale || !chartArea) return;
      const x = xScale.getPixelForValue(ceiling);
      if (x < chartArea.left || x > chartArea.right) return;
      ctx.save();
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(x, chartArea.top);
      ctx.lineTo(x, chartArea.bottom);
      ctx.stroke();
      // Label
      if (overflowCount > 0) {
        ctx.setLineDash([]);
        ctx.fillStyle = color;
        ctx.font = "9px 'DM Mono', monospace";
        const text = `n=${overflowCount} above $${ceiling}`;
        const tw = ctx.measureText(text).width;
        const lx = Math.min(x + 6, chartArea.right - tw - 4);
        const ly = chartArea.top + 14;
        ctx.fillRect(lx - 3, ly - 9, tw + 6, 14);
        ctx.fillStyle = '#fff';
        ctx.fillText(text, lx, ly);
      }
      ctx.restore();
    },
  };
}

// ── Price chart method toggles ───────────────────────────────────────
let _priceMethods = new Set(['lognormal']);
let _useBayesBlocks = false;
let _lastBayesBins = null;

function _methodColor(m) {
  return m === 'gaussian' ? 'gaussian' : m === 'logKde' ? 'logkde' : m === 'bayes' ? 'bayes' : 'lognormal';
}

function _initPriceToggles() {
  const bar = document.getElementById('an-price-toggles');
  if (!bar) return;
  bar.querySelectorAll('.an-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const method = btn.dataset.method;
      if (_priceMethods.has(method)) {
        _priceMethods.delete(method);
        btn.classList.remove(`active-${_methodColor(method)}`);
      } else {
        _priceMethods.add(method);
        btn.classList.add(`active-${_methodColor(method)}`);
      }
      renderPriceHist(_lastPriceBuckets, _lastPriceValues, _lastOverflowCount, _lastBreakdown, _useBayesBlocks ? _lastBayesBins : null);
    });
  });
  const checkbox = document.getElementById('an-bayes-checkbox');
  if (checkbox) {
    checkbox.addEventListener('change', () => {
      _useBayesBlocks = checkbox.checked;
      // Re-render from cache — no fetch needed, bayes bins are already loaded
      renderPriceHist(_lastPriceBuckets, _lastPriceValues, _lastOverflowCount, _lastBreakdown, _useBayesBlocks ? _lastBayesBins : null);
    });
  }
}


function renderPriceHist(buckets, values, overflowCount, b, bayesBins) {
  _destroyChart('chart-price');

  // Store for toggle re-render (bayes bins are owned by loadAnalytics, not here)
  _lastPriceBuckets = buckets;
  _lastPriceValues  = values;
  _lastOverflowCount = overflowCount;
  _lastBreakdown    = b;

  const c = _chartDefaults();

  document.getElementById('an-price-sub').textContent =
    `$${b.min_price ?? '—'} – $${b.max_price ?? '—'} · avg $${b.avg_price ?? '—'}`;

  const OVERFLOW_CEILING = 250;

  // ── Histogram bin data (fixed-width or Bayesian Blocks) ────────────
  let histEntries, histMax, xCeil, tickStep;

  if (bayesBins && bayesBins.length > 0) {
    // Bayesian Blocks: variable-width bins from Python
    histEntries = bayesBins;
    histMax = Math.max(...bayesBins.map(b => b.count), 1);
    xCeil = OVERFLOW_CEILING;
    tickStep = 25;
  } else {
    // Fixed-width $10 bins
    const BIN_WIDTH = 10;
    const bins = {};
    for (const v of values) {
      if (v >= OVERFLOW_CEILING) continue;
      const binStart = Math.floor(v / BIN_WIDTH) * BIN_WIDTH;
      bins[binStart] = (bins[binStart] || 0) + 1;
    }
    histEntries = Object.entries(bins).map(([lo, count]) => ({ lo: parseInt(lo), hi: parseInt(lo) + BIN_WIDTH, count }));
    histMax = Math.max(...Object.values(bins), 1);
    let xCeilRaw = OVERFLOW_CEILING;
    for (const curve of []) {
      const max = curve.data?.[curve.data.length - 1]?.x ?? OVERFLOW_CEILING;
      xCeilRaw = Math.max(xCeilRaw, max);
    }
    xCeil = Math.min(Math.ceil(xCeilRaw / BIN_WIDTH) * BIN_WIDTH, OVERFLOW_CEILING);
    tickStep = BIN_WIDTH;
  }

  // ── Compute x-axis ceiling from all active KDE curves ──────────────
  let curveXCeil = OVERFLOW_CEILING;
  const activeCurves = [];

  if (_priceMethods.has('lognormal')) {
    const kdeResult = lognormalPdfPoints(values);
    if (kdeResult) {
      const { points } = kdeResult;
      const max = Math.max(...points.map(p => p.y));
      const scale = histMax / (max || 1);
      activeCurves.push({
        label: 'Log-Normal', type: 'line',
        data: points.map(p => ({ x: p.x, y: p.y * scale })),
        color: c.purple,
      });
    }
  }

  if (_priceMethods.has('gaussian')) {
    const kdeResult = gaussianKde(values, OVERFLOW_CEILING);
    if (kdeResult) {
      const { points } = kdeResult;
      const max = Math.max(...points.map(p => p.y));
      const scale = histMax / (max || 1);
      activeCurves.push({
        label: 'Gaussian KDE', type: 'line',
        data: points.map(p => ({ x: p.x, y: p.y * scale })),
        color: c.gold,
      });
    }
  }

  if (_priceMethods.has('logKde')) {
    const kdeResult = logKdePoints(values, OVERFLOW_CEILING);
    if (kdeResult) {
      const { points } = kdeResult;
      const max = Math.max(...points.map(p => p.y));
      const scale = histMax / (max || 1);
      activeCurves.push({
        label: 'Log KDE', type: 'line',
        data: points.map(p => ({ x: p.x, y: p.y * scale })),
        color: c.teal,
      });
    }
  }

  for (const curve of activeCurves) {
    const max = curve.data[curve.data.length - 1]?.x ?? OVERFLOW_CEILING;
    curveXCeil = Math.max(curveXCeil, max);
  }
  xCeil = Math.min(Math.ceil(curveXCeil / tickStep) * tickStep, OVERFLOW_CEILING);

  // ── Build Chart.js datasets (legend order: Histogram, Log-Normal, Gaussian KDE, Log KDE) ─
  // Histogram data stored for custom rectangle drawing
  const datasets = [
    {
      label: 'Histogram',
      data: histEntries.map(e => ({ x: (e.lo + e.hi) / 2, y: e.count })),
      backgroundColor: 'transparent',
      borderWidth: 0,
    },
    ...activeCurves.map(curve => ({
      label: curve.label, type: curve.type,
      data: curve.data[0]?.x > 0 ? [{ x: 0, y: 0 }, ...curve.data] : curve.data,
      borderColor: curve.color,
      backgroundColor: curve.color + '18',
      borderWidth: 2,
      pointRadius: 0,
      fill: true,
      tension: 0.4,
      xAxisID: 'x',
      yAxisID: 'y',
    })),
  ];

  // ── Custom plugin: draw histogram bars (fixed or variable-width) ──
  const histBarPlugin = {
    id: 'histBars',
    afterDatasetsDraw: (chart) => {
      if (chart.getDatasetMeta(0).hidden) return;
      const { ctx, chartArea, scales } = chart;
      const yTop = chartArea.top;
      const yBot = chartArea.bottom;
      for (const entry of histEntries) {
        const x0 = scales.x.getPixelForValue(entry.lo);
        const x1 = scales.x.getPixelForValue(entry.hi);
        const barH = (entry.count / histMax) * (yBot - yTop);
        ctx.fillStyle = c.sage + '33';
        ctx.fillRect(x0, yBot - barH, x1 - x0, barH);
      }
    },
  };

  _chartInstances['chart-price'] = new Chart(
    document.getElementById('chart-price'),
    {
      type: 'bar',
      data: { datasets },
      options: {
        ..._baseOpts(c),
        plugins: {
          ..._baseOpts(c).plugins,
          legend: {
            display: true,
            labels: {
              color: c.ghost, font: { family: "'DM Mono', monospace", size: 9 },
              boxWidth: 12, boxHeight: 2, padding: 8,
            }
          },
          tooltip: { enabled: false },
        },
        scales: {
          x: {
            type: 'linear',
            offset: false,
            min: 0, max: xCeil,
            ticks: { ..._baseOpts(c).scales.x.ticks, stepSize: tickStep, callback: v => '$' + v, maxRotation: 90, minRotation: 90 },
            grid: { color: c.rule + '44', offset: false },
            title: { display: true, text: 'Price ($)', color: c.ghost, font: { size: 10 } },
          },
          y: { ..._baseOpts(c).scales.y, title: { display: true, text: 'Count', color: c.ghost, font: { size: 10 } } },
        },
      },
      plugins: [_markerPlugin(OVERFLOW_CEILING, c.accent + '88', overflowCount), histBarPlugin],
    }
  );

  // ── Custom cursor-following tooltip for histogram bars ──
  const _priceHistCanvas = document.getElementById('chart-price');
  const _priceHistTooltip = document.getElementById('price-hist-tooltip');
  function _priceHistMouseMove(e) {
    const ch = _chartInstances['chart-price'];
    if (!ch || !ch.scales.x) { _priceHistTooltip.style.display = 'none'; return; }
    const rect = _priceHistCanvas.getBoundingClientRect();
    const px = e.clientX - rect.left;
    const dataX = ch.scales.x.getValueForPixel(px);
    if (dataX == null) { _priceHistTooltip.style.display = 'none'; return; }
    let bin = null;
    if (ch.getDatasetMeta(0).hidden) { _priceHistTooltip.style.display = 'none'; return; }
    for (const b of histEntries) {
      if (dataX >= b.lo && dataX < b.hi) { bin = b; break; }
    }
    if (!bin) { _priceHistTooltip.style.display = 'none'; return; }

    // Y-coordinate check: tooltip only shows within the actual bar area
    const yTop = ch.chartArea.top;
    const yBot = ch.chartArea.bottom;
    const barH = (bin.count / histMax) * (yBot - yTop);
    const barTop = yBot - barH;
    const py = e.clientY - rect.top;
    if (py < barTop) { _priceHistTooltip.style.display = 'none'; return; }

    _priceHistTooltip.style.display = 'block';
    _priceHistTooltip.innerHTML = `<table style="border-collapse:collapse"><tr><td style="text-align:right;padding-right:6px;white-space:nowrap">Bin Edges:</td><td>[$${bin.lo}, $${bin.hi})</td></tr><tr><td style="text-align:right;padding-right:6px;white-space:nowrap">Count:</td><td>${bin.count}</td></tr></table>`;
    let tx = e.clientX + 12, ty = e.clientY - _priceHistTooltip.offsetHeight - 8;
    if (tx + _priceHistTooltip.offsetWidth > window.innerWidth - 8) tx = e.clientX - _priceHistTooltip.offsetWidth - 12;
    if (ty < 8) ty = e.clientY + 16;
    _priceHistTooltip.style.left = tx + 'px';
    _priceHistTooltip.style.top = ty + 'px';
  }
  _priceHistCanvas.addEventListener('mousemove', _priceHistMouseMove);
  _priceHistCanvas.addEventListener('mouseleave', () => { _priceHistTooltip.style.display = 'none'; });
  _priceHistCanvas._priceHistHandler = _priceHistMouseMove;
}

// ── Cumulative growth ─────────────────────────────────────────────
function renderGrowth(cumulative) {
  _destroyChart('chart-growth');
  const c      = _chartDefaults();
  // Show at most last 90 data points to keep chart readable
  const slice  = cumulative.slice(-90);
  const labels = slice.map(r => r.day);
  const totals = slice.map(r => r.total);
  const news   = slice.map(r => r.new);

  _chartInstances['chart-growth'] = new Chart(
    document.getElementById('chart-growth'),
    {
      type: 'line',
      data: {
        labels,
        datasets: [
          {
            label: 'Total',
            data: totals,
            borderColor: c.ink,
            backgroundColor: c.ink + '18',
            borderWidth: 2,
            pointRadius: 0,
            fill: true,
            tension: 0.3,
            yAxisID: 'yTotal',
          },
          {
            label: 'New',
            data: news,
            borderColor: c.gold,
            backgroundColor: 'transparent',
            borderWidth: 1.5,
            pointRadius: 0,
            borderDash: [4, 3],
            tension: 0.3,
            yAxisID: 'yNew',
          },
        ],
      },
      options: {
        ..._baseOpts(c),
        plugins: {
          ..._baseOpts(c).plugins,
          legend: { display: true,
            labels: { color: c.ghost, font: { family: "'DM Mono', monospace", size: 10 }, boxWidth: 20 }
          },
        },
        scales: {
          x:      { ..._baseOpts(c).scales.x,
            ticks: { ..._baseOpts(c).scales.x.ticks, maxTicksLimit: 8 }
          },
          yTotal: { ..._baseOpts(c).scales.y, position: 'left' },
          yNew:   { ..._baseOpts(c).scales.y, position: 'right',
            grid: { drawOnChartArea: false } },
        },
      },
    }
  );
}

// ── Scrape run history ────────────────────────────────────────────
function renderRuns(runs) {
  _destroyChart('chart-runs');
  const c      = _chartDefaults();
  const labels = runs.map((r, i) => {
    const d = r.started_at ? new Date(r.started_at) : null;
    return d ? `${d.getMonth()+1}/${d.getDate()}` : `#${r.id}`;
  });
  const newData  = runs.map(r => r.new_listings  || 0);
  const totData  = runs.map(r => r.total_scraped || 0);
  const colors   = runs.map(r => r.status === 'error' ? c.accent + 'cc' : c.sage + 'cc');

  _chartInstances['chart-runs'] = new Chart(
    document.getElementById('chart-runs'),
    {
      type: 'bar',
      data: {
        labels,
        datasets: [
          { label: 'Total scraped', data: totData,
            backgroundColor: c.rule + '55', borderRadius: 2 },
          { label: 'New', data: newData, backgroundColor: c.sage + 'cc', borderRadius: 2, yAxisID: 'y1' },
        ],
      },
      options: {
        ..._baseOpts(c),
        plugins: {
          ..._baseOpts(c).plugins,
          legend: { display: true,
            labels: { color: c.ghost, font: { family: "'DM Mono', monospace", size: 10 }, boxWidth: 16 }
          },
          tooltip: { ..._baseOpts(c).plugins.tooltip,
            callbacks: {
              afterBody: (items) => {
                const run = runs[items[0].dataIndex];
                return run.status === 'error' ? ['Status: error'] : [];
              }
            }
          },
        },
        scales: {
          ..._baseOpts(c).scales,
          x: { ..._baseOpts(c).scales.x,
            ticks: { ..._baseOpts(c).scales.x.ticks, maxTicksLimit: 12 }
          },
          y: {
            ..._baseOpts(c).scales.y,
            title: { display: true, text: 'Total scraped', color: c.ghost, font: { family: "'DM Mono', monospace", size: 10 } },
            position: 'left',
            beginAtZero: true,
            suggestedMax: Math.max(...totData) * 1.15 || 100,
            ticks: { ..._baseOpts(c).scales.y.ticks,
              callback: v => Number(v).toLocaleString()
            },
          },
          y1: {
            ..._baseOpts(c).scales.y,
            title: { display: true, text: 'New', color: c.sage, font: { family: "'DM Mono', monospace", size: 10 } },
            position: 'right',
            grid: { display: false },
            beginAtZero: true,
            suggestedMax: Math.max(...newData) * 1.5 || 20,
            ticks: { ..._baseOpts(c).scales.y.ticks,
              callback: v => Number(v).toFixed(0)
            },
          },
        },
      },
    }
  );
}

// ══════════════════════════════════════════════════════════════════
// Filters (reset)
// ══════════════════════════════════════════════════════════════════
function resetFilters() {
  ['f-keyword','f-min','f-max'].forEach(id => document.getElementById(id).value = '');
  document.getElementById('f-nwt').value        = '';
  document.getElementById('f-reviewed').value   = '';
  document.getElementById('f-interested').value = '';
  document.getElementById('f-since').value      = 'all';
  document.getElementById('f-sort').value       = 'newest';
  document.getElementById('f-score').value      = '';
  document.getElementById('f-score-min').value  = '0';
  document.getElementById('f-score-max').value  = '10';
  onScoreSlider();
  loadListings();
}

// ══════════════════════════════════════════════════════════════════
// Utils
// ══════════════════════════════════════════════════════════════════
function esc(str) {
  return String(str ?? '')
    .replace(/&/g,'&amp;').replace(/</g,'&lt;')
    .replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
</script>
<div id="toast-container"></div>

<!-- ═══════════════════════════════════════════
     ANALYTICS PANEL
═══════════════════════════════════════════ -->
<div id="analytics-view">
  <div class="analytics-header">
    <span class="analytics-title">Analytics</span>
    <button class="analytics-close" onclick="toggleAnalytics()">✕ Close</button>
  </div>

  <!-- Summary cards -->
  <div class="an-summary" id="an-summary"></div>

  <!-- Charts row 1: score hist + price hist -->
  <div class="an-row">
    <div class="an-card an-card--half">
      <div class="an-card__label">Score Distribution</div>
      <div class="an-card__sub" id="an-score-sub"></div>
      <div class="an-chart-wrap"><canvas id="chart-score"></canvas></div>
    </div>
    <div class="an-card an-card--half">
      <div class="an-card__label">Price Distribution</div>
      <div class="an-price-toggle" id="an-price-toggles">
        <button class="an-btn active-lognormal" data-method="lognormal">Log-Normal</button>
        <button class="an-btn" data-method="gaussian">Gaussian KDE</button>
        <button class="an-btn" data-method="logKde">Log KDE</button>
        <div class="an-bin-toggle-wrap">
          <span>Histogram bin width:</span>
          <div class="an-bin-toggle">
            <input type="checkbox" id="an-bayes-checkbox">
            <label for="an-bayes-checkbox"></label>
          </div>
        </div>
      </div>
      <div class="an-card__sub" id="an-price-sub"></div>
      <div class="an-chart-wrap"><canvas id="chart-price"></canvas></div>
      <div id="price-hist-tooltip" style="display:none;position:fixed;pointer-events:none;z-index:1000;padding:4px 10px;background:#1a1a2e;color:#c8c8d0;font-family:'DM Mono',monospace;font-size:11px;border-radius:4px;box-shadow:0 2px 8px rgba(0,0,0,0.3);white-space:pre-line;line-height:1.4;"></div>
    </div>
  </div>

  <!-- Charts row 2: cumulative listings + scrape run history -->
  <div class="an-row">
    <div class="an-card an-card--half">
      <div class="an-card__label">Listings Over Time</div>
      <div class="an-card__sub">Cumulative total &amp; daily new</div>
      <div class="an-chart-wrap"><canvas id="chart-growth"></canvas></div>
    </div>
    <div class="an-card an-card--half">
      <div class="an-card__label">Scrape Run History</div>
      <div class="an-card__sub">New &amp; total scraped per run (last 60)</div>
      <div class="an-chart-wrap"><canvas id="chart-runs"></canvas></div>
    </div>
  </div>
</div>

<script src="/viewer/kde.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
</body>
</html>
"""

# ── CLI ────────────────────────────────────────────────────────────────────────

def main():
    init_db()          # ensures base schema + backfill_attempts column
    _ensure_review_columns()  # viewer-specific columns (reviewed, interested, …)

    parser = argparse.ArgumentParser(description="Poshmark Monitor — Viewer")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument("--port", default=5000, type=int, help="Port to bind (default: 5000)")
    args = parser.parse_args()

    print(f"\n  POSH MONITOR  →  http://{args.host}:{args.port}\n")
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()