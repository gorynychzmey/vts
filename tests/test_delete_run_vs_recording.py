"""Deleting a run versus deleting a recording (vts-6ybt).

The boundary, decided with Victor: a task is ONE processing run, a recording
is everything that run (and the others) produced. The test of that boundary:
deleting a task forgets the history of one run and loses no result; deleting a
recording deletes everything.

One exception follows from the cancel cases in the spec: a first run that has
left nothing behind (its recording was never listed, and no other run exists)
takes its empty recording with it — otherwise cancelling and deleting a new
task would leave a recording nobody can see or reach.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from tests.conftest import _TEST_USER_ID
from vts.db.models import (
    AsrSegment,
    MatchDecision,
    Recording,
    RecordingState,
    RecordingTag,
    Step,
    Tag,
    Task,
    TaskStatus,
    TranscriptChunk,
    User,
)
from vts.db.repo import Repo

USER_ID = uuid.UUID(_TEST_USER_ID)


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, object] = {}
        self.published: list[tuple] = []

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None) -> None:
        self.store[key] = value

    async def setex(self, key, ttl, value) -> None:
        self.store[key] = value

    async def publish(self, *args, **_kwargs) -> None:
        self.published.append(args)

    async def aclose(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _wire_redis(authed_app):
    app, _factory = authed_app
    app.state.redis = _FakeRedis()


def _tree(root: Path) -> list[str]:
    """Every file under root, relative and sorted: the exact list a test pins."""
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def _seed_files(artifact_dir: Path) -> None:
    (artifact_dir / "outputs").mkdir(parents=True)
    (artifact_dir / "outputs" / "transcript.txt").write_text("hello", encoding="utf-8")
    (artifact_dir / "outputs" / "summary.md").write_text("# s", encoding="utf-8")
    (artifact_dir / "media.m4a").write_bytes(b"\x00\x01")


async def _first_run(session, artifact_dir: Path, *, listed: bool) -> Task:
    repo = Repo(session)
    task = await repo.create_task(
        user_id=USER_ID, source_url="https://example.com/talk.mp4",
        options={"language": "ru"}, artifact_dir=str(artifact_dir),
        source_title="Talk",
    )
    if listed:
        await repo.set_task_content(
            task, transcript_path=str(artifact_dir / "outputs" / "transcript.txt"),
        )
        await repo.upsert_recording_for_task(task)
        task.status = TaskStatus.completed
    await session.flush()
    return task


async def _second_run(session, recording_id: uuid.UUID, *, current: bool) -> Task:
    """Another run of the same recording, created a minute after the first.

    `current=True` makes it the run whose results are current (it wrote them,
    so `upsert_recording_for_task` moved `source_task_id` to it)."""
    repo = Repo(session)
    recording = await session.get(Recording, recording_id)
    first = await session.scalar(select(Task).where(Task.recording_id == recording_id))
    first.status = TaskStatus.completed
    await session.flush()
    run = await repo.create_task_for_recording(recording, {"language": "ru"}, user_id=recording.user_id)
    run.created_at = first.created_at + timedelta(minutes=1)
    if current:
        await repo.upsert_recording_for_task(run)
        run.status = TaskStatus.completed
    await session.flush()
    return run


def _segments(recording_id, task_id, n=3):
    return [
        AsrSegment(
            recording_id=recording_id, task_id=task_id, segment_index=i,
            start_sec=float(i), end_sec=float(i) + 1.0, text=f"s{i}",
        )
        for i in range(n)
    ]


async def _count(session, model, *where) -> int:
    return int(await session.scalar(select(func.count()).select_from(model).where(*where)))


async def _delete_tasks(client, *task_ids):
    r = await client.request(
        "DELETE", "/api/tasks", json={"task_ids": [str(t) for t in task_ids]},
    )
    assert r.status_code == 200, r.text
    return r.json()["results"]


# ------------------------------------------------------------ deleting a run


@pytest.mark.asyncio
async def test_deleting_an_empty_first_run_removes_its_recording(authed_app, client, tmp_path):
    """Spec cancel case 1: a new task that left nothing → no recording anywhere."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "new"
    artifact_dir.mkdir()
    (artifact_dir / "download.part").write_bytes(b"\x00")
    async with factory() as s:
        task = await _first_run(s, artifact_dir, listed=False)
        await s.commit()
        task_id, recording_id = task.id, task.recording_id

    assert await _delete_tasks(client, task_id) == {str(task_id): "deleted"}

    async with factory() as s:
        assert await s.get(Recording, recording_id) is None
        assert await _count(s, Task) == 0
    assert not artifact_dir.exists(), "the empty run's directory outlived it"


async def _unlisted_run_with_segments(factory, tmp_path, status):
    artifact_dir = tmp_path / "new"
    (artifact_dir / "media").mkdir(parents=True)
    (artifact_dir / "media" / "audio.original.m4a").write_bytes(b"\x00")
    async with factory() as s:
        task = await _first_run(s, artifact_dir, listed=False)
        task.status = status
        s.add_all(_segments(task.recording_id, task.id))
        await s.commit()
        return artifact_dir, task.id, task.recording_id


@pytest.mark.asyncio
async def test_cancelling_a_new_run_with_asr_segments_lists_it_as_incomplete(
    authed_app, client, tmp_path,
):
    """Spec cancel case 2: text was produced, so the recording stays and the
    Library shows it as incomplete; the media and segments stay."""
    _app, factory = authed_app
    artifact_dir, task_id, recording_id = await _unlisted_run_with_segments(
        factory, tmp_path, TaskStatus.running,
    )

    assert await _delete_tasks(client, task_id) == {str(task_id): "deleted"}

    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording is not None
        assert recording.listed_at is not None
        assert recording.state == RecordingState.incomplete
        assert await _count(s, AsrSegment, AsrSegment.recording_id == recording_id) == 3
        assert await _count(s, Task) == 0
    assert _tree(artifact_dir) == ["media/audio.original.m4a"]


@pytest.mark.asyncio
async def test_cancelling_a_new_upload_with_only_media_removes_it_everywhere(
    authed_app, client, tmp_path,
):
    """Cancel case 1: media alone is not text; an upload's source file exists
    from the moment the task is created."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "up"
    (artifact_dir / "media").mkdir(parents=True)
    (artifact_dir / "media" / "audio.original.m4a").write_bytes(b"\x00")
    async with factory() as s:
        task = await _first_run(s, artifact_dir, listed=False)
        task.status = TaskStatus.queued
        await s.commit()
        task_id = task.id

    assert await _delete_tasks(client, task_id) == {str(task_id): "deleted"}

    async with factory() as s:
        assert await _count(s, Recording) == 0
        assert await _count(s, Task) == 0
    assert not artifact_dir.exists()
    r = await client.get("/api/recordings")
    assert r.status_code == 200
    assert r.json()["total"] == 0


@pytest.mark.asyncio
async def test_deleting_a_failed_unlisted_run_with_segments_keeps_it_listed(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    _dir, task_id, recording_id = await _unlisted_run_with_segments(
        factory, tmp_path, TaskStatus.failed,
    )

    assert await _delete_tasks(client, task_id) == {str(task_id): "deleted"}

    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording is not None
        assert recording.listed_at is not None
        assert recording.state == RecordingState.incomplete


@pytest.mark.asyncio
async def test_a_cancelled_partial_recording_appears_in_the_library(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    _dir, task_id, _rid = await _unlisted_run_with_segments(
        factory, tmp_path, TaskStatus.running,
    )
    await _delete_tasks(client, task_id)

    r = await client.get("/api/recordings")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["state"] == "incomplete"


@pytest.mark.asyncio
async def test_readers_of_a_listed_recording_without_text_answer_cleanly(
    authed_app, client, tmp_path,
):
    """A listed recording may now have no transcript (download-only)."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "dl"
    artifact_dir.mkdir()
    async with factory() as s:
        task = await _first_run(s, artifact_dir, listed=False)
        task.options = {"transcript": False}
        await Repo(s).set_task_status(task, TaskStatus.completed)
        await s.commit()
        recording_id = task.recording_id

    for suffix in ("", "/transcript", "/entries", "/speakers"):
        r = await client.get(f"/api/recordings/{recording_id}{suffix}")
        assert r.status_code in (200, 404), (suffix, r.status_code, r.text)

    from contextlib import asynccontextmanager

    from fastmcp import Client

    from tests.mcp.conftest import FakeRecording, FakeRepo, FakeUser
    from vts.core.config import Settings
    from vts.mcp import server as server_mod
    from vts.mcp.tools_registry import recordings as recordings_mod

    user = FakeUser(id=str(USER_ID))
    repo = FakeRepo()
    rec = FakeRecording(
        id=recording_id, user_id=USER_ID, artifact_dir=str(artifact_dir), transcript_path=None,
    )
    repo.recordings[rec.id] = rec

    @asynccontextmanager
    async def _session_cm():
        yield object()

    async def _authenticate(_session):
        return user, Settings()

    mp = pytest.MonkeyPatch()
    mp.setattr(recordings_mod, "mcp_authenticate", _authenticate)
    mp.setattr(recordings_mod, "get_db_session_factory", lambda: _session_cm)
    mp.setattr(recordings_mod, "Repo", lambda _session: repo)
    try:
        async with Client(server_mod.build_mcp_server()) as mcp_client:
            result = await mcp_client.call_tool(
                "get_recording_transcript", {"recording_id": str(recording_id)},
                raise_on_error=False,
            )
    finally:
        mp.undo()
    assert result.is_error is True
    assert str(result.content[0].text)


@pytest.mark.asyncio
async def test_deleting_a_run_keeps_a_listed_recording_and_its_files(authed_app, client, tmp_path):
    """The test of the boundary: forgetting a run loses no result.

    Until now DELETE /api/tasks also deleted the task's listed recording
    (vts-t4kg); the recording now outlives the run, with every file and every
    ASR segment."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        task = await _first_run(s, artifact_dir, listed=True)
        s.add_all(_segments(task.recording_id, task.id))
        s.add(Step(task_id=task.id, name="transcribe"))
        (await s.get(Recording, task.recording_id)).state = RecordingState.complete
        await s.commit()
        task_id, recording_id = task.id, task.recording_id

    assert await _delete_tasks(client, task_id) == {str(task_id): "deleted"}

    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording is not None, "deleting a run deleted the recording"
        assert recording.source_task_id is None
        # Its results are whole; forgetting the run that made them says
        # nothing about them.
        assert recording.state == RecordingState.complete
        assert await _count(s, Task) == 0
        assert await _count(s, Step) == 0
        assert await _count(s, AsrSegment, AsrSegment.recording_id == recording_id) == 3
        assert await _count(s, AsrSegment, AsrSegment.task_id.is_not(None)) == 0
    assert _tree(artifact_dir) == [
        "media.m4a", "outputs/summary.md", "outputs/transcript.txt",
    ]


@pytest.mark.asyncio
async def test_deleting_the_current_run_clears_source_task(
    authed_app, client, tmp_path,
):
    """The files and `recordings.options` are the deleted run's results, which
    overwrote the older run's: pointing at the older run would mislabel them.
    NULL until the next run writes results; the options stay."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        first = await _first_run(s, artifact_dir, listed=True)
        second = await _second_run(s, first.recording_id, current=True)
        (await s.get(Recording, first.recording_id)).state = RecordingState.complete
        await s.commit()
        first_id, second_id, recording_id = first.id, second.id, first.recording_id
        assert (await s.get(Recording, recording_id)).source_task_id == second_id
        options_before = (await s.get(Recording, recording_id)).options
        assert options_before, "setup: the current run left no options snapshot"

    assert await _delete_tasks(client, second_id) == {str(second_id): "deleted"}

    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording is not None
        assert recording.source_task_id is None
        assert recording.state == RecordingState.complete
        assert recording.options == options_before
        assert (await s.scalars(select(Task.id))).all() == [first_id]
    assert _tree(artifact_dir) == [
        "media.m4a", "outputs/summary.md", "outputs/transcript.txt",
    ]


@pytest.mark.asyncio
async def test_deleting_an_archived_run_keeps_the_recording_complete(
    authed_app, client, tmp_path,
):
    """An archived run is finished: there is nothing to cancel, so deleting it
    must not relabel the recording's complete results as incomplete."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        first = await _first_run(s, artifact_dir, listed=True)
        first.status = TaskStatus.archived
        (await s.get(Recording, first.recording_id)).state = RecordingState.complete
        await s.commit()
        first_id, recording_id = first.id, first.recording_id

    assert await _delete_tasks(client, first_id) == {str(first_id): "deleted"}

    async with factory() as s:
        assert (await s.get(Recording, recording_id)).state == RecordingState.complete


@pytest.mark.asyncio
async def test_deleting_a_running_run_cancels_it_and_restores_the_current_runs_state(
    authed_app, client, tmp_path,
):
    """A run still going is told to stop (the worker must not keep writing into
    a directory whose run is gone). It was the newest run, so the recording
    stops saying `processing` and follows the run that holds the results:
    completed, so `complete`."""
    app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        first = await _first_run(s, artifact_dir, listed=True)
        second = await _second_run(s, first.recording_id, current=False)
        second.status = TaskStatus.running
        (await s.get(Recording, first.recording_id)).state = RecordingState.processing
        await s.commit()
        first_id, second_id, recording_id = first.id, second.id, first.recording_id

    assert await _delete_tasks(client, second_id) == {str(second_id): "deleted"}

    cancels = [k for k in app.state.redis.store if k.endswith(":cancel")]
    assert len(cancels) == 1 and cancels[0].endswith(f"task:{second_id}:cancel")
    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording.state == RecordingState.complete
        assert (await s.scalars(select(Task.id))).all() == [first_id]


@pytest.mark.asyncio
async def test_deleting_an_active_first_run_with_content_leaves_the_recording_incomplete(
    authed_app, client, tmp_path,
):
    """The only run is still going and the recording is listed: the recording
    stays, and with no finished run behind it it is `incomplete`, not
    `processing` forever. It stays listed."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        first = await _first_run(s, artifact_dir, listed=True)
        first.status = TaskStatus.running
        recording = await s.get(Recording, first.recording_id)
        recording.state = RecordingState.processing
        await s.commit()
        first_id, recording_id = first.id, first.recording_id
        listed_before = recording.listed_at
        assert listed_before is not None

    assert await _delete_tasks(client, first_id) == {str(first_id): "deleted"}

    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording is not None
        assert recording.state == RecordingState.incomplete
        assert recording.listed_at == listed_before


@pytest.mark.asyncio
async def test_deleting_the_active_current_run_leaves_the_recording_incomplete(
    authed_app, client, tmp_path,
):
    """The newest run wrote the results and is running again: deleting it
    leaves the pointer NULL, and a recording whose results have no run behind
    them is `incomplete`."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        first = await _first_run(s, artifact_dir, listed=True)
        second = await _second_run(s, first.recording_id, current=True)
        second.status = TaskStatus.running
        (await s.get(Recording, first.recording_id)).state = RecordingState.processing
        await s.commit()
        second_id, recording_id = second.id, first.recording_id
        assert (await s.get(Recording, recording_id)).source_task_id == second_id

    assert await _delete_tasks(client, second_id) == {str(second_id): "deleted"}

    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording.source_task_id is None
        assert recording.state == RecordingState.incomplete


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pointer_status", "expected"),
    [
        # A failed pointer run cannot sit beside a running newer one: a failed
        # run blocks a new run (one unfinished run per recording).
        (TaskStatus.canceled, RecordingState.incomplete),
        (TaskStatus.archived, RecordingState.complete),
    ],
)
async def test_deleting_an_active_newest_run_follows_the_pointer_run(
    authed_app, client, tmp_path, pointer_status, expected,
):
    """The recording takes the state of the run it points at: a failed or
    canceled one leaves it incomplete, an archived one is judged by whether the
    recording holds what that run asked for (transcript and summary here)."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        first = await _first_run(s, artifact_dir, listed=True)
        first.options = {"language": "ru"}
        second = await _second_run(s, first.recording_id, current=False)
        second.status = TaskStatus.running
        first.status = pointer_status
        recording = await s.get(Recording, first.recording_id)
        recording.state = RecordingState.processing
        recording.summary_path = str(artifact_dir / "outputs" / "summary.md")
        await s.commit()
        second_id, recording_id = second.id, first.recording_id
        assert recording.source_task_id == first.id
        assert recording.transcript_path

    assert await _delete_tasks(client, second_id) == {str(second_id): "deleted"}

    async with factory() as s:
        assert (await s.get(Recording, recording_id)).state == expected


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        (dict(was_active=True, is_newest=True, deleted_is_pointer=False,
              pointer_status=TaskStatus.completed, archived_complete=False),
         RecordingState.complete),
        (dict(was_active=True, is_newest=True, deleted_is_pointer=False,
              pointer_status=TaskStatus.failed, archived_complete=False),
         RecordingState.incomplete),
        (dict(was_active=True, is_newest=True, deleted_is_pointer=False,
              pointer_status=TaskStatus.canceled, archived_complete=True),
         RecordingState.incomplete),
        (dict(was_active=True, is_newest=True, deleted_is_pointer=False,
              pointer_status=TaskStatus.archived, archived_complete=True),
         RecordingState.complete),
        (dict(was_active=True, is_newest=True, deleted_is_pointer=False,
              pointer_status=TaskStatus.archived, archived_complete=False),
         RecordingState.incomplete),
        (dict(was_active=True, is_newest=True, deleted_is_pointer=True,
              pointer_status=TaskStatus.running, archived_complete=True),
         RecordingState.incomplete),
        (dict(was_active=True, is_newest=True, deleted_is_pointer=False,
              pointer_status=None, archived_complete=True),
         RecordingState.incomplete),
        (dict(was_active=True, is_newest=True, deleted_is_pointer=False,
              pointer_status=TaskStatus.paused, archived_complete=True),
         None),
        (dict(was_active=False, is_newest=True, deleted_is_pointer=True,
              pointer_status=None, archived_complete=False),
         None),
        (dict(was_active=True, is_newest=False, deleted_is_pointer=True,
              pointer_status=None, archived_complete=False),
         None),
    ],
)
def test_state_after_deleting_run_table(kwargs, expected):
    from vts.services.recording_state import state_after_deleting_run

    assert state_after_deleting_run(**kwargs) is expected


@pytest.mark.asyncio
async def test_deleting_an_older_run_deletes_only_that_run(authed_app, client, tmp_path):
    """The current run, the recording and its files stay; only the history of
    the older run goes."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        first = await _first_run(s, artifact_dir, listed=True)
        second = await _second_run(s, first.recording_id, current=True)
        s.add_all(_segments(first.recording_id, first.id))
        await s.commit()
        first_id, second_id, recording_id = first.id, second.id, first.recording_id

    assert await _delete_tasks(client, first_id) == {str(first_id): "deleted"}

    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording is not None
        assert recording.source_task_id == second_id
        assert (await s.scalars(select(Task.id))).all() == [second_id]
        assert await _count(s, AsrSegment, AsrSegment.recording_id == recording_id) == 3
    assert _tree(artifact_dir) == [
        "media.m4a", "outputs/summary.md", "outputs/transcript.txt",
    ]


@pytest.mark.asyncio
async def test_deleting_the_source_run_while_a_newer_run_is_queued_clears_the_pointer(
    authed_app, client, tmp_path,
):
    """The source run goes while a newer run has not written anything yet: the
    queued run produced none of the content, so it must not become the source."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        first = await _first_run(s, artifact_dir, listed=True)
        second = await _second_run(s, first.recording_id, current=False)
        await s.commit()
        first_id, second_id, recording_id = first.id, second.id, first.recording_id
        assert (await s.get(Recording, recording_id)).source_task_id == first_id

    assert await _delete_tasks(client, first_id) == {str(first_id): "deleted"}

    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording is not None
        assert recording.source_task_id is None
        assert (await s.scalars(select(Task.id))).all() == [second_id]
    assert _tree(artifact_dir) == [
        "media.m4a", "outputs/summary.md", "outputs/transcript.txt",
    ]


@pytest.mark.asyncio
async def test_deleting_a_run_of_an_unlisted_recording_with_another_run_keeps_it(
    authed_app, client, tmp_path,
):
    """'No content of its own' needs BOTH: not listed and no other run."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    artifact_dir.mkdir()
    (artifact_dir / "download.part").write_bytes(b"\x00")
    async with factory() as s:
        first = await _first_run(s, artifact_dir, listed=False)
        second = await _second_run(s, first.recording_id, current=False)
        await s.commit()
        first_id, second_id, recording_id = first.id, second.id, first.recording_id

    assert await _delete_tasks(client, first_id) == {str(first_id): "deleted"}

    async with factory() as s:
        assert await s.get(Recording, recording_id) is not None
        assert (await s.scalars(select(Task.id))).all() == [second_id]
    assert _tree(artifact_dir) == ["download.part"]


# ------------------------------------------------------ deleting a recording


async def _full_recording(s, artifact_dir: Path) -> dict:
    """A listed recording with two runs, segments, a chunk, a binding and a tag."""
    first = await _first_run(s, artifact_dir, listed=True)
    second = await _second_run(s, first.recording_id, current=True)
    rid = first.recording_id
    s.add_all(_segments(rid, second.id))
    s.add(Step(task_id=second.id, name="transcribe"))
    s.add(TranscriptChunk(
        recording_id=rid, user_id=USER_ID, chunk_index=0,
        text="what was said", start_sec=0.0, end_sec=5.0,
        speakers=[], embedding=None, embedding_model=None,
    ))
    s.add(MatchDecision(
        user_id=USER_ID, source_task_id=second.id, recording_id=rid,
        speaker_label="SPEAKER_00", embedding_model="m", outcome="bound",
    ))
    tag = Tag(user_id=USER_ID, name="work", name_key="work")
    s.add(tag)
    await s.flush()
    s.add(RecordingTag(recording_id=rid, tag_id=tag.id))
    await s.flush()
    return {"first": first.id, "second": second.id, "recording": rid}


@pytest.mark.asyncio
async def test_delete_recording_removes_everything(authed_app, client, tmp_path):
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        ids = await _full_recording(s, artifact_dir)
        await s.commit()

    r = await client.delete(f"/api/recordings/{ids['recording']}")
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "deleted"}

    async with factory() as s:
        assert await _count(s, Recording) == 0
        assert await _count(s, Task) == 0
        assert await _count(s, Step) == 0
        assert await _count(s, AsrSegment) == 0
        assert await _count(s, TranscriptChunk) == 0
        assert await _count(s, MatchDecision) == 0
        assert await _count(s, RecordingTag) == 0
        # The user's tag itself is theirs, not the recording's.
        assert await _count(s, Tag) == 1
    assert not artifact_dir.exists()


@pytest.mark.asyncio
async def test_delete_recording_cancels_its_runs(authed_app, client, tmp_path):
    """The cascade removes every run, so a worker still running one must be
    told first — exactly as the task delete does for its task."""
    app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        ids = await _full_recording(s, artifact_dir)
        await s.commit()

    r = await client.delete(f"/api/recordings/{ids['recording']}")
    assert r.status_code == 200, r.text
    cancelled = {
        args[1] for args in app.state.redis.published if args[0].endswith("tasks:cancel")
    }
    assert cancelled == {str(ids["first"]), str(ids["second"])}


@pytest.mark.asyncio
async def test_delete_recording_leaves_an_audit_line(authed_app, client, tmp_path, caplog):
    """The task delete's audit rule (vts-om71) holds for the bigger delete:
    who (both identities) and what (the recording and every run)."""
    import logging

    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        ids = await _full_recording(s, artifact_dir)
        await s.commit()

    with caplog.at_level(logging.INFO):
        r = await client.delete(f"/api/recordings/{ids['recording']}")
    assert r.status_code == 200, r.text
    lines = [m for m in caplog.messages if m.startswith("recording.delete ")]
    assert len(lines) == 1, caplog.messages
    line = lines[0]
    assert "via=http" in line and "requested_by=" in line and "acting_as=" in line
    assert f"recording_id={ids['recording']}" in line
    assert str(ids["first"]) in line and str(ids["second"]) in line


@pytest.mark.asyncio
async def test_delete_recording_of_another_user_is_404(authed_app, client, tmp_path):
    _app, factory = authed_app
    other = uuid.uuid4()
    artifact_dir = tmp_path / "theirs"
    _seed_files(artifact_dir)
    async with factory() as s:
        s.add(User(id=other, username="someone-else"))
        await s.flush()
        task = await Repo(s).create_task(
            user_id=other, source_url="https://example.com/x.mp4",
            options={}, artifact_dir=str(artifact_dir),
        )
        await s.commit()
        recording_id = task.recording_id

    r = await client.delete(f"/api/recordings/{recording_id}")
    assert r.status_code == 404

    async with factory() as s:
        assert await s.get(Recording, recording_id) is not None
        assert await _count(s, Task) == 1
    assert _tree(artifact_dir) == [
        "media.m4a", "outputs/summary.md", "outputs/transcript.txt",
    ]


@pytest.mark.asyncio
async def test_delete_recording_leaves_a_directory_another_recording_claims(
    authed_app, client, tmp_path,
):
    """Never rmtree a directory a live recording still points at."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "shared"
    _seed_files(artifact_dir)
    async with factory() as s:
        ids = await _full_recording(s, artifact_dir)
        s.add(Recording(user_id=USER_ID, artifact_dir=str(artifact_dir), title="other"))
        await s.commit()

    r = await client.delete(f"/api/recordings/{ids['recording']}")
    assert r.status_code == 200, r.text

    async with factory() as s:
        assert await _count(s, Recording) == 1
    assert _tree(artifact_dir) == [
        "media.m4a", "outputs/summary.md", "outputs/transcript.txt",
    ]


# ------------------------------------------- what the web UI needs to route


@pytest.mark.asyncio
async def test_a_task_names_its_recording(authed_app, client, tmp_path):
    """The task card's Delete means "delete everything" until the Library
    takes over (Stage 2), so the card must know which recording to delete."""
    _app, factory = authed_app
    async with factory() as s:
        task = await _first_run(s, tmp_path / "rec", listed=False)
        await s.commit()
        task_id, recording_id = task.id, task.recording_id

    r = await client.get(f"/api/tasks/{task_id}")
    assert r.status_code == 200, r.text
    assert r.json()["recording_id"] == str(recording_id)


# ------------------------------------------------------------------- MCP


@pytest.mark.asyncio
async def test_mcp_delete_task_still_deletes_everything(authed_app, tmp_path, monkeypatch):
    """The MCP tool keeps its documented meaning: the recording, every run of
    it and every file go — not just the one run it was named by."""
    from contextlib import asynccontextmanager

    from fastmcp import Client

    import vts.mcp.server as server_mod
    import vts.mcp.tools_registry.tasks as tasks_mod
    from vts.core.config import Settings
    from vts.services.auth import AuthenticatedUser

    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        ids = await _full_recording(s, artifact_dir)
        await s.commit()

    user = AuthenticatedUser(
        id=str(USER_ID), username="tester", requested_by="tester",
        is_admin=False, acting_as="tester",
    )

    async def _auth(_session):
        return user, Settings()

    @asynccontextmanager
    async def _session_cm():
        async with factory() as s:
            yield s

    monkeypatch.setattr(tasks_mod, "mcp_authenticate", _auth)
    monkeypatch.setattr(tasks_mod, "get_db_session_factory", lambda: _session_cm)
    monkeypatch.setattr(tasks_mod, "make_redis", lambda _url: _FakeRedis())

    mcp = server_mod.build_mcp_server()
    async with Client(mcp) as mcp_client:
        result = await mcp_client.call_tool("delete_task", {"task_id": str(ids["first"])})
    assert result.is_error is False

    async with factory() as s:
        assert await _count(s, Recording) == 0
        assert await _count(s, Task) == 0
        assert await _count(s, TranscriptChunk) == 0
    assert not artifact_dir.exists()


@pytest.mark.asyncio
async def test_one_failed_cancel_does_not_skip_the_other_runs(authed_app, tmp_path):
    """Each run is asked to stop on its own: a bus error for one run must not
    leave the next one running while its rows and directory go."""
    from vts.api._helpers.recordings import delete_recording_and_files

    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        ids = await _full_recording(s, artifact_dir)
        await s.commit()

    asked: list = []

    class _FlakyBus:
        async def request_cancel(self, task_id):
            asked.append(task_id)
            if len(asked) == 1:
                raise ConnectionError("redis went away")

    async with factory() as s:
        recording = await s.get(Recording, ids["recording"])
        await delete_recording_and_files(
            s, recording, bus=_FlakyBus(), requested_by="u", acting_as="u", via="test",
        )
    assert sorted(asked) == sorted([ids["first"], ids["second"]])
    async with factory() as s:
        assert await _count(s, Recording) == 0


@pytest.mark.asyncio
async def test_deleting_an_active_older_run_leaves_the_recording_state_alone(
    authed_app, client, tmp_path,
):
    """An older run still going is deleted while a newer run holds the results
    (completed, and the pointer). The recording says `processing` because of
    that older run in this setup; deleting it is no reason to recompute the
    state from the pointer run — only the newest run's deletion does that."""
    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        first = await _first_run(s, artifact_dir, listed=True)
        second = await _second_run(s, first.recording_id, current=True)
        first.status = TaskStatus.running
        recording = await s.get(Recording, first.recording_id)
        recording.state = RecordingState.processing
        await s.commit()
        first_id, second_id, recording_id = first.id, second.id, first.recording_id
        assert recording.source_task_id == second_id

    assert await _delete_tasks(client, first_id) == {str(first_id): "deleted"}

    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording.state == RecordingState.processing
        assert recording.source_task_id == second_id
        assert (await s.scalars(select(Task.id))).all() == [second_id]


# ------------------------------------------------- a delete reaches other tabs


def _status_events(redis, kind: str = "task_status") -> list[tuple[str, str, dict]]:
    """(user_id, task_id, data) of every `kind` event a request published."""
    import json

    events = []
    for args in redis.published:
        if not args[0].endswith("events"):
            continue
        msg = json.loads(args[1])
        if msg.get("event") == kind:
            events.append((msg["user_id"], msg["task_id"], msg["data"]))
    return events


@pytest.mark.asyncio
async def test_deleting_a_run_announces_it_deleted(authed_app, client, tmp_path):
    """A run deleted from its page must leave the list open in another tab:
    the list drops a row whose status leaves Processing, and `deleted` does.
    Not `canceled`: on an open recording page that means the media is gone,
    and a recording that outlives its run keeps its media."""
    app, factory = authed_app
    _artifact_dir, task_id, recording_id = await _unlisted_run_with_segments(
        factory, tmp_path, TaskStatus.failed,
    )

    assert await _delete_tasks(client, task_id) == {str(task_id): "deleted"}

    assert _status_events(app.state.redis) == [
        (str(USER_ID), str(task_id), {"status": "deleted", "recording_id": str(recording_id)}),
    ]


@pytest.mark.asyncio
async def test_deleting_an_unknown_run_announces_nothing(authed_app, client):
    app, _factory = authed_app
    missing = uuid.uuid4()

    assert await _delete_tasks(client, missing) == {str(missing): "not_found"}

    assert _status_events(app.state.redis) == []


@pytest.mark.asyncio
async def test_delete_recording_announces_each_run_deleted(authed_app, client, tmp_path):
    app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        ids = await _full_recording(s, artifact_dir)
        await s.commit()

    r = await client.delete(f"/api/recordings/{ids['recording']}")
    assert r.status_code == 200, r.text

    assert sorted(_status_events(app.state.redis)) == sorted([
        (str(USER_ID), str(ids["first"]), {"status": "deleted", "recording_id": str(ids["recording"])}),
        (str(USER_ID), str(ids["second"]), {"status": "deleted", "recording_id": str(ids["recording"])}),
    ])


@pytest.mark.asyncio
async def test_delete_of_a_recording_without_runs_is_announced(authed_app, client, tmp_path):
    """No run is left to be announced as deleted, so only an event about the
    recording itself reaches the library or its page in another tab."""
    app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        recording_id = (await _first_run(s, artifact_dir, listed=True)).recording_id
        await s.commit()
    async with factory() as s:
        task_id = await s.scalar(select(Task.id).where(Task.recording_id == recording_id))
    assert await _delete_tasks(client, task_id) == {str(task_id): "deleted"}
    # The recording outlived its run: nothing says that it is gone.
    assert _status_events(app.state.redis, "recording_deleted") == []

    r = await client.delete(f"/api/recordings/{recording_id}")
    assert r.status_code == 200, r.text

    assert _status_events(app.state.redis, "recording_deleted") == [
        (str(USER_ID), "", {"recording_id": str(recording_id)}),
    ]


def _patch_mcp(monkeypatch, factory, redis):
    from contextlib import asynccontextmanager

    import vts.mcp.tools_registry.tasks as tasks_mod
    from vts.core.config import Settings
    from vts.services.auth import AuthenticatedUser

    user = AuthenticatedUser(
        id=str(USER_ID), username="tester", requested_by="tester",
        is_admin=False, acting_as="tester",
    )

    async def _auth(_session):
        return user, Settings()

    @asynccontextmanager
    async def _session_cm():
        async with factory() as s:
            yield s

    monkeypatch.setattr(tasks_mod, "mcp_authenticate", _auth)
    monkeypatch.setattr(tasks_mod, "get_db_session_factory", lambda: _session_cm)
    monkeypatch.setattr(tasks_mod, "make_redis", lambda _url: redis)


@pytest.mark.asyncio
async def test_mcp_delete_task_announces_each_run_deleted(authed_app, tmp_path, monkeypatch):
    from fastmcp import Client

    import vts.mcp.server as server_mod

    _app, factory = authed_app
    artifact_dir = tmp_path / "rec"
    _seed_files(artifact_dir)
    async with factory() as s:
        ids = await _full_recording(s, artifact_dir)
        await s.commit()
    redis = _FakeRedis()
    _patch_mcp(monkeypatch, factory, redis)

    async with Client(server_mod.build_mcp_server()) as mcp_client:
        result = await mcp_client.call_tool("delete_task", {"task_id": str(ids["first"])})
    assert result.is_error is False

    assert sorted(_status_events(redis)) == sorted([
        (str(USER_ID), str(ids["first"]), {"status": "deleted", "recording_id": str(ids["recording"])}),
        (str(USER_ID), str(ids["second"]), {"status": "deleted", "recording_id": str(ids["recording"])}),
    ])


@pytest.mark.asyncio
async def test_mcp_delete_of_a_task_without_recording_announces_it(
    authed_app, tmp_path, monkeypatch,
):
    from fastmcp import Client

    import vts.mcp.server as server_mod

    _app, factory = authed_app
    async with factory() as s:
        task = Task(
            user_id=USER_ID, source_url="https://example.com/old.mp4",
            artifact_dir=str(tmp_path / "old"), status=TaskStatus.failed, options={},
        )
        s.add(task)
        await s.commit()
        task_id = str(task.id)
    redis = _FakeRedis()
    _patch_mcp(monkeypatch, factory, redis)

    async with Client(server_mod.build_mcp_server()) as mcp_client:
        result = await mcp_client.call_tool("delete_task", {"task_id": task_id})
    assert result.is_error is False

    assert _status_events(redis) == [
        (str(USER_ID), task_id, {"status": "deleted", "recording_id": None}),
    ]
