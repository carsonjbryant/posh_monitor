"""Regression tests for logging setup robustness.

Guards two findings from the December 2026 full-stack review: a
module-level logging.basicConfig() in backfill_images.py hijacked the
root logger so main.py's handlers never attached (6.1), and debug
artifacts were written relative to the working directory instead of
the data dir (2.4).

Both tests run their checks in a subprocess: pytest itself installs logging
handlers on the root logger, so in-process assertions about root logging
state would be unreliable.
"""

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_importing_app_modules_leaves_root_logging_untouched():
    """6.1: importing the modules main.py imports must not configure the
    root logger — otherwise main.py's own basicConfig silently no-ops and
    data/monitor.log is never written."""
    code = (
        "import logging\n"
        "import storage, scheduler, scraper, parser, backfill_images, settings\n"
        "root = logging.getLogger()\n"
        "print('handlers', len(root.handlers))\n"
        "print('level', root.level)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "handlers 0" in result.stdout
    assert "level 30" in result.stdout  # WARNING — the untouched default


def test_main_help_works_from_a_foreign_cwd(tmp_path):
    """2.4: main.py's log file path must be absolute. Before the fix it was
    cwd-relative ('data/monitor.log'), and FileHandler opens its file
    eagerly at construction — running main.py from a directory without
    data/ crashed at import time, even for --help."""
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "main.py"), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout.lower()