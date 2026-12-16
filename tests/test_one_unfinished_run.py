"""At most one unfinished run per recording, enforced by the database (vts-6ybt).

An unfinished run is queued, running, waiting, paused, awaiting_input or failed
(`PROCESSING_STATUSES`). Two of them for one recording would race on the same
artifact directory, so the partial unique index makes the second insert fail.
"""
from __future__ import annotations

import importlib.util
import re
import uuid
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy.exc import IntegrityError

from tests._db import TEST_DATABASE_URL
from tests.conftest import _TEST_USER_ID
from tests.test_migration_0036_chain import _alembic_config, _reset_schema, _sql

USER = uuid.UUID(_TEST_USER_ID)
INDEX = "uq_tasks_one_unfinished_run"
MIGRATION = Path(__file__).resolve().parent.parent / "alembic" / "versions" / "0045_one_unfinished_run.py"


async def _recording_with_run(factory):
    from vts.db.repo import Repo

    async with factory() as session:
        repo = Repo(session)
        first = await repo.create_task(USER, "file://a.m4a", {}, "/a")
        rec = await repo.recording_for_task(first.id)
        first.recording_id = rec.id
        await session.commit()
        return rec.id, first.id


async def _add_run(factory, rec_id, status):
    from vts.db.models import Recording, Task

    async with factory() as session:
        rec = await session.get(Recording, rec_id)
        session.add(Task(
            id=uuid.uuid4(), user_id=USER, source_url="file://a.m4a", options={},
            artifact_dir=rec.artifact_dir, status=status, recording_id=rec_id,
        ))
        await session.commit()


@pytest.mark.asyncio
async def test_second_unfinished_run_is_refused_by_the_database(authed_app):
    from vts.db.models import TaskStatus

    _app, factory = authed_app
    rec_id, _first = await _recording_with_run(factory)  # first run is queued
    with pytest.raises(IntegrityError) as err:
        await _add_run(factory, rec_id, TaskStatus.queued)
    assert INDEX in str(err.value)


@pytest.mark.asyncio
async def test_finished_runs_do_not_count(authed_app):
    from vts.db.models import Task, TaskStatus
    from sqlalchemy import select

    _app, factory = authed_app
    rec_id, first = await _recording_with_run(factory)
    async with factory() as session:
        (await session.get(Task, first)).status = TaskStatus.completed
        await session.commit()
    await _add_run(factory, rec_id, TaskStatus.canceled)
    await _add_run(factory, rec_id, TaskStatus.archived)
    await _add_run(factory, rec_id, TaskStatus.queued)
    async with factory() as session:
        rows = (await session.execute(select(Task.status).where(Task.recording_id == rec_id))).scalars().all()
    assert sorted(rows) == ["archived", "canceled", "completed", "queued"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [
    "queued", "running", "waiting", "paused", "awaiting_input", "failed",
])
async def test_every_unfinished_status_blocks_a_second_run(authed_app, status):
    from vts.db.models import Task, TaskStatus

    _app, factory = authed_app
    rec_id, first = await _recording_with_run(factory)
    async with factory() as session:
        (await session.get(Task, first)).status = TaskStatus(status)
        await session.commit()
    with pytest.raises(IntegrityError):
        await _add_run(factory, rec_id, TaskStatus.queued)


@pytest.mark.asyncio
async def test_runs_without_a_recording_are_not_constrained(authed_app):
    from vts.db.repo import Repo

    _app, factory = authed_app
    async with factory() as session:
        repo = Repo(session)
        a = await repo.create_task(USER, "file://a", {}, "/a")
        b = await repo.create_task(USER, "file://b", {}, "/b")
        a.recording_id = None
        b.recording_id = None
        await session.commit()


def _migration_module():
    spec = importlib.util.spec_from_file_location("mig0045", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_index_status_list_matches_processing_statuses():
    """Migrations are frozen, so the list is written out there; this keeps it
    equal to the statuses the Processing tab lists, in the migration and in the
    model."""
    from vts.db.models import Task
    from vts.services.task_status import PROCESSING_STATUSES

    expected = {s.value for s in PROCESSING_STATUSES}
    assert expected == {"queued", "running", "waiting", "paused", "awaiting_input", "failed"}
    assert set(_migration_module().UNFINISHED_STATUSES) == expected
    index = next(i for i in Task.__table__.indexes if i.name == INDEX)
    assert index.unique
    where = str(index.dialect_options["postgresql"]["where"])
    assert set(re.findall(r"'(\w+)'", where)) == expected


def _setup(monkeypatch):
    monkeypatch.setenv("VTS_DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("VTS_ENVIRONMENT", "dev")
    monkeypatch.delenv("VTS_ALLOW_PROD_MIGRATIONS", raising=False)
    _reset_schema()
    return _alembic_config()


def test_upgrade_downgrade_0045(monkeypatch):
    cfg = _setup(monkeypatch)
    query = (
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'tasks' "
        f"AND indexname = '{INDEX}'"
    )
    try:
        command.upgrade(cfg, "head")
        rows = _sql([(query, {})])
        assert len(rows) == 1
        d = rows[0]["indexdef"]
        assert d.startswith(f"CREATE UNIQUE INDEX {INDEX} ON public.tasks USING btree (recording_id) WHERE")
        for s in ("queued", "running", "waiting", "paused", "awaiting_input", "failed"):
            assert f"'{s}'" in d
        assert "'completed'" not in d
        command.downgrade(cfg, "0044_voice_samples_recording")
        assert _sql([(query, {})]) == []
    finally:
        _reset_schema()


def test_upgrade_refuses_duplicates_and_keeps_the_data(monkeypatch):
    cfg = _setup(monkeypatch)
    rec_dup, rec_ok = uuid.uuid4(), uuid.uuid4()
    t1, t2, t3, t4 = (uuid.uuid4() for _ in range(4))
    task_sql = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, recording_id, "
        "created_at, updated_at) VALUES (:t, :u, 'x', :s, '/a', '{}', :r, now(), now())"
    )
    try:
        command.upgrade(cfg, "0044_voice_samples_recording")
        _sql([
            ("INSERT INTO users (id, username, created_at) VALUES (:u, 'dup', now())", {"u": USER}),
            ("INSERT INTO recordings (id, user_id, artifact_dir, created_at, updated_at) "
             "VALUES (:r, :u, '/a', now(), now())", {"r": rec_dup, "u": USER}),
            ("INSERT INTO recordings (id, user_id, artifact_dir, created_at, updated_at) "
             "VALUES (:r, :u, '/b', now(), now())", {"r": rec_ok, "u": USER}),
            (task_sql, {"t": t1, "u": USER, "s": "queued", "r": rec_dup}),
            (task_sql, {"t": t2, "u": USER, "s": "failed", "r": rec_dup}),
            (task_sql, {"t": t3, "u": USER, "s": "completed", "r": rec_ok}),
            (task_sql, {"t": t4, "u": USER, "s": "queued", "r": rec_ok}),
        ])
        with pytest.raises(Exception) as err:
            command.upgrade(cfg, "head")
        msg = str(err.value)
        assert str(rec_dup) in msg
        assert str(rec_ok) not in msg
        assert "unfinished" in msg
        # Nothing was changed: still at 0044, all four runs intact, no index.
        assert [r["version_num"] for r in _sql([("SELECT version_num FROM alembic_version", {})])] == [
            "0044_voice_samples_recording"
        ]
        assert _sql([("SELECT count(*) AS n FROM tasks", {})])[0]["n"] == 4
        assert _sql([(f"SELECT 1 FROM pg_indexes WHERE indexname = '{INDEX}'", {})]) == []
    finally:
        _reset_schema()
