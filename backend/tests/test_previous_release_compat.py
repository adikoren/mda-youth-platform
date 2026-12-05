"""Backward compatibility: the PREVIOUS release can still run against the new schema, including Google-only accounts.

Skipped unless MDA_PREVIOUS_BACKEND points at a checkout of the previous release's backend folder, e.g.
    git worktree add <dir> origin/main
    MDA_PREVIOUS_BACKEND=<dir>/backend pytest tests/test_previous_release_compat.py -rs
It runs in a separate process against the isolated test database only."""
import os
import subprocess
import sys

import pytest
from sqlalchemy import text

from app.core.config import get_settings

PREVIOUS = os.environ.get("MDA_PREVIOUS_BACKEND", "")
PROBE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "previous_release_probe.py")
GOOGLE_ONLY = "compat.google.only@x.test"


@pytest.mark.skipif(not PREVIOUS, reason="set MDA_PREVIOUS_BACKEND to the previous release's backend folder")
def test_previous_release_runs_against_the_new_schema(world, db):
    db.execute(text("""INSERT INTO users (id, email, full_name, password_hash, status, created_at)
                       VALUES (gen_random_uuid(), :e, 'Compat Google Only', NULL, 'active', now())"""),
               {"e": GOOGLE_ONLY})
    db.commit()
    env = {**os.environ, "MDA_DATABASE_URL": get_settings().test_database_url}
    out = subprocess.run([sys.executable, PROBE, PREVIOUS], env=env, capture_output=True, text=True, timeout=300)
    checks = dict(line.split("=", 1) for line in out.stdout.splitlines() if line.startswith("CHECK "))
    checks = {k.removeprefix("CHECK ").strip(): v for k, v in checks.items()}
    assert out.returncode == 0, out.stderr[-2000:]
    assert checks.get("password_login") == "200", checks
    assert checks.get("session_me") == "200", checks
    # Google-only account: the previous release answers "wrong password" (no crash, no data change).
    assert checks.get("google_only_login") == "401", checks
    assert checks.get("google_only_forgot") == "200", checks
