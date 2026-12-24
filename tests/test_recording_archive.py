"""Archive is a recording action (vts-6ybt).

Archiving frees a recording's media and keeps its text and results: the
recording stays in the Library with an "archived" note and can no longer be
reprocessed. It works for a recording that has no run at all, and refuses
while a run of it is still in progress.
"""
from __future__ import annotations

import asyncio
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text

from tests._db import TEST_DATABASE_URL, make_test_engine
from tests.conftest import _TEST_USER_ID
from vts.api._helpers.artifact_store import archive_artifact_dir
from vts.db.base import Base
from vts.db.models import Recording, RecordingState, Task, TaskStatus, User
from vts.db.repo import Repo

USER_ID = uuid.UUID(_TEST_USER_ID)


class _FakeRedis:
    async def get(self, key):
        return None

    async def set(self, key, value, ex=None) -> None:
        return None

    async def setex(self, key, ttl, value) -> None:
        return None

    async def publish(self, *args, **_kwargs) -> None:
        return None


@pytest.fixture(autouse=True)
def _wire_redis(request):
    if "authed_app" not in request.fixturenames:
        return
    app, _factory = request.getfixturevalue("authed_app")
    app.state.redis = _FakeRedis()


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def _seed_files(artifact_dir: Path) -> None:
    (artifact_dir / "outputs").mkdir(parents=True)
    (artifact_dir / "outputs" / "transcript.txt").write_text("hello", encoding="utf-8")
    (artifact_dir / "outputs" / "summary.md").write_text("# s", encoding="utf-8")
    (artifact_dir / "media").mkdir()
    (artifact_dir / "media" / "audio.original.m4a").write_bytes(b"\x00\x01")


async def _run(session, artifact_dir: Path, status: TaskStatus, *, text_: bool = True) -> Task:
    """A first run with its recording; with text, the recording is listed."""
    repo = Repo(session)
    task = await repo.create_task(
        user_id=USER_ID, source_url="https://example.com/talk.mp4",
        options={"language": "ru"}, artifact_dir=str(artifact_dir), source_title="Talk",
    )
    if text_:
        await repo.set_task_content(
            task,
            transcript_path=str(artifact_dir / "outputs" / "transcript.txt"),
            summary_path=str(artifact_dir / "outputs" / "summary.md"),
        )
        await repo.upsert_recording_for_task(task)
    task.status = status
    await session.flush()
    return task


async def _archive(client, recording_id):
    return await client.post(f"/api/recordings/{recording_id}/archive")


async def _recording(factory, recording_id) -> Recording:
    async with factory() as s:
        return await s.get(Recording, recording_id)


@pytest.mark.asyncio
async def test_archive_recording_removes_media_keeps_text(authed_app, client, tmp_path):
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.completed)
        await s.commit()
        recording_id = task.recording_id

    r = await _archive(client, recording_id)

    assert r.status_code == 200, r.text
    assert r.json() == {"status": "archived"}
    assert _tree(tmp_path) == ["logs/task.log", "outputs/summary.md", "outputs/transcript.txt"]


@pytest.mark.asyncio
async def test_archive_recording_without_a_run(authed_app, client, tmp_path):
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        recording = Recording(
            user_id=USER_ID, artifact_dir=str(tmp_path), source_url="file://a.m4a",
            transcript_path=str(tmp_path / "outputs" / "transcript.txt"),
            state=RecordingState.complete, listed_at=datetime.now(timezone.utc),
        )
        s.add(recording)
        await s.commit()
        recording_id = recording.id

    r = await _archive(client, recording_id)

    assert r.status_code == 200, r.text
    assert (await _recording(factory, recording_id)).archived_at is not None
    assert _tree(tmp_path) == ["logs/task.log", "outputs/summary.md", "outputs/transcript.txt"]


@pytest.mark.asyncio
async def test_archive_refuses_while_a_run_is_in_progress(authed_app, client, tmp_path):
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.running)
        await s.commit()
        recording_id = task.recording_id
    before = _tree(tmp_path)

    r = await _archive(client, recording_id)

    assert r.status_code == 409
    assert r.json() == {"detail": "A run of this recording is still in progress."}
    assert _tree(tmp_path) == before
    assert (await _recording(factory, recording_id)).archived_at is None


@pytest.mark.asyncio
async def test_archive_refuses_when_a_newer_run_is_queued(authed_app, client, tmp_path):
    """The older run finished, but a newer run of the same recording waits in the
    queue: it will read the media the archive would delete."""
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        first = await _run(s, tmp_path, TaskStatus.completed)
        recording = await s.get(Recording, first.recording_id)
        await Repo(s).create_task_for_recording(recording, {}, user_id=recording.user_id)
        await s.commit()
        recording_id = first.recording_id

    assert (await _archive(client, recording_id)).status_code == 409
    assert "media/audio.original.m4a" in _tree(tmp_path)


@pytest.mark.asyncio
async def test_archive_marks_finished_runs_archived(authed_app, client, tmp_path):
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        first = await _run(s, tmp_path, TaskStatus.completed)
        recording = await s.get(Recording, first.recording_id)
        second = await Repo(s).create_task_for_recording(recording, {}, user_id=recording.user_id)
        second.created_at = first.created_at + timedelta(minutes=1)
        second.status = TaskStatus.failed
        await s.commit()
        ids = (first.id, second.id)
        recording_id = first.recording_id

    assert (await _archive(client, recording_id)).status_code == 200

    async with factory() as s:
        statuses = [
            (await s.get(Task, tid)).status for tid in ids
        ]
    assert statuses == [TaskStatus.archived, TaskStatus.archived]
    processing = (await client.get("/api/tasks?view=processing")).json()
    assert [t["id"] for t in processing if t["id"] in {str(i) for i in ids}] == []


@pytest.mark.asyncio
async def test_task_archive_delegates_to_the_recording(authed_app, client, tmp_path):
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.completed)
        await s.commit()
        task_id, recording_id = task.id, task.recording_id

    r = await client.post("/api/tasks/archive", json={"task_ids": [str(task_id)]})

    assert r.status_code == 200, r.text
    assert r.json()["results"] == {str(task_id): "archived"}
    assert (await _recording(factory, recording_id)).archived_at is not None
    assert _tree(tmp_path) == ["logs/task.log", "outputs/summary.md", "outputs/transcript.txt"]


@pytest.mark.asyncio
async def test_task_archive_of_a_newer_run_reaches_its_recording(authed_app, client, tmp_path):
    """A newer run is not the recording's `source_task_id` until it writes
    results; archiving it must still archive the recording it belongs to."""
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        first = await _run(s, tmp_path, TaskStatus.completed)
        recording = await s.get(Recording, first.recording_id)
        second = await Repo(s).create_task_for_recording(recording, {}, user_id=recording.user_id)
        second.created_at = first.created_at + timedelta(minutes=1)
        second.status = TaskStatus.failed
        await s.commit()
        second_id, recording_id = second.id, first.recording_id

    r = await client.post("/api/tasks/archive", json={"task_ids": [str(second_id)]})

    assert r.json()["results"] == {str(second_id): "archived"}
    assert (await _recording(factory, recording_id)).archived_at is not None


@pytest.mark.asyncio
async def test_task_archive_refuses_while_a_sibling_run_is_in_progress(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        first = await _run(s, tmp_path, TaskStatus.completed)
        recording = await s.get(Recording, first.recording_id)
        await Repo(s).create_task_for_recording(recording, {}, user_id=recording.user_id)
        await s.commit()
        first_id, recording_id = first.id, first.recording_id

    r = await client.post("/api/tasks/archive", json={"task_ids": [str(first_id)]})

    assert r.json()["results"] == {str(first_id): "cannot_archive:queued"}
    assert (await _recording(factory, recording_id)).archived_at is None
    async with factory() as s:
        assert (await s.get(Task, first_id)).status is TaskStatus.completed


@pytest.mark.asyncio
async def test_archive_is_idempotent(authed_app, client, tmp_path):
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.completed)
        await s.commit()
        recording_id = task.recording_id

    assert (await _archive(client, recording_id)).json() == {"status": "archived"}
    first = (await _recording(factory, recording_id)).archived_at
    r = await _archive(client, recording_id)

    assert r.status_code == 200
    assert r.json() == {"status": "archived"}
    assert (await _recording(factory, recording_id)).archived_at == first
    assert _tree(tmp_path) == ["logs/task.log", "outputs/summary.md", "outputs/transcript.txt"]


@pytest.mark.asyncio
async def test_archiving_an_unlisted_failed_run_lists_the_recording(authed_app, client, tmp_path):
    _app, factory = authed_app
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "audio.original.m4a").write_bytes(b"\x00")
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.failed, text_=False)
        await s.commit()
        task_id, recording_id = task.id, task.recording_id

    assert (await _archive(client, recording_id)).status_code == 200

    assert (await _recording(factory, recording_id)).listed_at is not None
    async with factory() as s:
        assert (await s.get(Task, task_id)).status is TaskStatus.archived


@pytest.mark.asyncio
async def test_archiving_an_awaiting_input_run_keeps_the_recording_listed(
    authed_app, client, tmp_path,
):
    """Archiving a task from awaiting_input used to move its recording to
    incomplete without listing it: it vanished from both tabs."""
    _app, factory = authed_app
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "audio.original.m4a").write_bytes(b"\x00")
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.awaiting_input, text_=False)
        await s.commit()
        task_id, recording_id = task.id, task.recording_id

    r = await client.post("/api/tasks/archive", json={"task_ids": [str(task_id)]})
    assert r.json()["results"] == {str(task_id): "archived"}

    listed = (await client.get("/api/recordings")).json()["items"]
    assert [item["id"] for item in listed] == [str(recording_id)]
    assert listed[0]["state"] == "incomplete"


@pytest.mark.asyncio
async def test_archived_recording_stays_listed(authed_app, client, tmp_path):
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.completed)
        await s.commit()
        recording_id = task.recording_id
    before = (await client.get("/api/recordings")).json()["items"]
    assert [(i["has_media"], i["archived_at"], i["can_reprocess"]) for i in before] == [
        (True, None, True)
    ]

    await _archive(client, recording_id)

    items = (await client.get("/api/recordings")).json()["items"]
    assert [i["id"] for i in items] == [str(recording_id)]
    assert items[0]["archived_at"] is not None
    assert items[0]["has_media"] is False
    assert items[0]["can_reprocess"] is False
    assert items[0]["has_transcript"] is True


@pytest.mark.asyncio
async def test_archive_of_another_users_recording_is_404(authed_app, client, tmp_path):
    _app, factory = authed_app
    _seed_files(tmp_path)
    other = uuid.uuid4()
    async with factory() as s:
        s.add(User(id=other, username="someone-else"))
        await s.flush()
        recording = Recording(user_id=other, artifact_dir=str(tmp_path))
        s.add(recording)
        await s.commit()
        recording_id = recording.id

    r = await _archive(client, recording_id)

    assert r.status_code == 404
    # The handler's own answer, not the router's "Not Found" for a missing route.
    assert r.json() == {"detail": "Recording not found"}
    assert "media/audio.original.m4a" in _tree(tmp_path)
    # The route exists: the owner's own recording is archived through it.
    own_dir = tmp_path / "own"
    _seed_files(own_dir)
    async with factory() as s:
        own = Recording(user_id=USER_ID, artifact_dir=str(own_dir))
        s.add(own)
        await s.commit()
        own_id = own.id
    assert (await _archive(client, own_id)).status_code == 200


def test_archive_of_an_empty_directory_path_touches_nothing(tmp_path, monkeypatch):
    """`Path("")` is the process's working directory: an empty path must not
    strip it."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sentinel.txt").write_text("keep", encoding="utf-8")

    archive_artifact_dir("", None)

    assert _tree(tmp_path) == ["sentinel.txt"]


# ---------------------------------------------------------------------------
# Migration 0043
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
BEFORE = "0042_recordings_seen_at"
HEAD = "0043_recordings_archived_at"
MIG_USER = uuid.UUID("00000000-0000-0000-0000-0000000004a1")
T0 = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
T1 = datetime(2026, 1, 2, 11, tzinfo=timezone.utc)
T2 = datetime(2026, 1, 3, 12, tzinfo=timezone.utc)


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


def _archived_at() -> dict:
    return {
        r["id"]: r["archived_at"]
        for r in _sql([("SELECT id, archived_at FROM recordings", {})])
    }


def test_migration_backfills_archived_at(chain):
    cfg = chain
    command.upgrade(cfg, BEFORE)
    ids = {k: uuid.uuid4() for k in (
        "pointer", "pointer_t", "newest", "newest_old_t", "newest_t",
        "live", "live_t", "live_old_t", "none",
    )}
    recording = (
        "INSERT INTO recordings (id, user_id, source_task_id, artifact_dir, state, "
        "created_at, updated_at) VALUES (:id, :u, NULL, '/a', 'complete', :c, :c)"
    )
    task = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
        "recording_id, created_at, updated_at) VALUES (:id, :u, 'https://example.com/x', "
        ":st, '/a', CAST('{}' AS json), :r, :c, :up)"
    )
    _sql([
        ("INSERT INTO users (id, username, created_at) VALUES (:id, 'mig', now())", {"id": MIG_USER}),
        *[(recording, {"id": ids[k], "u": MIG_USER, "c": T0})
          for k in ("pointer", "newest", "live", "none")],
        # The pointer run is archived.
        (task, {"id": ids["pointer_t"], "u": MIG_USER, "st": "archived",
                "r": ids["pointer"], "c": T0, "up": T1}),
        ("UPDATE recordings SET source_task_id = :t WHERE id = :id",
         {"t": ids["pointer_t"], "id": ids["pointer"]}),
        # No pointer; the newest run is archived, an older one completed.
        (task, {"id": ids["newest_old_t"], "u": MIG_USER, "st": "completed",
                "r": ids["newest"], "c": T0, "up": T0}),
        (task, {"id": ids["newest_t"], "u": MIG_USER, "st": "archived",
                "r": ids["newest"], "c": T1, "up": T2}),
        # The pointer run is NOT archived, though an older run is: not archived.
        (task, {"id": ids["live_old_t"], "u": MIG_USER, "st": "archived",
                "r": ids["live"], "c": T0, "up": T1}),
        (task, {"id": ids["live_t"], "u": MIG_USER, "st": "completed",
                "r": ids["live"], "c": T0 - timedelta(days=1), "up": T0}),
        ("UPDATE recordings SET source_task_id = :t WHERE id = :id",
         {"t": ids["live_t"], "id": ids["live"]}),
    ])

    command.upgrade(cfg, HEAD)
    after = _archived_at()
    assert after[ids["pointer"]] == T1
    assert after[ids["newest"]] == T2
    assert after[ids["live"]] is None
    assert after[ids["none"]] is None

    command.downgrade(cfg, BEFORE)
    cols = {c["column_name"] for c in _sql([(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'recordings'", {},
    )])}
    assert "archived_at" not in cols

    command.upgrade(cfg, HEAD)
    again = _archived_at()
    assert again[ids["pointer"]] == T1
    assert again[ids["newest"]] == T2


class _RecordingRedis(_FakeRedis):
    """Keeps what was published, to read the events a request sent."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    async def publish(self, channel, message, **_kwargs) -> None:
        import json

        self.published.append((channel, json.loads(message)))


@pytest.mark.asyncio
async def test_archive_recording_announces_each_run_it_archived(authed_app, client, tmp_path):
    """Every run the archive moved is announced as archived, so a list in
    another tab drops or repaints it; a run that was archived already is not
    announced again."""
    app, factory = authed_app
    redis = _RecordingRedis()
    app.state.redis = redis
    _seed_files(tmp_path)
    async with factory() as s:
        oldest = await _run(s, tmp_path, TaskStatus.archived)
        recording = await s.get(Recording, oldest.recording_id)
        repo = Repo(s)
        middle = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
        middle.created_at = oldest.created_at + timedelta(minutes=1)
        middle.status = TaskStatus.completed
        newest = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
        newest.created_at = oldest.created_at + timedelta(minutes=2)
        newest.status = TaskStatus.failed
        await s.commit()
        moved = {str(middle.id), str(newest.id)}
        recording_id = recording.id

    assert (await _archive(client, recording_id)).status_code == 200

    events = [msg for _channel, msg in redis.published if msg.get("event") == "task_status"]
    assert sorted(msg["task_id"] for msg in events) == sorted(moved)
    assert [msg["data"] for msg in events] == [
        {"status": "archived", "recording_id": str(recording.id)},
    ] * 2
    assert all(msg["user_id"] == str(USER_ID) for msg in events)


@pytest.mark.asyncio
async def test_refused_archive_announces_nothing(authed_app, client, tmp_path):
    app, factory = authed_app
    redis = _RecordingRedis()
    app.state.redis = redis
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.running)
        await s.commit()
        recording_id = task.recording_id

    assert (await _archive(client, recording_id)).status_code == 409
    assert redis.published == []


@pytest.mark.asyncio
async def test_task_archive_announces_each_run_it_archived(authed_app, client, tmp_path):
    """POST /api/tasks/archive archives the whole recording, as the recording
    route does, and announces the same events: every run it moved, once, even
    when two runs of the recording are in the batch."""
    app, factory = authed_app
    redis = _RecordingRedis()
    app.state.redis = redis
    _seed_files(tmp_path)
    async with factory() as s:
        oldest = await _run(s, tmp_path, TaskStatus.archived)
        recording = await s.get(Recording, oldest.recording_id)
        repo = Repo(s)
        middle = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
        middle.created_at = oldest.created_at + timedelta(minutes=1)
        middle.status = TaskStatus.completed
        newest = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
        newest.created_at = oldest.created_at + timedelta(minutes=2)
        newest.status = TaskStatus.failed
        await s.commit()
        moved = {str(middle.id), str(newest.id)}

    r = await client.post(
        "/api/tasks/archive", json={"task_ids": [str(newest.id), str(middle.id)]}
    )

    assert r.status_code == 200, r.text
    events = [msg for _channel, msg in redis.published if msg.get("event") == "task_status"]
    assert sorted(msg["task_id"] for msg in events) == sorted(moved)
    assert [msg["data"] for msg in events] == [
        {"status": "archived", "recording_id": str(recording.id)},
    ] * 2
    assert all(msg["user_id"] == str(USER_ID) for msg in events)


@pytest.mark.asyncio
async def test_task_archive_of_a_task_without_recording_announces_it(
    authed_app, client, tmp_path,
):
    app, factory = authed_app
    redis = _RecordingRedis()
    app.state.redis = redis
    _seed_files(tmp_path)
    async with factory() as s:
        task = Task(
            user_id=USER_ID, source_url="https://example.com/old.mp4",
            artifact_dir=str(tmp_path), status=TaskStatus.completed, options={},
        )
        s.add(task)
        await s.commit()
        task_id = str(task.id)

    r = await client.post("/api/tasks/archive", json={"task_ids": [task_id]})

    assert r.json()["results"] == {task_id: "archived"}
    events = [msg for _channel, msg in redis.published if msg.get("event") == "task_status"]
    assert [(m["task_id"], m["data"]) for m in events] == [
        (task_id, {"status": "archived", "recording_id": None}),
    ]


@pytest.mark.asyncio
async def test_refused_task_archive_announces_nothing(authed_app, client, tmp_path):
    app, factory = authed_app
    redis = _RecordingRedis()
    app.state.redis = redis
    _seed_files(tmp_path)
    async with factory() as s:
        first = await _run(s, tmp_path, TaskStatus.completed)
        recording = await s.get(Recording, first.recording_id)
        await Repo(s).create_task_for_recording(recording, {}, user_id=recording.user_id)
        await s.commit()

    r = await client.post("/api/tasks/archive", json={"task_ids": [str(first.id)]})

    assert r.json()["results"] == {str(first.id): "cannot_archive:queued"}
    assert redis.published == []


# ------------------------------------------- a directory another row claims

SHARED_DETAIL = (
    "Another recording or task uses this recording's files; "
    "archiving would delete its media."
)


@pytest.mark.asyncio
async def test_archive_refuses_when_another_recording_claims_the_directory(
    authed_app, client, tmp_path,
):
    """Archiving strips the directory: when another recording points at it,
    that recording would lose its media without being asked about."""
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.completed)
        s.add(Recording(user_id=USER_ID, artifact_dir=str(tmp_path), title="other"))
        await s.commit()
        recording_id = task.recording_id
    before = _tree(tmp_path)

    r = await _archive(client, recording_id)

    assert r.status_code == 409
    assert r.json() == {"detail": SHARED_DETAIL}
    assert _tree(tmp_path) == before
    assert (await _recording(factory, recording_id)).archived_at is None
    async with factory() as s:
        assert (await s.get(Task, task.id)).status is TaskStatus.completed


@pytest.mark.asyncio
async def test_archive_refuses_when_a_detached_task_claims_the_directory(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.completed)
        s.add(Task(
            user_id=USER_ID, source_url="https://example.com/other.mp4",
            artifact_dir=str(tmp_path), status=TaskStatus.completed, options={},
        ))
        await s.commit()
        recording_id = task.recording_id
    before = _tree(tmp_path)

    r = await _archive(client, recording_id)

    assert r.status_code == 409
    assert r.json() == {"detail": SHARED_DETAIL}
    assert _tree(tmp_path) == before
    assert (await _recording(factory, recording_id)).archived_at is None


@pytest.mark.asyncio
async def test_task_archive_reports_a_shared_directory(authed_app, client, tmp_path):
    """The task route must not report "archived" when nothing was archived."""
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.completed)
        s.add(Recording(user_id=USER_ID, artifact_dir=str(tmp_path), title="other"))
        await s.commit()
        task_id, recording_id = task.id, task.recording_id
    before = _tree(tmp_path)

    r = await client.post("/api/tasks/archive", json={"task_ids": [str(task_id)]})

    assert r.status_code == 200, r.text
    assert r.json()["results"] == {str(task_id): "cannot_archive:shared"}
    assert _tree(tmp_path) == before
    assert (await _recording(factory, recording_id)).archived_at is None


@pytest.mark.asyncio
async def test_archive_of_a_legacy_run_is_not_a_foreign_claim(authed_app, client, tmp_path):
    """A legacy run has no `recording_id`; it is the recording's own run
    through `source_task_id`, not another task claiming the directory."""
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.completed)
        await s.execute(text("UPDATE tasks SET recording_id = NULL WHERE id = :id"), {"id": task.id})
        await s.commit()
        recording_id = task.recording_id

    r = await _archive(client, recording_id)

    assert r.status_code == 200, r.text
    assert _tree(tmp_path) == ["logs/task.log", "outputs/summary.md", "outputs/transcript.txt"]


# ------------------------------------------- a batch (vts-uz3u, vts-0pcz)


async def _two_recordings(factory, tmp_path) -> dict:
    """Two finished recordings with media: name -> (recording id, run id, dir)."""
    seeded = {}
    async with factory() as s:
        for name in ("a", "b"):
            root = tmp_path / name
            _seed_files(root)
            task = await _run(s, root, TaskStatus.completed)
            seeded[name] = (task.recording_id, task.id, root)
        await s.commit()
    return seeded


def _media(root: Path) -> list[str]:
    return [p for p in _tree(root) if p.startswith("media/")]


@pytest.mark.asyncio
async def test_two_batches_naming_the_same_recordings_do_not_deadlock(
    authed_app, client, tmp_path, monkeypatch,
):
    """[A, B] and [B, A] at once. Each is held where it has locked its first
    recording until the other has done the same or waits for a lock."""
    from tests.test_rerun_lifecycle import _wait_until_blocked
    from vts.api._helpers import recordings as helpers

    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    ids = [str(run_id) for _rec, run_id, _root in seeded.values()]
    real_claimed = helpers._directory_claimed_elsewhere
    arrived: list[int] = []
    both = asyncio.Event()

    async def _claimed(*args, **kwargs):
        result = await real_claimed(*args, **kwargs)
        arrived.append(1)
        if len(arrived) == 1:
            waits = [
                asyncio.ensure_future(both.wait()),
                asyncio.ensure_future(_wait_until_blocked(factory)),
            ]
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            for wait in waits:
                wait.cancel()
        both.set()
        return result

    monkeypatch.setattr(helpers, "_directory_claimed_elsewhere", _claimed)

    first, second = await asyncio.gather(
        client.post("/api/tasks/archive", json={"task_ids": ids}),
        client.post("/api/tasks/archive", json={"task_ids": ids[::-1]}),
        return_exceptions=True,
    )

    # One archives both; the other waits and finds both archived.
    answers = [first.json()["results"], second.json()["results"]]
    assert sorted(answers, key=lambda r: r[ids[0]]) == [
        {run_id: "archived" for run_id in ids},
        {run_id: "cannot_archive:archived" for run_id in ids},
    ]
    for recording_id, _run_id, root in seeded.values():
        assert (await _recording(factory, recording_id)).archived_at is not None
        assert _media(root) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("first_in", ["archive", "delete"])
async def test_a_delete_and_an_archive_of_one_recording_do_not_deadlock(
    authed_app, client, tmp_path, monkeypatch, first_in,
):
    """One of them holds the run and is about to lock the recording; the other
    arrives meanwhile. Both take the runs first, then the recording, so the
    second waits for the first instead of holding the recording the first
    needs."""
    from tests.test_rerun_lifecycle import _wait_until_blocked
    from vts.api._helpers import recordings as helpers

    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    recording_id, run_id, root = seeded["a"]
    real_lock = helpers._lock_recording
    at_hook = asyncio.Event()
    calls: list[int] = []

    async def _lock(session, rec_id):
        calls.append(1)
        if len(calls) == 1:
            # The first one, with its runs locked: let the other come and wait
            # until it is stuck behind a lock (or, if nothing ever is, go on).
            at_hook.set()
            try:
                await _wait_until_blocked(factory, timeout=3.0)
            except AssertionError:
                pass
        return await real_lock(session, rec_id)

    monkeypatch.setattr(helpers, "_lock_recording", _lock)

    def _archive_now():
        return asyncio.ensure_future(_archive(client, recording_id))

    def _delete_now():
        return asyncio.ensure_future(client.delete(f"/api/recordings/{recording_id}"))

    starts = [_archive_now, _delete_now] if first_in == "archive" else [_delete_now, _archive_now]
    held = starts[0]()
    await asyncio.wait_for(at_hook.wait(), timeout=5)
    first, second = await asyncio.gather(held, starts[1](), return_exceptions=True)

    archived, deleted = (first, second) if first_in == "archive" else (second, first)
    for answer in (archived, deleted):
        assert not isinstance(answer, BaseException), repr(answer)
    assert deleted.status_code == 200, deleted.text
    # An archive that waited behind the delete finds the recording gone.
    assert archived.status_code == (200 if first_in == "archive" else 404), archived.text
    async with factory() as s:
        assert await s.get(Recording, recording_id) is None
        assert await s.get(Task, run_id) is None
    assert not root.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["resume", "archive"])
async def test_deleting_a_first_run_does_not_deadlock_with_another_writer(
    authed_app, client, tmp_path, monkeypatch, other,
):
    """A failed first run is deleted (DELETE /api/tasks) while a Retry of it,
    or an archive of its recording, holds the run and is about to write the
    recording. The delete takes the run first too, so it waits for the other
    rather than holding the recording the other needs."""
    from tests.test_rerun_lifecycle import _wait_until_blocked
    from tests.test_edit_lock import _CapturingRedis
    from vts.api._helpers import recordings as helpers
    from vts.api.routers import tasks as tasks_router

    app, factory = authed_app
    app.state.redis = _CapturingRedis()
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.failed)
        await s.commit()
        run_id, recording_id = task.id, task.recording_id
    at_hook = asyncio.Event()

    async def _let_the_delete_come() -> None:
        at_hook.set()
        await _wait_until_blocked(factory)

    if other == "resume":
        real_retry = tasks_router.on_rerun_retry

        async def _retry(*args, **kwargs):
            await _let_the_delete_come()
            return await real_retry(*args, **kwargs)

        monkeypatch.setattr(tasks_router, "on_rerun_retry", _retry)
        held = asyncio.ensure_future(
            client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
        )
    else:
        real_lock = helpers._lock_recording

        async def _lock(session, rec_id):
            await _let_the_delete_come()
            return await real_lock(session, rec_id)

        monkeypatch.setattr(helpers, "_lock_recording", _lock)
        held = asyncio.ensure_future(_archive(client, recording_id))
    await asyncio.wait_for(at_hook.wait(), timeout=5)

    first, deleted = await asyncio.gather(
        held, client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]}),
        return_exceptions=True,
    )

    for answer in (first, deleted):
        assert not isinstance(answer, BaseException), repr(answer)
    assert first.json() == (
        {"results": {str(run_id): "queued"}} if other == "resume" else {"status": "archived"}
    )
    assert deleted.json() == {"results": {str(run_id): "deleted"}}
    async with factory() as s:
        assert await s.get(Task, run_id) is None


@pytest.mark.asyncio
async def test_a_batch_delete_with_a_deferred_run_locks_every_run_before_a_recording(
    authed_app, client, tmp_path, monkeypatch,
):
    """The deferred run's mark is committed first, which releases the locks.
    What is deleted at once is locked again as a whole before any recording
    is written."""
    from vts.api._helpers import recordings as helpers
    from vts.api.routers import tasks as tasks_router

    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    async with factory() as s:
        held = await _run(s, tmp_path / "c", TaskStatus.running)
        held.options = {**(held.options or {}), "base_version": "v1"}
        await s.commit()
        held_id = held.id
    finished = [str(run_id) for _rec, run_id, _root in seeded.values()]
    order: list[str] = []
    real_commit, real_lock, real_delete = (
        tasks_router.request_delete, tasks_router.lock_run_for_delete, helpers.delete_task,
    )

    async def _request(session, run):
        order.append("mark")
        return await real_commit(session, run)

    async def _lock(session, run):
        order.append(f"lock {run.id}")
        return await real_lock(session, run)

    async def _delete(session, run):
        order.append(f"delete {run.id}")
        return await real_delete(session, run)

    monkeypatch.setattr(tasks_router, "request_delete", _request)
    monkeypatch.setattr(tasks_router, "lock_run_for_delete", _lock)
    monkeypatch.setattr(helpers, "delete_task", _delete)

    resp = await client.request(
        "DELETE", "/api/tasks", json={"task_ids": [*finished, str(held_id)]},
    )

    assert resp.json()["results"] == {
        **{run_id: "deleted" for run_id in finished}, str(held_id): "deleting",
    }
    again = order[len(order) - 4:]
    assert again == [
        *[f"lock {run_id}" for run_id in sorted(finished)],
        *[f"delete {run_id}" for run_id in sorted(finished)],
    ]


@pytest.mark.asyncio
async def test_writing_content_does_not_deadlock_with_a_holder_of_the_run(
    authed_app, client, tmp_path, monkeypatch,
):
    """A step stores its transcript's path while a rename of the run's
    recording (or an archive, a Retry) holds the run and is about to write
    the recording."""
    from tests.test_rerun_lifecycle import _wait_until_blocked

    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        task = await _run(s, tmp_path, TaskStatus.running)
        await s.commit()
        run_id, recording_id = task.id, task.recording_id

    async def _store() -> None:
        async with factory() as s:
            await Repo(s).set_task_content(
                await s.get(Task, run_id), transcript_path="/new/transcript.txt",
            )
            await s.commit()

    async with factory() as holder:
        await Repo(holder).lock_task(run_id)
        store = asyncio.ensure_future(_store())
        await _wait_until_blocked(factory)
        await holder.execute(
            text("UPDATE recordings SET summary_path = '/other.md' WHERE id = :id"),
            {"id": recording_id},
        )
        await holder.commit()
    await asyncio.wait_for(store, timeout=10)

    recording = await _recording(factory, recording_id)
    assert recording.transcript_path == "/new/transcript.txt"
    assert recording.summary_path == "/other.md"


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["batch", "recording"])
async def test_an_archive_that_does_not_commit_keeps_the_media(
    authed_app, client, tmp_path, monkeypatch, route,
):
    from sqlalchemy.ext.asyncio import AsyncSession

    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    before = {name: _tree(root) for name, (_r, _t, root) in seeded.items()}
    real_ensure, real_commit = Repo.ensure_listed, AsyncSession.commit
    broken = {"now": False}

    def _ensure(recording):
        broken["now"] = True
        return real_ensure(recording)

    async def _commit(self):
        if broken["now"]:
            broken["now"] = False
            raise ConnectionError("database went away")
        await real_commit(self)

    monkeypatch.setattr(Repo, "ensure_listed", staticmethod(_ensure))
    monkeypatch.setattr(AsyncSession, "commit", _commit)

    with pytest.raises(ConnectionError):
        if route == "batch":
            await client.post("/api/tasks/archive", json={
                "task_ids": [str(run_id) for _rec, run_id, _root in seeded.values()],
            })
        else:
            await _archive(client, seeded["a"][0])

    for name, (recording_id, _run_id, root) in seeded.items():
        assert (await _recording(factory, recording_id)).archived_at is None
        assert _tree(root) == before[name]


@pytest.mark.asyncio
async def test_a_directory_that_cannot_be_stripped_does_not_take_the_archive_back(
    authed_app, client, tmp_path, monkeypatch,
):
    """The archive is committed: the media left behind is logged, the other
    recording is stripped, and archiving the recording again frees it."""
    from vts.api._helpers import artifact_store

    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    rec_a, run_a, root_a = seeded["a"]
    _rec_b, run_b, root_b = seeded["b"]
    real_strip = artifact_store.archive_artifact_dir

    def _strip(artifact_dir, recording):
        if artifact_dir == str(root_a):
            raise PermissionError("read-only")
        real_strip(artifact_dir, recording)

    with monkeypatch.context() as patched:
        patched.setattr(artifact_store, "archive_artifact_dir", _strip)
        r = await client.post(
            "/api/tasks/archive", json={"task_ids": [str(run_a), str(run_b)]},
        )
    assert r.json()["results"] == {str(run_a): "archived", str(run_b): "archived"}
    assert (await _recording(factory, rec_a)).archived_at is not None
    assert _media(root_a) == ["media/audio.original.m4a"]
    assert _media(root_b) == []

    assert (await _archive(client, rec_a)).status_code == 200
    assert _media(root_a) == []


@pytest.mark.asyncio
async def test_every_run_of_a_recording_in_the_batch_answers_archived(
    authed_app, client, tmp_path,
):
    """The first one archives the recording and moves them all. A run that
    was archived before the batch still says so."""
    _app, factory = authed_app
    _seed_files(tmp_path)
    async with factory() as s:
        oldest = await _run(s, tmp_path, TaskStatus.archived)
        recording = await s.get(Recording, oldest.recording_id)
        runs = []
        for minutes, status in ((1, TaskStatus.completed), (2, TaskStatus.failed)):
            run = await Repo(s).create_task_for_recording(recording, {}, user_id=recording.user_id)
            run.created_at = oldest.created_at + timedelta(minutes=minutes)
            run.status = status
            runs.append(str(run.id))
        await s.commit()
        old = str(oldest.id)

    r = await client.post("/api/tasks/archive", json={"task_ids": [runs[1], old, runs[0]]})

    assert r.json()["results"] == {
        runs[1]: "archived", old: "cannot_archive:archived", runs[0]: "archived",
    }


# --- finishing an archive at the worker's start (vts-3lb4) -------------------


async def _start_worker(factory, monkeypatch) -> None:
    from vts.worker import main as worker_main

    monkeypatch.setattr(worker_main, "SessionLocal", factory)
    await worker_main._finish_archives()


async def _change(factory, model, id_, **values) -> None:
    async with factory() as s:
        row = await s.get(model, id_)
        for name, value in values.items():
            setattr(row, name, value)
        await s.commit()


@pytest.mark.asyncio
async def test_a_worker_start_frees_the_media_an_archive_left_behind(
    authed_app, client, tmp_path, monkeypatch,
):
    """Both archives committed and then deleted nothing. One of them still
    cannot delete at the start: the other is freed all the same."""
    from vts.api._helpers import artifact_store

    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    rec_a, run_a, root_a = seeded["a"]
    _rec_b, run_b, root_b = seeded["b"]
    for root in (root_a, root_b):
        (root / "versions" / "v1").mkdir(parents=True)
        (root / "versions" / "v1" / "manifest.json").write_text("{}", encoding="utf-8")
        (root / "logs").mkdir(exist_ok=True)
        (root / "logs" / f"{uuid.uuid4()}.log").write_text("rerun", encoding="utf-8")
    real_strip = artifact_store.archive_artifact_dir
    broken = {str(root_a), str(root_b)}

    def _strip(artifact_dir, recording):
        if artifact_dir in broken:
            raise PermissionError("read-only")
        real_strip(artifact_dir, recording)

    monkeypatch.setattr(artifact_store, "archive_artifact_dir", _strip)
    await client.post("/api/tasks/archive", json={"task_ids": [str(run_a), str(run_b)]})
    kept = {
        root: [p for p in _tree(root) if p not in _media(root) and p != "logs/task.log"]
        for root in (root_a, root_b)
    }
    assert _media(root_a) == _media(root_b) == ["media/audio.original.m4a"]

    broken.remove(str(root_b))
    await _start_worker(factory, monkeypatch)
    assert _media(root_a) == ["media/audio.original.m4a"]
    assert _tree(root_b) == sorted([*kept[root_b], "logs/task.log"])

    broken.clear()
    await _start_worker(factory, monkeypatch)
    assert _tree(root_a) == sorted([*kept[root_a], "logs/task.log"])
    assert (await _recording(factory, rec_a)).archived_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["not archived", "run in progress", "shared directory", "archive finished"],
)
async def test_a_worker_start_leaves_other_media_alone(
    authed_app, client, tmp_path, monkeypatch, case,
):
    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    rec_a, run_a, root_a = seeded["a"]
    rec_b, run_b, _root_b = seeded["b"]
    now = datetime.now(timezone.utc)
    if case != "not archived":
        await _change(factory, Recording, rec_a, archived_at=now)
        await _change(factory, Task, run_a, status=TaskStatus.archived)
    if case == "run in progress":
        await _change(factory, Task, run_a, status=TaskStatus.paused)
    if case == "shared directory":
        await _change(factory, Recording, rec_b, artifact_dir=str(root_a))
    if case == "archive finished":
        (root_a / "logs").mkdir(exist_ok=True)
        (root_a / "logs" / "task.log").write_text("__VTS_LOG_ARCHIVED__\n", encoding="utf-8")
    before = _tree(root_a)
    assert _media(root_a)

    await _start_worker(factory, monkeypatch)

    assert _tree(root_a) == before


@pytest.mark.asyncio
async def test_a_recording_no_longer_archived_under_the_lock_keeps_its_media(
    authed_app, client, tmp_path, monkeypatch,
):
    """Archived when the sweep listed it, not any more once it holds the locks."""
    from vts.api._helpers import recordings as helpers

    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    rec_a, run_a, root_a = seeded["a"]
    await _change(factory, Recording, rec_a, archived_at=datetime.now(timezone.utc))
    await _change(factory, Task, run_a, status=TaskStatus.archived)
    before = _tree(root_a)
    real_lock, looked = helpers.lock_for_archive, []

    async def _lock(session, repo, recordings, **kwargs):
        looked.append(recordings[0].id)
        await _change(factory, Recording, rec_a, archived_at=None)
        await real_lock(session, repo, recordings, **kwargs)

    monkeypatch.setattr(helpers, "lock_for_archive", _lock)
    await _start_worker(factory, monkeypatch)

    assert looked == [rec_a]
    assert _tree(root_a) == before


@pytest.mark.asyncio
async def test_a_disk_that_does_not_answer_holds_up_neither_the_queue_nor_the_stop(
    authed_app, tmp_path, monkeypatch,
):
    """The look at an archived recording's directory never returns. The worker
    serves its queue all the same, and stops when asked to: nothing waits for
    that thread, the end of the process included."""
    from tests.test_versions_retention import stub_worker_loop
    from vts.api._helpers import artifact_store
    from vts.worker import main as worker_main

    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    await _change(factory, Recording, seeded["a"][0], archived_at=datetime.now(timezone.utc))
    recover, finish = worker_main.recover_pending_tasks, worker_main._finish_archives
    ticking = stub_worker_loop(monkeypatch)
    monkeypatch.setattr(worker_main, "SessionLocal", factory)
    monkeypatch.setattr(worker_main, "recover_pending_tasks", recover)
    monkeypatch.setattr(worker_main, "_finish_archives", finish)
    looking, release, thread = threading.Event(), threading.Event(), []

    def _never_answers(artifact_dir):
        thread.append(threading.current_thread())
        looking.set()
        release.wait(60)
        return False

    monkeypatch.setattr(artifact_store, "archive_unfinished", _never_answers)
    try:
        worker = asyncio.create_task(worker_main.worker_loop())
        assert await asyncio.to_thread(looking.wait, 5)
        await asyncio.wait_for(ticking.wait(), timeout=5)
        worker.cancel()
        done, _pending = await asyncio.wait({worker}, timeout=5)
        assert done and worker.cancelled()
        assert thread[0].is_alive() and thread[0].daemon
    finally:
        release.set()


@pytest.mark.asyncio
async def test_a_failing_archive_sweep_is_logged_and_the_worker_goes_on(
    authed_app, monkeypatch, caplog,
):
    from vts.worker import main as worker_main

    _app, factory = authed_app

    async def _fail(session):
        raise OSError("no such device")

    monkeypatch.setattr(worker_main, "SessionLocal", factory)
    monkeypatch.setattr(worker_main, "finish_archives", _fail)
    await worker_main._finish_archives()

    assert "freeing the media of archived recordings failed" in caplog.text


@pytest.mark.asyncio
async def test_an_archive_that_stopped_half_way_is_finished_whatever_its_log_says(
    authed_app, client, tmp_path, monkeypatch,
):
    """The process ended after the first file was gone. The log still holds
    what the run wrote, not the archive's marker."""
    from vts.api._helpers import artifact_store

    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    _rec, run_a, root = seeded["a"]
    (root / "media" / "video.mkv").write_bytes(b"video")
    (root / "logs").mkdir(exist_ok=True)
    log = root / "logs" / "task.log"
    log.write_text("download finished\ntranscription RTF 0.31\n", encoding="utf-8")
    real, gone = artifact_store.Path.unlink, []

    def _stops_after_one(self, *args, **kwargs):
        if gone:
            raise SystemError("the process ended")
        gone.append(self)
        real(self, *args, **kwargs)

    with monkeypatch.context() as stopping:
        stopping.setattr(artifact_store.Path, "unlink", _stops_after_one)
        await client.post("/api/tasks/archive", json={"task_ids": [str(run_a)]})
    assert len(gone) == 1 and _media(root)
    assert "transcription RTF" in log.read_text(encoding="utf-8")

    await _start_worker(factory, monkeypatch)

    assert _media(root) == []
    assert log.read_text(encoding="utf-8") == "__VTS_LOG_ARCHIVED__\n"
    assert (root / "outputs" / "transcript.txt").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["a second sweep", "an archive request"])
async def test_two_that_free_the_same_media_take_turns(
    authed_app, client, tmp_path, monkeypatch, other,
):
    """Both have seen that the media is there before either deletes it."""
    from vts.api._helpers import artifact_store
    from vts.api._helpers import recordings as helpers

    _app, factory = authed_app
    seeded = await _two_recordings(factory, tmp_path)
    rec_a, run_a, root = seeded["a"]
    await _change(factory, Recording, rec_a, archived_at=datetime.now(timezone.utc))
    await _change(factory, Task, run_a, status=TaskStatus.archived)
    both_there = threading.Barrier(2, timeout=5)
    real_look, real_strip = artifact_store.archive_unfinished, artifact_store.archive_artifact_dir
    inside, most, strips = [], [], []

    def _look(artifact_dir):
        found = real_look(artifact_dir)
        if artifact_dir == str(root):
            both_there.wait()
        return found

    def _strip(artifact_dir, kept):
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.2)
        real_strip(artifact_dir, kept)
        strips.append(artifact_dir)
        inside.pop()

    monkeypatch.setattr(artifact_store, "archive_unfinished", _look)
    monkeypatch.setattr(artifact_store, "archive_artifact_dir", _strip)

    async def _sweep():
        async with factory() as session:
            return await helpers.finish_archives(session)

    async def _request():
        await asyncio.to_thread(both_there.wait)
        async with factory() as session:
            await helpers.strip_archived(session, Repo(session), recording_ids=[rec_a])

    await asyncio.wait_for(
        asyncio.gather(_sweep(), _sweep() if other == "a second sweep" else _request()),
        timeout=10,
    )

    assert strips == [str(root)] * 2
    assert max(most) == 1
    assert _tree(root) == ["logs/task.log", "outputs/summary.md", "outputs/transcript.txt"]
