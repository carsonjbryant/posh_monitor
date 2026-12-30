"""
main.py — Entrypoint for the Poshmark Monitor.

Usage:
    python main.py            # Run once immediately, then start the schedule
    python main.py --once     # Run a single scrape and exit
    python main.py --schedule # Start the scheduler only (no immediate run)
"""

import argparse
import asyncio
import logging
import signal
import sys
from datetime import UTC, datetime

import scheduler as sched
import storage
from backfill_images import backfill as run_backfill
from config import DATA_DIR
from parser import parse_listings
from scraper import fetch_search_html
from settings import get_settings

# ── Logging setup ──────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(DATA_DIR / "monitor.log", encoding="utf-8"),
    ],
)
log = logging.getLogger("main")


# ── Signal handling ────────────────────────────────────────────────────────────

def _install_signal_handlers() -> None:
    """Register SIGINT/SIGTERM handlers for clean Ctrl-C shutdown.

    SIGTERM is skipped on Windows — it is not a supported signal there and
    calling signal.signal(SIGTERM) raises OSError.
    """

    def _handle(signum, frame):
        sig_name = signal.Signals(signum).name
        log.info("Received %s — shutting down …", sig_name)
        # Ask the scheduler to shut down cleanly, then exit the main thread.
        sched.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, _handle)
    if sys.platform != "win32":
        signal.signal(signal.SIGTERM, _handle)


# ── Core scrape job ────────────────────────────────────────────────────────────

async def _run_scrape_async() -> None:
    """Single end-to-end scrape: fetch → parse → store."""
    started_at = datetime.now(UTC).isoformat()
    run_id = storage.start_run(started_at)
    log.info("═══ Scrape run #%d started at %s ═══", run_id, started_at)

    try:
        # 1. Fetch rendered HTML via Playwright
        html = await fetch_search_html()
        if html is None:
            log.error("Scrape aborted — no HTML returned from browser")
            storage.finish_run(run_id, _now(), 0, 0, status="error")
            return

        # 2. Parse listing tiles from HTML
        listings = parse_listings(html)
        if not listings:
            log.warning("No listings parsed — page structure may have changed")
            storage.finish_run(run_id, _now(), 0, 0, status="error")
            return

        # 3. Persist new listings (deduplication handled inside storage)
        new_count, total_count = storage.save_listings(listings)

        storage.finish_run(run_id, _now(), new_count, total_count, status="ok")
        log.info(
            "═══ Run #%d complete — %d new / %d total listings ═══",
            run_id, new_count, total_count,
        )

        # 4. Backfill any listings still missing fields (image, title, price, url).
        #    Runs after every scrape, capped to BACKFILL_LIMIT_PER_RUN listings so
        #    it doesn't extend the cycle significantly. Remaining gaps are caught
        #    on the next scheduled run.
        cfg = get_settings()
        log.info("Starting post-scrape backfill (limit=%d) …", cfg["BACKFILL_LIMIT_PER_RUN"])
        try:
            await run_backfill(dry_run=False, limit=cfg["BACKFILL_LIMIT_PER_RUN"])
        except Exception:  # a backfill failure must never kill the scrape cycle
            # exc_info keeps the traceback: a failure reaching here is systemic
            # (browser launch, DB), not a per-listing hiccup.
            log.warning("Backfill encountered an error (non-fatal)", exc_info=True)

    except Exception:
        log.exception("Unexpected error during scrape run #%d", run_id)
        storage.finish_run(run_id, _now(), 0, 0, status="error")


def run_scrape() -> None:
    """Synchronous wrapper used by the scheduler (APScheduler needs non-async)."""
    asyncio.run(_run_scrape_async())


# ── CLI entry ──────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Poshmark XXS Shirt Monitor")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--once",
        action="store_true",
        help="Run a single scrape and exit immediately",
    )
    group.add_argument(
        "--schedule",
        action="store_true",
        help="Start the scheduler without an immediate scrape",
    )
    args = parser.parse_args()

    # Always initialise the DB first
    storage.init_db()

    # Install signal handlers in all modes so Ctrl-C is graceful
    _install_signal_handlers()

    if args.once:
        log.info("Running single scrape (--once mode)")
        run_scrape()

    elif args.schedule:
        log.info("Starting scheduler only (no immediate scrape)")
        sched.start(run_scrape)

    else:
        # Default: run immediately, then hand off to scheduler
        log.info("Running immediate scrape, then starting scheduler …")
        run_scrape()
        sched.start(run_scrape)


def _now() -> str:
    return datetime.now(UTC).isoformat()


if __name__ == "__main__":
    main()