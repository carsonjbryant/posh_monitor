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
import time
from pathlib import Path

from flask import Flask, request, render_template, send_from_directory

from config import DB_PATH, IMAGE_DIR, DATA_DIR
from recommender import _ensure_score_columns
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


@app.before_request
def _log_start():
    request.start_time = time.time()


@app.after_request
def _log_timing(response):
    if request.path.startswith("/api/"):
        elapsed = time.time() - getattr(request, "start_time", time.time())
        logging.info("%s %s -> %d in %.3fs", request.method, request.path, response.status_code, elapsed)
    return response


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
    """Lazy-warm: compute Bayesian Blocks only if cache is empty.

    Bayesian Blocks is expensive (~3s on 1500 listings). Skip at startup
    so the viewer starts instantly; compute on first analytics request instead.
    """
    # No-op — computation is now triggered lazily by /api/analytics
    pass


def _ensure_schema() -> None:
    """Create/upgrade the DB schema so every viewer endpoint can query it.

    Extracted as its own function so tests can exercise the exact startup
    sequence that main() runs.
    """
    init_db()                  # base schema + backfill_attempts column
    _ensure_review_columns()   # viewer-specific columns (reviewed, interested, …)
    _ensure_score_columns()    # recommender columns (score, score_reason)


def main():
    _ensure_schema()
    # Note: _warm_bayes_cache() is now a no-op (lazy computation on first request)

    parser = argparse.ArgumentParser(description="Poshmark Monitor — Viewer")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument("--port", default=5000, type=int, help="Port to bind (default: 5000)")
    args = parser.parse_args()

    print(f"\n  POSH MONITOR  ->  http://{args.host}:{args.port}\n")
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
