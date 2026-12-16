"""A task is ONE RUN of a recording (vts-6ybt).

A recording is what we have; a task is what we did to it. A recording may be
processed many times over its life, so every task carries the recording it is
a run of (`tasks.recording_id`), and deleting the recording deletes its runs.
`recordings.source_task_id` keeps meaning "the run whose results are current".
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests._db import TEST_DATABASE_URL, ensure_pgvector, make_test_engine
from vts.db.base import Base
from vts.db.models import Recording, Step, Task, TaskStatus, User
from vts.db.repo import Repo

_USER = uuid.UUID("00000000-0000-0000-0000-0000000003a1")
_OTHER = uuid.UUID("00000000-0000-0000-0000-0000000003a2")


@pytest.fixture
async def factory():
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    f = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with f() as s:
        s.add_all([User(id=_USER, username="run-owner"), User(id=_OTHER, username="other")])
        await s.commit()
    yield f
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _first_run(repo: Repo, tmp_path: Path, name: str = "a") -> Task:
    return await repo.create_task(
        user_id=_USER, source_url=f"https://example.com/{name}.mp4",
        options={"language": "ru"}, artifact_dir=str(tmp_path / name),
        source_title=f"Talk {name}",
    )


async def test_create_task_links_its_recording(factory, tmp_path):
    async with factory() as s:
        task = await _first_run(Repo(s), tmp_path)
        await s.commit()

    async with factory() as s:
        rows = (await s.execute(select(Recording.id, Recording.source_task_id))).all()
        assert len(rows) == 1
        recording_id, source_task_id = rows[0]
        assert source_task_id == task.id
        assert await s.scalar(select(Task.recording_id).where(Task.id == task.id)) == recording_id


async def test_second_run_of_a_recording_reuses_it(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        first = await _first_run(repo, tmp_path)
        recording = await repo.recording_for_task(first.id)
        assert recording is not None
        title = recording.title
        assert title == "Talk a"
        # The first run is older than the second, without relying on the clock.
        first.created_at = datetime.now(timezone.utc) - timedelta(hours=1)
        first.status = TaskStatus.completed
        await s.commit()

        second = await repo.create_task_for_recording(recording, {"language": "de"}, user_id=recording.user_id)
        await s.commit()
        # A new run is an order, not a result: the current results are still
        # the first run's until the second one produces its own.
        assert await s.scalar(
            select(Recording.source_task_id).where(Recording.id == recording.id)
        ) == first.id

        await repo.upsert_recording_for_task(second)
        await s.commit()

    async with factory() as s:
        repo = Repo(s)
        recordings = (await s.scalars(select(Recording))).all()
        assert [r.id for r in recordings] == [recording.id]
        assert recordings[0].source_task_id == second.id
        assert recordings[0].title == title
        assert recordings[0].artifact_dir == str(tmp_path / "a")

        row = (await s.execute(
            select(Task.recording_id, Task.user_id, Task.source_url, Task.source_title,
                   Task.artifact_dir, Task.options, Task.status)
            .where(Task.id == second.id)
        )).one()
        assert row.recording_id == recording.id
        assert row.user_id == _USER
        assert row.source_url == "https://example.com/a.mp4"
        assert row.source_title == "Talk a"
        assert row.artifact_dir == str(tmp_path / "a")
        assert row.options == {"language": "de"}
        assert row.status.value == "queued"

        runs = await repo.tasks_for_recording(_USER, recording.id)
        assert [t.id for t in runs] == [second.id, first.id]
        latest = await repo.latest_task_for_recording(_USER, recording.id)
        assert latest is not None and latest.id == second.id

        # Another user's id sees none of it.
        assert await repo.tasks_for_recording(_OTHER, recording.id) == []
        assert await repo.latest_task_for_recording(_OTHER, recording.id) is None
        assert await repo.tasks_for_recording(_USER, uuid.uuid4()) == []


async def test_upsert_heals_a_legacy_task_without_recording_id(factory, tmp_path):
    """A task from before the link finds its recording through source_task_id
    and is linked to it; one whose recording is gone gets a new one and is
    linked to that."""
    async with factory() as s:
        repo = Repo(s)
        linked = await _first_run(repo, tmp_path, "a")
        orphan = await _first_run(repo, tmp_path, "b")
        kept = await repo.recording_for_task(linked.id)
        await s.execute(
            text("UPDATE tasks SET recording_id = NULL WHERE id IN (:a, :b)"),
            {"a": linked.id, "b": orphan.id},
        )
        await s.execute(delete(Recording).where(Recording.source_task_id == orphan.id))
        await s.commit()

    async with factory() as s:
        repo = Repo(s)
        linked = await s.get(Task, linked.id)
        orphan = await s.get(Task, orphan.id)
        assert linked.recording_id is None and orphan.recording_id is None
        found = await repo.upsert_recording_for_task(linked)
        created = await repo.upsert_recording_for_task(orphan)
        await s.commit()
        assert found.id == kept.id
        assert created.id != kept.id

    async with factory() as s:
        links = dict((await s.execute(select(Task.id, Task.recording_id))).all())
        assert links == {linked.id: kept.id, orphan.id: created.id}
        assert await s.scalar(select(text("count(*)")).select_from(Recording)) == 2


async def test_deleting_a_recording_deletes_its_runs(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        first = await _first_run(repo, tmp_path, "a")
        recording = await repo.recording_for_task(first.id)
        first.status = TaskStatus.completed
        second = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
        s.add(Step(task_id=second.id, name="transcribe"))
        other = await _first_run(repo, tmp_path, "b")
        await s.commit()

        await s.execute(delete(Recording).where(Recording.id == recording.id))
        await s.commit()

    async with factory() as s:
        assert (await s.scalars(select(Task.id))).all() == [other.id]
        assert (await s.scalars(select(Step.id))).all() == []
        assert (await s.scalars(select(Recording.source_task_id))).all() == [other.id]


# ---------------------------------------------------------------------------
# Migration 0039: the column, its backfill, its index and cascade
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
BEFORE = "0038_match_decisions_recording"
HEAD = "0039_tasks_recording"
MIG_USER = uuid.UUID("00000000-0000-0000-0000-0000000003a9")


def _alembic_config() -> Config:
    # No ini file: its fileConfig() would reset logging for later tests.
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    return cfg


def _sql(statements: list[tuple[str, dict]]) -> list:
    async def go():
        engine = make_test_engine()
        try:
            async with engine.begin() as conn:
                result = None
                for stmt, params in statements:
                    result = await conn.execute(text(stmt), params)
                return [dict(r) for r in result.mappings().all()] if result.returns_rows else []
        finally:
            await engine.dispose()
    return asyncio.run(go())


def _reset_schema() -> None:
    async def go():
        engine = make_test_engine()
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                left = await conn.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
                ))
                for (name,) in left.all():
                    await conn.execute(text(f'DROP TABLE IF EXISTS "{name}" CASCADE'))
        finally:
            await engine.dispose()
    asyncio.run(go())


@pytest.fixture
def chain(monkeypatch):
    monkeypatch.setenv("VTS_DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("VTS_ENVIRONMENT", "dev")
    monkeypatch.delenv("VTS_ALLOW_PROD_MIGRATIONS", raising=False)
    _reset_schema()
    yield _alembic_config()
    _reset_schema()


def _task_columns() -> set[str]:
    rows = _sql([(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'tasks'", {},
    )])
    return {r["column_name"] for r in rows}


def _links() -> dict:
    rows = _sql([("SELECT id, recording_id FROM tasks", {})])
    return {r["id"]: r["recording_id"] for r in rows}


def test_backfill_links_each_task_to_its_recording(chain):
    cfg = chain
    command.upgrade(cfg, BEFORE)
    ids = {k: uuid.uuid4() for k in (
        "task", "rec", "bare_task", "other_task", "other_rec", "detached_rec",
    )}
    task = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
        "created_at, updated_at) VALUES (:id, :u, 'https://example.com/x', "
        "'completed', :d, CAST('{}' AS json), now(), now())"
    )
    recording = (
        "INSERT INTO recordings (id, user_id, source_task_id, artifact_dir, created_at, "
        "updated_at) VALUES (:id, :u, :t, :d, now(), now())"
    )
    _sql([
        ("INSERT INTO users (id, username, created_at) VALUES (:id, 'mig', now())", {"id": MIG_USER}),
        (task, {"id": ids["task"], "u": MIG_USER, "d": "/a"}),
        (recording, {"id": ids["rec"], "u": MIG_USER, "t": ids["task"], "d": "/a"}),
        (task, {"id": ids["other_task"], "u": MIG_USER, "d": "/c"}),
        (recording, {"id": ids["other_rec"], "u": MIG_USER, "t": ids["other_task"], "d": "/c"}),
        # A legacy task that never had a recording.
        (task, {"id": ids["bare_task"], "u": MIG_USER, "d": "/b"}),
        # A recording whose task was deleted: no run to link.
        (recording, {"id": ids["detached_rec"], "u": MIG_USER, "t": None, "d": "/d"}),
    ])

    command.upgrade(cfg, HEAD)
    assert _links() == {
        ids["task"]: ids["rec"],
        ids["other_task"]: ids["other_rec"],
        ids["bare_task"]: None,
    }
    fk = _sql([(
        "SELECT rc.delete_rule FROM information_schema.referential_constraints rc "
        "JOIN information_schema.key_column_usage k ON k.constraint_name = rc.constraint_name "
        "WHERE k.table_name = 'tasks' AND k.column_name = 'recording_id'", {},
    )])
    assert [r["delete_rule"] for r in fk] == ["CASCADE"]
    index = _sql([(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'tasks' "
        "AND indexname = 'ix_tasks_recording'", {},
    )])
    assert len(index) == 1 and "(recording_id, created_at)" in index[0]["indexdef"]

    # Down: the column goes, the rows stay.
    command.downgrade(cfg, BEFORE)
    assert "recording_id" not in _task_columns()
    assert _sql([("SELECT count(*) AS n FROM tasks", {})])[0]["n"] == 3
    assert _sql([("SELECT count(*) AS n FROM recordings", {})])[0]["n"] == 3

    # Up again over the same rows.
    command.upgrade(cfg, HEAD)
    assert _links() == {
        ids["task"]: ids["rec"],
        ids["other_task"]: ids["other_rec"],
        ids["bare_task"]: None,
    }
    # The recording going takes its run with it, and only its run.
    _sql([("DELETE FROM recordings WHERE id = :id", {"id": ids["rec"]})])
    assert set(_links()) == {ids["other_task"], ids["bare_task"]}


async def test_deleting_a_task_with_its_recording_deletes_cleanly(factory, tmp_path):
    """A first run that left nothing takes its empty recording with it. The
    recording's cascade already takes the task, so the helper must not then
    ask the ORM to delete a row that is gone (SQLAlchemy warns "expected to
    delete 1 row(s); 0 were matched")."""
    import warnings

    from sqlalchemy.exc import SAWarning

    from vts.api._helpers.recordings import delete_task

    async with factory() as s:
        repo = Repo(s)
        task = await _first_run(repo, tmp_path, "a")
        s.add(Step(task_id=task.id, name="transcribe"))
        other = await _first_run(repo, tmp_path, "b")
        await s.commit()

    async with factory() as s:
        live = await s.get(Task, task.id)
        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            await delete_task(s, live)
            await s.commit()

    async with factory() as s:
        assert (await s.scalars(select(Task.id))).all() == [other.id]
        assert (await s.scalars(select(Recording.source_task_id))).all() == [other.id]
        assert (await s.scalars(select(Step.id))).all() == []
