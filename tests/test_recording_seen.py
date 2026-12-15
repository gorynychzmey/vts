"""A recording is New until its owner opens it (vts-6ybt).

`recordings.seen_at` is NULL until the owner opens the recording; the library's
"Only new" filter and its count read it server-side. Opening under admin
impersonation must not mark anything: the owner has not seen it.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text

from tests._db import TEST_DATABASE_URL, make_test_engine
from tests.conftest import _TEST_USER_ID
from vts.db.base import Base
from vts.db.models import Recording, RecordingState, utcnow
from vts.db.repo import RecordingFilters, Repo

_OWNER = uuid.UUID(_TEST_USER_ID)


async def _recording(factory, *, user_id=_OWNER, state=RecordingState.complete,
                     listed=True, seen_at=None) -> uuid.UUID:
    async with factory() as session:
        rec = Recording(
            user_id=user_id, artifact_dir=f"/a/{uuid.uuid4()}", state=state,
            listed_at=utcnow() if listed else None, seen_at=seen_at,
        )
        session.add(rec)
        await session.commit()
        return rec.id


async def _seen_at(factory, rid):
    async with factory() as session:
        return await session.scalar(select(Recording.seen_at).where(Recording.id == rid))


async def test_opening_marks_seen_once(authed_app, client):
    _app, factory = authed_app
    rid = await _recording(factory)
    first = await client.post(f"/api/recordings/{rid}/seen")
    assert first.status_code == 200
    stamp = first.json()["seen_at"]
    assert stamp is not None
    second = await client.post(f"/api/recordings/{rid}/seen")
    assert second.json() == {"seen_at": stamp}
    assert (await _seen_at(factory, rid)) is not None
    got = await client.get(f"/api/recordings/{rid}")
    assert got.json()["seen_at"] == stamp


async def test_as_user_does_not_mark_seen(authed_app, client):
    from vts.services.auth import AuthenticatedUser, require_user

    app, factory = authed_app
    rid = await _recording(factory)

    async def _admin_acting_as_owner() -> AuthenticatedUser:
        return AuthenticatedUser(
            id=_TEST_USER_ID, username="tester", requested_by="admin@example.com",
            is_admin=True, acting_as="tester",
        )

    app.dependency_overrides[require_user] = _admin_acting_as_owner
    r = await client.post(f"/api/recordings/{rid}/seen?as_user=tester")
    assert r.status_code == 200
    assert r.json() == {"seen_at": None}
    assert (await _seen_at(factory, rid)) is None


async def test_processing_recording_is_not_marked_seen(authed_app, client):
    _app, factory = authed_app
    rid = await _recording(factory, state=RecordingState.processing, listed=False)
    r = await client.post(f"/api/recordings/{rid}/seen")
    assert r.status_code == 200
    assert r.json() == {"seen_at": None}
    assert (await _seen_at(factory, rid)) is None


async def test_seen_of_another_users_recording_is_404(authed_app, client):
    from vts.db.models import User

    _app, factory = authed_app
    other = uuid.UUID("00000000-0000-0000-0000-0000000000b2")
    async with factory() as session:
        session.add(User(id=other, username="other"))
        await session.commit()
    rid = await _recording(factory, user_id=other)
    # The route exists: the owner's own recording answers 200.
    own = await _recording(factory)
    assert (await client.post(f"/api/recordings/{own}/seen")).status_code == 200
    r = await client.post(f"/api/recordings/{rid}/seen")
    assert r.status_code == 404
    # The handler's own answer, not the router's "Not Found" for a missing route.
    assert r.json() == {"detail": "Recording not found"}
    assert (await _seen_at(factory, rid)) is None


async def test_only_new_filter_lists_and_counts_unseen(authed_app, client):
    _app, factory = authed_app
    a = await _recording(factory)
    b = await _recording(factory)
    c = await _recording(factory, seen_at=utcnow())
    r = await client.get("/api/recordings?only_new=true")
    body = r.json()
    assert {i["id"] for i in body["items"]} == {str(a), str(b)}
    assert len(body["items"]) == 2
    assert body["total"] == 2
    everything = (await client.get("/api/recordings")).json()
    assert everything["total"] == 3
    assert str(c) in {i["id"] for i in everything["items"]}


async def test_only_new_filter_in_repo(authed_app):
    _app, factory = authed_app
    await _recording(factory)
    await _recording(factory, seen_at=utcnow())
    async with factory() as session:
        repo = Repo(session)
        f = RecordingFilters(only_new=True)
        assert len(await repo.list_recordings(_OWNER, filters=f)) == 1
        assert await repo.count_recordings(_OWNER, filters=f) == 1


async def test_mark_recording_new_clears_seen_at(authed_app):
    _app, factory = authed_app
    rid = await _recording(factory, seen_at=utcnow())
    async with factory() as session:
        repo = Repo(session)
        rec = await session.get(Recording, rid)
        repo.mark_recording_new(rec)
        await session.commit()
    assert (await _seen_at(factory, rid)) is None


# ---------------------------------------------------------------------------
# Migration 0042
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
BEFORE = "0041_recordings_options"
HEAD = "0042_recordings_seen_at"
MIG_USER = uuid.UUID("00000000-0000-0000-0000-0000000003d1")
T0 = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
T1 = datetime(2026, 1, 2, 11, tzinfo=timezone.utc)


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
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    yield cfg
    _reset_schema()


def _rows() -> dict:
    return {
        r["id"]: r for r in _sql([("SELECT id, listed_at, seen_at FROM recordings", {})])
    }


def test_migration_backfills_listing_and_seen(chain):
    cfg = chain
    command.upgrade(cfg, BEFORE)
    ids = {k: uuid.uuid4() for k in (
        "listed", "processing", "download_only", "failed", "listed_t", "dl_t", "failed_t",
    )}
    recording = (
        "INSERT INTO recordings (id, user_id, source_task_id, artifact_dir, state, "
        "listed_at, created_at, updated_at) "
        "VALUES (:id, :u, NULL, '/a', :s, :l, :c, :up)"
    )
    task = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
        "recording_id, created_at, updated_at) VALUES (:id, :u, 'https://example.com/x', "
        ":st, '/a', CAST('{}' AS json), :r, now(), now())"
    )
    _sql([
        ("INSERT INTO users (id, username, created_at) VALUES (:id, 'mig', now())", {"id": MIG_USER}),
        (recording, {"id": ids["listed"], "u": MIG_USER, "s": "complete", "l": T1, "c": T0, "up": T0}),
        (recording, {"id": ids["processing"], "u": MIG_USER, "s": "processing", "l": None, "c": T0, "up": T0}),
        (recording, {"id": ids["download_only"], "u": MIG_USER, "s": "processing", "l": None, "c": T0, "up": T1}),
        (recording, {"id": ids["failed"], "u": MIG_USER, "s": "processing", "l": None, "c": T0, "up": T1}),
        (task, {"id": ids["dl_t"], "u": MIG_USER, "st": "completed", "r": ids["download_only"]}),
        (task, {"id": ids["failed_t"], "u": MIG_USER, "st": "failed", "r": ids["failed"]}),
        ("UPDATE recordings SET source_task_id = :t WHERE id = :id",
         {"t": ids["dl_t"], "id": ids["download_only"]}),
        ("UPDATE recordings SET source_task_id = :t WHERE id = :id",
         {"t": ids["failed_t"], "id": ids["failed"]}),
    ])

    command.upgrade(cfg, HEAD)
    rows = _rows()
    assert rows[ids["listed"]]["listed_at"] == T1
    assert rows[ids["listed"]]["seen_at"] == T1
    assert rows[ids["processing"]]["listed_at"] is None
    assert rows[ids["processing"]]["seen_at"] is None
    # Listed from updated_at; seen at the same moment, so it does not arrive as New.
    assert rows[ids["download_only"]]["listed_at"] == T1
    assert rows[ids["download_only"]]["seen_at"] == T1
    assert rows[ids["failed"]]["listed_at"] is None
    assert rows[ids["failed"]]["seen_at"] is None

    # Downgrade drops only seen_at: a recording the migration listed stays listed.
    command.downgrade(cfg, BEFORE)
    cols = {c["column_name"] for c in _sql([(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'recordings'", {},
    )])}
    assert "seen_at" not in cols
    after = {r["id"]: r["listed_at"] for r in _sql([("SELECT id, listed_at FROM recordings", {})])}
    assert after[ids["download_only"]] == T1
    assert after[ids["failed"]] is None

    command.upgrade(cfg, HEAD)
    assert _rows()[ids["download_only"]]["seen_at"] == T1


async def test_marking_seen_keeps_updated_at(authed_app, client):
    """Opening a recording is not a change to it: `updated_at` (onupdate)
    must stay what it was."""
    _app, factory = authed_app
    rid = await _recording(factory)
    old = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    async with factory() as session:
        await session.execute(
            text("UPDATE recordings SET updated_at = :t WHERE id = :id"), {"t": old, "id": rid}
        )
        await session.commit()

    r = await client.post(f"/api/recordings/{rid}/seen")

    assert r.status_code == 200
    assert r.json()["seen_at"] is not None
    async with factory() as session:
        row = (await session.execute(
            select(Recording.updated_at, Recording.seen_at).where(Recording.id == rid)
        )).one()
    assert row.updated_at == old
    assert row.seen_at is not None


async def test_a_failed_newest_run_keeps_the_recording_new(authed_app, client, tmp_path):
    """A failed run is still in Processing (it waits for Retry), so opening
    its page is not seeing a result: the recording must reach the Library New
    when the retry completes. A failed run sets the state to `incomplete`,
    which a gate on `state != processing` alone let through."""
    from vts.db.models import Task, TaskStatus

    _app, factory = authed_app
    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / "transcript.txt").write_text("hello", encoding="utf-8")
    async with factory() as session:
        repo = Repo(session)
        task = await repo.create_task(
            user_id=_OWNER, source_url="https://example.com/talk.mp4",
            options={"language": "ru"}, artifact_dir=str(tmp_path), source_title="Talk",
        )
        await repo.set_task_status(task, TaskStatus.failed)
        await session.commit()
        task_id, rid = task.id, task.recording_id
    async with factory() as session:
        assert (await session.get(Recording, rid)).state == RecordingState.incomplete

    r = await client.post(f"/api/recordings/{rid}/seen")
    assert r.status_code == 200
    assert r.json() == {"seen_at": None}
    assert (await _seen_at(factory, rid)) is None

    # Retry: the same run is queued again and completes with a transcript.
    async with factory() as session:
        repo = Repo(session)
        task = await session.get(Task, task_id)
        await repo.set_task_status(task, TaskStatus.queued)
        await repo.set_task_status(task, TaskStatus.running)
        await repo.set_task_content(
            task, transcript_path=str(tmp_path / "outputs" / "transcript.txt"),
        )
        await repo.upsert_recording_for_task(task)
        await repo.set_task_status(task, TaskStatus.completed)
        await session.commit()
    async with factory() as session:
        recording = await session.get(Recording, rid)
        assert recording.listed_at is not None
        assert recording.state == RecordingState.complete
        assert recording.seen_at is None


async def test_a_completed_newest_run_is_marked_seen(authed_app, client, tmp_path):
    """The gate looks at the newest run: once it completed, opening marks."""
    from vts.db.models import TaskStatus

    _app, factory = authed_app
    async with factory() as session:
        repo = Repo(session)
        task = await repo.create_task(
            user_id=_OWNER, source_url="https://example.com/talk.mp4",
            options={}, artifact_dir=str(tmp_path), source_title="Talk",
        )
        await repo.upsert_recording_for_task(task)
        await repo.set_task_status(task, TaskStatus.completed)
        await session.commit()
        rid = task.recording_id

    r = await client.post(f"/api/recordings/{rid}/seen")
    assert r.json()["seen_at"] is not None
