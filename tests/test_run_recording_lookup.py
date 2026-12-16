"""One rule for "the recording of a run" and one for "the newest run"
(vts-5w93, vts-6ybt).

Pinned before the copies were folded into the repo's methods, so the fold
is a pure refactor: a linked run that is not the pointer, a legacy run
without the link, a task without a recording, an upsert of a legacy run,
and the newest run where the pointer was cleared.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text

from tests.conftest import _TEST_USER_ID
from vts.api._helpers.recordings import (
    cancel_and_delete_run,
    delete_task,
    rename_recording,
    rename_recording_for_task,
)
from vts.db.models import Recording, RecordingState, Task, TaskStatus
from vts.db.repo import Repo

USER_ID = uuid.UUID(_TEST_USER_ID)


async def _first_run(session, artifact_dir, title="Talk") -> Task:
    repo = Repo(session)
    task = await repo.create_task(
        user_id=USER_ID, source_url="https://example.com/talk.mp4",
        options={}, artifact_dir=str(artifact_dir), source_title=title,
    )
    await repo.set_task_content(task, transcript_path=str(artifact_dir / "t.txt"))
    await repo.upsert_recording_for_task(task)
    task.status = TaskStatus.completed
    await session.flush()
    return task


async def _unlink(session, task) -> None:
    await session.execute(
        text("UPDATE tasks SET recording_id = NULL WHERE id = :id"), {"id": task.id}
    )
    await session.flush()
    await session.refresh(task)


@pytest.mark.asyncio
async def test_a_newer_run_belongs_to_its_recording_before_it_writes(authed_app, tmp_path):
    _app, factory = authed_app
    async with factory() as s:
        first = await _first_run(s, tmp_path)
        recording = await s.get(Recording, first.recording_id)
        newer = await Repo(s).create_task_for_recording(recording, {}, user_id=recording.user_id)
        await s.commit()
        assert recording.source_task_id == first.id
        assert (await Repo(s).recording_for_task(newer.id)).id == recording.id
        # A rename of the newer run reaches the recording too.
        newer.source_title = "Renamed"
        await rename_recording_for_task(s, newer)
        assert recording.title == "Renamed"


@pytest.mark.asyncio
async def test_a_legacy_run_is_found_through_the_pointer(authed_app, tmp_path):
    _app, factory = authed_app
    async with factory() as s:
        first = await _first_run(s, tmp_path)
        recording_id = first.recording_id
        await _unlink(s, first)
        assert first.recording_id is None
        assert (await Repo(s).recording_for_task(first.id)).id == recording_id
        # Upserting the legacy run updates its recording, not a copy.
        again = await Repo(s).upsert_recording_for_task(first)
        assert again.id == recording_id
        assert await s.scalar(select(func.count()).select_from(Recording)) == 1


@pytest.mark.asyncio
async def test_a_task_without_recording_has_none(authed_app, tmp_path):
    _app, factory = authed_app
    async with factory() as s:
        task = Task(
            user_id=USER_ID, source_url="https://example.com/x.mp4",
            artifact_dir=str(tmp_path / "gone"), status=TaskStatus.completed, options={},
        )
        s.add(task)
        await s.flush()
        assert await Repo(s).recording_for_task(task.id) is None
        # Deleting it removes the row and offers its directory, which nothing
        # else claims.
        assert await delete_task(s, task) == tmp_path / "gone"
        assert await s.get(Task, task.id) is None


@pytest.mark.asyncio
async def test_clearing_a_custom_name_takes_the_newest_run_when_the_pointer_is_gone(
    authed_app, tmp_path,
):
    _app, factory = authed_app
    async with factory() as s:
        first = await _first_run(s, tmp_path, title="Old title")
        recording = await s.get(Recording, first.recording_id)
        repo = Repo(s)
        newest = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
        newest.created_at = first.created_at + timedelta(minutes=1)
        newest.source_title = "Newest title"
        recording.source_task_id = None
        await s.flush()

        await rename_recording(s, recording, "")

        assert recording.title == "Newest title"
        assert recording.title_is_custom is False


@pytest.mark.asyncio
async def test_cancelling_the_newest_active_run_settles_by_the_pointer(authed_app, tmp_path):
    """The newest run is cancelled while the pointer run is complete: the
    recording goes back to complete."""
    _app, factory = authed_app
    async with factory() as s:
        first = await _first_run(s, tmp_path)
        recording = await s.get(Recording, first.recording_id)
        repo = Repo(s)
        newest = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
        newest.created_at = first.created_at + timedelta(minutes=1)
        newest.status = TaskStatus.running
        recording.state = RecordingState.processing
        await s.flush()

        assert await cancel_and_delete_run(s, repo, newest) is None

        assert recording.state is RecordingState.complete
        assert await s.get(Task, first.id) is not None
