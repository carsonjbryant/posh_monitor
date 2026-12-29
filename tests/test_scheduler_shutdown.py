"""Regression tests for scheduler shutdown idempotency (Phase 1.3).

Historical bug: every Ctrl-C ended in a SchedulerNotRunningError traceback —
the signal handler stopped the scheduler, then sys.exit(0)'s SystemExit was
caught by start()'s sleep loop which shut it down a second time; and stop()
on a never-started scheduler (Ctrl-C during --once) raised the same error.
stop() is now guarded by .running and both exit paths route through it.
"""

import sys
from pathlib import Path

import pytest
from apscheduler.schedulers.background import BackgroundScheduler

sys.path.insert(0, str(Path(__file__).parent.parent))

import scheduler


@pytest.fixture()
def isolated_scheduler(monkeypatch):
    """Replace the module-level scheduler with a fresh one per test."""
    fresh = BackgroundScheduler(timezone="UTC")
    monkeypatch.setattr(scheduler, "_scheduler", fresh)
    return fresh


def test_stop_before_start_is_noop(isolated_scheduler):
    scheduler.stop()  # must not raise SchedulerNotRunningError


def test_stop_shuts_down_running_scheduler(isolated_scheduler):
    isolated_scheduler.start()
    scheduler.stop()
    assert not isolated_scheduler.running


def test_double_stop_is_noop(isolated_scheduler):
    """Signal handler stop + start()'s exit-path stop must not double-shutdown."""
    isolated_scheduler.start()
    scheduler.stop()
    scheduler.stop()  # second call must not raise


def test_sigint_during_run_exits_cleanly(isolated_scheduler, monkeypatch):
    """Drive start()'s real exit sequence without real console signals.

    Simulates the proven failure path: while start()'s sleep loop is blocked,
    the signal handler calls stop() (shutdown #1) and then sys.exit(0), whose
    SystemExit lands inside the sleep loop. start()'s except clause calls
    stop() again (shutdown #2) — historically this raised
    SchedulerNotRunningError; with the .running guard it must be a no-op and
    start() must simply return.
    """

    class _FakeTime:
        def __init__(self):
            self._n = 0

        def sleep(self, seconds):
            self._n += 1
            if self._n >= 2:
                scheduler.stop()        # handler's stop() — shutdown #1
                raise SystemExit(0)     # handler's sys.exit(0) landing in sleep
            # first iteration: let the loop continue

    monkeypatch.setattr(scheduler, "time", _FakeTime())
    scheduler.start(lambda: None)  # must return cleanly, not raise
    # And a third stop() (e.g. a later handler invocation) is still safe:
    scheduler.stop()