"""Shared test database (real Postgres) helpers.

Tests run against a real Postgres instance — production uses Postgres+asyncpg,
and SQLite was only ever a test shortcut. The URL comes from
VTS_TEST_DATABASE_URL (set by CI runners); the default targets a local dev
Postgres. Unlike SQLite :memory:, Postgres does not give per-test isolation
for free, so fixtures drop+recreate the schema around each test.
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.schema import DropConstraint

TEST_DATABASE_URL = os.environ.get(
    "VTS_TEST_DATABASE_URL",
    "postgresql+asyncpg://vts:vts@localhost:5432/vts_test",
)


def lock_path(url: str) -> Path:
    name = hashlib.sha256(url.encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"vts-test-db-{name}.lock"


_held_lock = None


def claim_test_database() -> None:
    """End this run if another one on this machine uses the same database.

    Fixtures drop and recreate the schema, so two runs on one database break
    each other: the failures look like regressions, and a pass proves nothing
    (vts-d1k7). The lock goes with the process. `lockf`, not `flock`: this file
    is imported under two names, and a process does not block itself with it.
    """
    global _held_lock
    if _held_lock is not None:
        return
    # Not closed on success: closing it would give the lock back.
    handle = open(lock_path(TEST_DATABASE_URL), "a")  # noqa: SIM115
    try:
        fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        pytest.exit(
            "another test run is using this database; give this one its own "
            "with VTS_TEST_DATABASE_URL, or wait for the other to end",
            returncode=3,
        )
    _held_lock = handle


def make_test_engine():
    """Create an async engine pointed at the test Postgres URL."""
    claim_test_database()
    return create_async_engine(TEST_DATABASE_URL, echo=False)


async def ensure_pgvector(engine) -> None:
    """Verify the vector extension is present before create_all — Vector columns
    need it, and tests build the schema with create_all rather than migrations.

    This checks instead of creating. The test role is deliberately not a
    superuser (matching production), so it *cannot* create the extension; the
    test database provisions it as superuser at init time. Creating it here was
    what let the pgvector privilege bug pass locally and in CI while being
    impossible in prod (vts-e1p).
    """
    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        )
        if result.first() is None:
            raise RuntimeError(
                "The 'vector' extension is missing from the test database.\n"
                "It must be created by a superuser before running tests:\n"
                "  psql -U postgres -d vts_test -c 'CREATE EXTENSION vector'\n"
                "docker-compose provisions this automatically via "
                "scripts/pg-init-app-role.sh."
            )


# The two constraints of the tasks <-> recordings cycle, by their Postgres names.
_CYCLE_CONSTRAINTS = frozenset({"tasks_recording_id_fkey", "recordings_source_task_id_fkey"})


@compiles(DropConstraint, "postgresql")
def _drop_constraint_if_exists(element, compiler, **kw):
    """Only the two cycle constraints get IF EXISTS; any other DROP CONSTRAINT
    stays strict.

    `metadata.drop_all` drops the constraints of a foreign-key cycle
    (`tasks.recording_id` <-> `recordings.source_task_id`) with ALTER before
    the tables. A schema an alembic test left at an older revision, or one a
    previous run built from older models, does not have them yet, and a plain
    DROP CONSTRAINT would fail the next fixture. Tests only: production never
    drops its schema.
    """
    if element.element.name in _CYCLE_CONSTRAINTS:
        element.if_exists = True
    return compiler.visit_drop_constraint(element, **kw)
