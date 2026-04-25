"""
scheduler.py — APScheduler wiring.
Owns the job schedule and calls into main.run_scrape() on each tick.
Kept intentionally thin — business logic stays in main.py.
"""

import logging
import random
import asyncio

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.interval import IntervalTrigger

from config import SCRAPE_INTERVAL_HOURS, JITTER_SECONDS

log = logging.getLogger(__name__)


def start(scrape_fn) -> None:
    """
    Start the blocking scheduler that calls `scrape_fn` every
    SCRAPE_INTERVAL_HOURS hours, plus a random jitter.

    `scrape_fn` must be a regular (non-async) callable; async
    execution is handled inside main.py via asyncio.run().
    """
    scheduler = BlockingScheduler(timezone="UTC")

    scheduler.add_job(
        func=_with_jitter(scrape_fn),
        trigger=IntervalTrigger(hours=SCRAPE_INTERVAL_HOURS),
        id="poshmark_scrape",
        name="Poshmark XXS Men's Shirts Scrape",
        replace_existing=True,
        max_instances=1,            # Never allow overlapping runs
        coalesce=True,              # If a run was missed, fire once on recovery
    )

    log.info(
        "Scheduler started — running every %d hour(s) with %d–%d s jitter",
        SCRAPE_INTERVAL_HOURS,
        JITTER_SECONDS[0],
        JITTER_SECONDS[1],
    )

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log.info("Scheduler stopped by user")


# ── Private helpers ────────────────────────────────────────────────────────────

def _with_jitter(fn):
    """Wrap a callable to sleep for a random jitter before executing."""
    def wrapper():
        delay = random.uniform(*JITTER_SECONDS)
        log.info("Jitter delay: %.1f seconds before next scrape …", delay)
        import time
        time.sleep(delay)
        fn()
    return wrapper
