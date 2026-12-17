"""Archive is a recording action (vts-6ybt).

Archiving frees a recording's media and keeps its text and results: the
recording stays in the Library with an "archived" note and can no longer be
reprocessed. It works for a recording that has no run at all, and refuses
while a run of it is still in progress.
"""
from __future__ import annotations

import asyncio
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
