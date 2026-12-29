"""
scheduler.py — APScheduler wiring.
Owns the job schedule and calls into main.run_scrape() on each tick.
Kept intentionally thin — business logic stays in main.py.
"""

import logging
import random
import time

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from settings import get_settings

log = logging.getLogger(__name__)

# Module-level instance so stop() can reach it from main.py's signal handler
_scheduler = BackgroundScheduler(timezone="UTC")


def start(scrape_fn) -> None:
    """
    Start the scheduler in a background thread, then keep the main thread
    alive in a short sleep loop. The sleep loop is reliably interrupted by
    Ctrl-C on Windows (unlike BlockingScheduler's threading.Event.wait()).

    `scrape_fn` must be a regular (non-async) callable; async
    execution is handled inside main.py via asyncio.run().
    """
    cfg = get_settings()
    interval = cfg["SCRAPE_INTERVAL_HOURS"]
    jitter = cfg["JITTER_SECONDS"]

    _scheduler.add_job(
        func=_with_jitter(scrape_fn, jitter),
        trigger=IntervalTrigger(hours=interval),
        id="poshmark_scrape",
        name="Poshmark XXS Men's Shirts Scrape",
        replace_existing=True,
        max_instances=1,            # Never allow overlapping runs
        coalesce=True,              # If a run was missed, fire once on recovery
    )

    log.info(
        "Scheduler started — running every %s hour(s) with %s–%s s jitter. "
        "Press Ctrl-C to stop.",
        interval,
        jitter[0],
        jitter[1],
    )

    _scheduler.start()

    try:
        while True:
            time.sleep(1)           # short sleep — interrupted by Ctrl-C on Windows
    except (KeyboardInterrupt, SystemExit):
        log.info("Scheduler stopped by user")
        stop()


def stop() -> None:
    """Idempotent teardown. Safe to call from main.py's signal handler and
    from start()'s exit path — including when the scheduler never started
    or was already shut down (APScheduler raises SchedulerNotRunningError
    in both of those cases)."""
    if _scheduler.running:
        _scheduler.shutdown(wait=False)


# ── Private helpers ────────────────────────────────────────────────────────────

def _with_jitter(fn, jitter_range):
    """Wrap a callable to sleep for a random jitter before executing."""
    def wrapper():
        delay = random.uniform(*jitter_range)
        log.info("Jitter delay: %.1f seconds before next scrape …", delay)
        time.sleep(delay)
        fn()
    return wrapper