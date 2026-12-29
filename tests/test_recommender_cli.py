"""Regression test for the recommender CLI on a fresh database (PLAN.md 6.2).

Historical bug: `python recommender.py --profile-only` crashed with
"no such column: notes" on a database the viewer had never touched — the
review columns were only guaranteed by viewer startup, but the CLI queried
them directly. storage.init_db() is now the single migration authority and
the CLI entry point calls it.
"""

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_profile_only_on_fresh_db_reports_clean_error(tmp_path):
    """--profile-only on a brand-new DB must report a clean error, not crash.

    Runs the real CLI in a subprocess with the DB and profile-cache paths
    pointed at a temp dir, so the real data/ is never touched.
    """
    db_path = tmp_path / "listings.db"
    profile_path = tmp_path / "taste_profile.json"
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "import storage, recommender\n"
        "storage.DB_PATH = Path(sys.argv[1])\n"
        "recommender.DB_PATH = Path(sys.argv[1])\n"
        "recommender.PROFILE_FILE = Path(sys.argv[2])\n"
        "sys.argv = ['recommender.py', '--profile-only']\n"
        "recommender.main()\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(db_path), str(profile_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "no such column" not in result.stderr
    assert "no saved listings" in result.stdout