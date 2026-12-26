"""Two test runs must not share a database (vts-d1k7)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import tests._db as test_db

_ROOT = Path(__file__).resolve().parents[1]
_CLAIM = "import tests._db as db; db.claim_test_database(); print('claimed')"


def _other_run(url: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", _CLAIM], cwd=_ROOT, capture_output=True, text=True,
        env={**os.environ, "VTS_TEST_DATABASE_URL": url}, timeout=60,
    )


def test_a_second_run_on_the_same_database_is_refused():
    test_db.make_test_engine()
    refused = _other_run(test_db.TEST_DATABASE_URL)
    assert "claimed" not in refused.stdout
    assert "another test run is using this database" in refused.stderr


def test_a_run_on_another_database_goes_ahead():
    test_db.make_test_engine()
    url = test_db.TEST_DATABASE_URL + "_of_another_run"
    try:
        assert _other_run(url).stdout.strip() == "claimed"
    finally:
        test_db.lock_path(url).unlink(missing_ok=True)


def test_both_names_of_the_module_share_the_lock():
    import _db

    _db.make_test_engine()
    test_db.make_test_engine()
