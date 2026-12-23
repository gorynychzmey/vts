"""Deleting a recording while a worker writes its files leaves none (vts-4hcf)."""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_worker_pool import FakeBus, factory  # noqa: F401 - fixture
from vts.api._helpers.recordings import (
    delete_recording_and_files,
    delete_task,
    remove_files_of_deleted_run,
)
from vts.db.models import Recording, Task, TaskStatus
from vts.db.repo import Repo
from vts.worker.main import WorkerPool


class _Bus(FakeBus):
    async def publish_event(self, **kwargs) -> None:
        return None


class _LateWriter:
    """A step in a thread: a cancel ends it only after its last chunk."""

    settings = SimpleNamespace()

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.started = asyncio.Event()
        self.finish = asyncio.Event()

    def _write(self, name: str) -> None:
        target = self.directory / "transcripts" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("text")

    async def process_task(self, task_id: uuid.UUID) -> None:
        self._write("chunk-0.json")
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await self.finish.wait()
            self._write("chunk-1.json")
            raise


async def _seed(factory, directory: Path, *, listed: bool = False) -> tuple[uuid.UUID, uuid.UUID]:  # noqa: F811
    from vts.db.models import utcnow

    async with factory() as session:
        user = await Repo(session).get_or_create_user("pool@example.com")
        await session.flush()
        recording = Recording(
            user_id=user.id, title="r", source_url="u", artifact_dir=str(directory),
            listed_at=utcnow() if listed else None,
        )
        session.add(recording)
        await session.flush()
        task = Task(
            user_id=user.id, source_url="u", status=TaskStatus.queued, options={},
            artifact_dir=str(directory), recording_id=recording.id,
        )
        session.add(task)
        await session.commit()
        return recording.id, task.id


async def _drain(pool: WorkerPool) -> None:
    for _ in range(200):
        await pool.watch_cancels()
        await pool.reap()
        if pool.active_count == 0:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the run was never reaped")


async def _delete_mid_step(factory, tmp_path, *, claimed_by=None, shutdown=False) -> Path:  # noqa: F811
    directory = tmp_path / "artifacts" / "rec"
    recording_id, _task_id = await _seed(factory, directory)
    bus, processor = _Bus(), _LateWriter(directory)
    pool = WorkerPool(session_factory=factory, bus=bus, processor=processor, max_active=1)
    await pool.admit()
    await asyncio.wait_for(processor.started.wait(), 5)
    if claimed_by is not None:
        await _seed(factory, claimed_by)
    async with factory() as session:
        await delete_recording_and_files(
            session, await session.get(Recording, recording_id),
            bus=bus, requested_by="u", acting_as="u", via="test",
        )
    processor.finish.set()
    await (pool.cancel_all() if shutdown else _drain(pool))
    return directory


@pytest.mark.asyncio
async def test_what_the_worker_writes_after_the_delete_goes_too(factory, tmp_path):  # noqa: F811
    directory = await _delete_mid_step(factory, tmp_path)
    assert not directory.exists()
    assert directory.parent.is_dir()


@pytest.mark.asyncio
async def test_a_worker_that_stops_before_the_reap_cleans_up_too(factory, tmp_path):  # noqa: F811
    assert not (await _delete_mid_step(factory, tmp_path, shutdown=True)).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("kept", ["run", "recording", "nothing named"])
async def test_nothing_goes_while_the_run_or_its_recording_exists(factory, tmp_path, kept):  # noqa: F811
    """Also when their rows name another directory by now (moved artifacts)."""
    recording_id, task_id = await _seed(factory, tmp_path / "moved")
    old = tmp_path / "old"
    old.mkdir()
    async with factory() as session:
        removed = await remove_files_of_deleted_run(
            session,
            task_id if kept == "run" else uuid.uuid4(),
            recording_id if kept == "recording" else None,
            "" if kept == "nothing named" else str(old),
        )
    assert not removed and old.is_dir()


@pytest.mark.asyncio
async def test_a_directory_somebody_else_uses_stays(factory, tmp_path):  # noqa: F811
    shared = tmp_path / "artifacts" / "rec"
    await _delete_mid_step(factory, tmp_path, claimed_by=shared)
    assert (shared / "transcripts" / "chunk-1.json").is_file()


@pytest.mark.asyncio
async def test_deleting_only_the_run_keeps_the_recordings_files(factory, tmp_path):  # noqa: F811
    directory = tmp_path / "artifacts" / "rec"
    _recording_id, task_id = await _seed(factory, directory, listed=True)
    bus, processor = _Bus(), _LateWriter(directory)
    pool = WorkerPool(session_factory=factory, bus=bus, processor=processor, max_active=1)
    await pool.admit()
    await asyncio.wait_for(processor.started.wait(), 5)
    async with factory() as session:
        assert await delete_task(session, await session.get(Task, task_id)) is None
        await session.commit()
    await bus.request_cancel(task_id)
    processor.finish.set()
    await _drain(pool)
    assert (directory / "transcripts" / "chunk-0.json").is_file()
