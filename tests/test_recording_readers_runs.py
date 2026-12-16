"""Readers stop assuming one task per recording (vts-6ybt).

A recording may have several runs. `tasks.recording_id` names the recording
of ANY run; `recordings.source_task_id` names only the run whose results are
current, and is NULL between the deletion of that run and the next run that
writes results. A reader that goes from a task to its recording through
`source_task_id` therefore misses every other run.

Two shapes, both with an older run that failed:

- `newer_completed`: the newer run completed and its results are current
  (the pointer is on it);
- `pointer_null_queued`: the current run was deleted (pointer NULL) and a
  newer run is queued;
- `newer_running`: the older run's results are still current (pointer on it,
  here completed rather than failed) while a newer run is running.
"""
from __future__ import annotations

import math
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests._db import ensure_pgvector, make_test_engine
from vts.api._helpers.recordings import rename_recording, rename_recording_for_task
from vts.db.base import Base
from vts.db.models import Recording, RecordingState, Task, TaskStatus, TranscriptChunk, User
from vts.db.repo import RecordingFilters, Repo
from vts.services.corpus_search import search_chunks

_USER = uuid.UUID("00000000-0000-0000-0000-0000000006c1")
_DIMS = 1024


@pytest.fixture
async def factory():
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    f = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with f() as s:
        s.add(User(id=_USER, username="runs-owner"))
        await s.commit()
    yield f
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _two_runs(s: AsyncSession, tmp_path: Path, shape: str):
    """(recording, older run, newer run) in the given shape, committed.

    Built by setting columns directly, so the setup does not go through the
    readers under test.
    """
    repo = Repo(s)
    old = await repo.create_task(
        user_id=_USER, source_url="https://example.com/a.mp4",
        options={"language": "ru"}, artifact_dir=str(tmp_path / "a"),
        source_title="Talk a",
    )
    old.created_at = datetime.now(timezone.utc) - timedelta(hours=1)
    old.status = TaskStatus.failed
    recording = await s.get(Recording, old.recording_id)
    recording.state = RecordingState.incomplete
    recording.transcript_path = str(tmp_path / "a" / "outputs" / "transcript.txt")
    recording.listed_at = datetime.now(timezone.utc) - timedelta(minutes=30)
    await s.flush()

    # A failed run blocks a new one, so the older run is finished first; the
    # shapes below set the statuses they are about.
    old.status = TaskStatus.completed
    await s.flush()
    new = await repo.create_task_for_recording(recording, {"language": "de"}, user_id=recording.user_id)
    if shape == "newer_completed":
        new.status = TaskStatus.completed
        recording.source_task_id = new.id
        recording.state = RecordingState.complete
    elif shape == "pointer_null_queued":
        recording.source_task_id = None
    elif shape == "newer_running":
        old.status = TaskStatus.completed
        recording.state = RecordingState.complete
        new.status = TaskStatus.running
    else:  # pragma: no cover - test typo guard
        raise AssertionError(shape)
    await s.commit()
    return recording, old, new


_SHAPES = ["newer_completed", "pointer_null_queued", "newer_running"]


# --- task -> recording ----------------------------------------------------


@pytest.mark.parametrize("shape", _SHAPES)
async def test_recording_for_task_finds_the_recording_of_every_run(factory, tmp_path, shape):
    async with factory() as s:
        recording, old, new = await _two_runs(s, tmp_path, shape)
    async with factory() as s:
        repo = Repo(s)
        assert (await repo.recording_for_task(old.id)).id == recording.id
        assert (await repo.recording_for_task(new.id)).id == recording.id
        assert (await repo.recording_for_user_task(_USER, old.id)).id == recording.id
        assert (await repo.recording_for_user_task(_USER, new.id)).id == recording.id
        assert await repo.recording_for_user_task(uuid.uuid4(), new.id) is None


@pytest.mark.parametrize("shape", _SHAPES)
async def test_recordings_for_tasks_maps_both_runs(factory, tmp_path, shape):
    async with factory() as s:
        recording, old, new = await _two_runs(s, tmp_path, shape)
    async with factory() as s:
        found = await Repo(s).recordings_for_tasks([old.id, new.id])
        assert {k: v.id for k, v in found.items()} == {
            old.id: recording.id, new.id: recording.id,
        }


@pytest.mark.parametrize("shape", _SHAPES)
async def test_a_second_run_writes_its_content_to_the_recording(factory, tmp_path, shape):
    """The pipeline's content setters resolve the recording of the RUN."""
    async with factory() as s:
        recording, _old, new = await _two_runs(s, tmp_path, shape)
    transcript = str(tmp_path / "a" / "outputs" / "transcript-run2.txt")
    entry = {"source": "user", "id": "p1", "name": "P1",
             "path": str(tmp_path / "a" / "outputs" / "p1.md"), "status": "completed"}
    async with factory() as s:
        repo = Repo(s)
        task = await s.get(Task, new.id)
        await repo.set_task_content(task, transcript_path=transcript)
        await repo.set_task_prompt_results(task, [entry])
        await repo.set_detected_language(task, "german", 0.9)
        await s.commit()
    async with factory() as s:
        rec = await s.get(Recording, recording.id)
        assert rec.transcript_path == transcript
        assert rec.prompt_results == [entry]
        assert rec.language == "de"


@pytest.mark.parametrize("shape", _SHAPES)
async def test_task_list_tag_filter_matches_every_run(factory, tmp_path, shape):
    async with factory() as s:
        recording, old, new = await _two_runs(s, tmp_path, shape)
        await Repo(s).set_recording_tags(await s.get(Recording, recording.id), ["work"])
        await s.commit()
    async with factory() as s:
        repo = Repo(s)
        page = await repo.list_tasks_page(_USER, limit=10, tags=["work"])
        assert [t.id for t in page] == [new.id, old.id]
        assert await repo.count_tasks_page(_USER, tags=["work"]) == 2


@pytest.mark.parametrize("shape", _SHAPES)
async def test_recording_task_filters_match_any_run(factory, tmp_path, shape):
    async with factory() as s:
        recording, old, new = await _two_runs(s, tmp_path, shape)
    async with factory() as s:
        repo = Repo(s)
        for ids in ([old.id], [new.id]):
            only = RecordingFilters(task_ids=ids)
            assert [r.id for r in await repo.list_recordings(_USER, filters=only)] == [recording.id]
            assert await repo.count_recordings(_USER, filters=only) == 1
            without = RecordingFilters(exclude_task_ids=ids)
            assert await repo.list_recordings(_USER, filters=without) == []
            assert await repo.count_recordings(_USER, filters=without) == 0
        unrelated = RecordingFilters(exclude_task_ids=[uuid.uuid4()])
        assert [r.id for r in await repo.list_recordings(_USER, filters=unrelated)] == [recording.id]


def _vec(near: float) -> list[float]:
    return [near, math.sqrt(1.0 - near * near)] + [0.0] * (_DIMS - 2)


@pytest.mark.parametrize("shape", _SHAPES)
async def test_corpus_search_task_filter_matches_any_run(factory, tmp_path, shape):
    async with factory() as s:
        recording, old, new = await _two_runs(s, tmp_path, shape)
        s.add(TranscriptChunk(
            recording_id=recording.id, user_id=_USER, chunk_index=0, text="passage",
            start_sec=0.0, end_sec=30.0, speakers=["SPEAKER_00"],
            embedding=_vec(0.9), embedding_model="bge-m3",
        ))
        await s.commit()
    query = [1.0, 0.0] + [0.0] * (_DIMS - 2)
    async with factory() as s:
        for ids in ([old.id], [new.id]):
            hits = await search_chunks(s, _USER, query, threshold=0.5, task_ids=ids)
            assert [(h.recording_id, h.text) for h in hits] == [(recording.id, "passage")]
        assert await search_chunks(s, _USER, query, threshold=0.5, task_ids=[uuid.uuid4()]) == []


# --- recording state: the newest run drives it ---------------------------


@pytest.mark.parametrize("shape", _SHAPES)
async def test_the_newest_run_moves_the_recording_state(factory, tmp_path, shape):
    async with factory() as s:
        recording, _old, new = await _two_runs(s, tmp_path, shape)
    async with factory() as s:
        repo = Repo(s)
        await repo.set_task_status(await s.get(Task, new.id), TaskStatus.running)
        await s.commit()
    async with factory() as s:
        assert (await s.get(Recording, recording.id)).state == RecordingState.processing
        await Repo(s).set_task_status(await s.get(Task, new.id), TaskStatus.completed)
        await s.commit()
    async with factory() as s:
        assert (await s.get(Recording, recording.id)).state == RecordingState.complete


@pytest.mark.parametrize("status", [TaskStatus.failed, TaskStatus.canceled, TaskStatus.archived])
async def test_an_older_run_does_not_move_the_state_of_a_newer_ones_results(
    factory, tmp_path, status,
):
    async with factory() as s:
        recording, old, _new = await _two_runs(s, tmp_path, "newer_completed")
    async with factory() as s:
        await Repo(s).set_task_status(await s.get(Task, old.id), status)
        await Repo(s).set_task_status_by_id(old.id, status)
        await s.commit()
    async with factory() as s:
        assert (await s.get(Recording, recording.id)).state == RecordingState.complete


async def test_an_older_run_archived_leaves_a_running_newer_run_processing(factory, tmp_path):
    async with factory() as s:
        recording, old, new = await _two_runs(s, tmp_path, "pointer_null_queued")
        rec = await s.get(Recording, recording.id)
        rec.state = RecordingState.processing
        await s.commit()
    async with factory() as s:
        await Repo(s).set_task_status(await s.get(Task, old.id), TaskStatus.archived)
        await s.commit()
    async with factory() as s:
        assert (await s.get(Recording, recording.id)).state == RecordingState.processing


# --- names -----------------------------------------------------------------


async def test_renaming_a_run_that_is_not_current_renames_its_recording(factory, tmp_path):
    async with factory() as s:
        recording, _old, new = await _two_runs(s, tmp_path, "pointer_null_queued")
    async with factory() as s:
        task = await s.get(Task, new.id)
        task.source_title = "Renamed run"
        await rename_recording_for_task(s, task)
        await s.commit()
    async with factory() as s:
        assert (await s.get(Recording, recording.id)).title == "Renamed run"


async def test_clearing_a_recording_name_with_no_current_run_uses_the_latest_run(
    factory, tmp_path,
):
    async with factory() as s:
        recording, _old, _new = await _two_runs(s, tmp_path, "pointer_null_queued")
    async with factory() as s:
        rec = await s.get(Recording, recording.id)
        await rename_recording(s, rec, "Custom")
        await rename_recording(s, rec, "")
        await s.commit()
    async with factory() as s:
        rec = await s.get(Recording, recording.id)
        assert (rec.title, rec.title_is_custom) == ("Talk a", False)
