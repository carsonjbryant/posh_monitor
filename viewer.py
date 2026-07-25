"""
viewer.py — Local Flask review interface for scraped Poshmark listings.

Usage:
    python viewer.py
    python viewer.py --port 5001
    python viewer.py --host 0.0.0.0   # expose on LAN

Then open http://localhost:5000 in your browser.
"""

import argparse
import logging
import sys
from pathlib import Path

from flask import Flask, render_template, send_from_directory

from config import DB_PATH, IMAGE_DIR, DATA_DIR
from settings import get_settings
from storage import init_db
from viewer_shared import _ensure_review_columns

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

# ── Register blueprints ────────────────────────────────────────────────────────

from routes.listings import listings_bp
from routes.analytics import analytics_bp
from routes.posh import posh_bp
from routes.recommender import recommender_bp
from routes.settings import settings_bp

app.register_blueprint(listings_bp)
app.register_blueprint(analytics_bp)
app.register_blueprint(posh_bp)
app.register_blueprint(recommender_bp)
app.register_blueprint(settings_bp)


# ── Index route ────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    cfg = get_settings()
    return render_template("index.html", recommend_threshold=cfg["RECOMMEND_THRESHOLD"])


# ── Static file routes ─────────────────────────────────────────────────────────

@app.route("/images/<path:filename>")
def serve_image(filename):
    return send_from_directory(IMAGE_DIR, filename)


@app.route("/viewer/kde.js")
def serve_kde_js():
    return KDE_JS_PATH.read_text(encoding="utf-8"), 200, {"Content-Type": "application/javascript"}


# ── CLI ────────────────────────────────────────────────────────────────────────

def _warm_bayes_cache():
    """Pre-compute Bayesian Blocks at startup so the first analytics request is fast."""
    import time
    from routes.analytics import _bayes_lock, _bayes_cache
    from viewer_shared import _connect
    from bayesian_blocks import bayesian_blocks_log_transform

    with _connect() as conn:
        prices = [r["price"] for r in conn.execute(
            "SELECT price FROM listings WHERE price IS NOT NULL AND price > 0 ORDER BY price"
        ).fetchall()]

    if prices:
        with _bayes_lock:
            _bayes_cache["bins"] = bayesian_blocks_log_transform(prices)
            _bayes_cache["computed_at"] = time.time()
            print(f"  Bayesian blocks cached ({len(_bayes_cache['bins'])} bins)")


def main():
    init_db()          # ensures base schema + backfill_attempts column
    _ensure_review_columns()  # viewer-specific columns (reviewed, interested, …)
    _warm_bayes_cache()  # frontload Bayesian Blocks computation

    parser = argparse.ArgumentParser(description="Poshmark Monitor — Viewer")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument("--port", default=5000, type=int, help="Port to bind (default: 5000)")
    args = parser.parse_args()

    print(f"\n  POSH MONITOR  →  http://{args.host}:{args.port}\n")
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
