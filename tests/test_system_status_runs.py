"""Queue, runs and failures of the status command (vts-sf93.11)."""
from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests._db import ensure_pgvector, make_test_engine
from vts.db.base import Base
from vts.db.models import (
    Recording,
    Step,
    StepStatus,
    Task,
    TaskStatus,
    User,
)
from vts.db.repo import Repo
from vts.services.system_status import read_runs

NOW = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
MARKER = "MARKER"


def ago(**delta) -> datetime:
    return NOW - timedelta(**delta)


@pytest.fixture
async def session():
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.fixture
async def user(session) -> User:
    row = User(username=MARKER)
    session.add(row)
    await session.flush()
    return row


async def _recording(session, user) -> Recording:
    row = Recording(user_id=user.id, artifact_dir="/nowhere")
    session.add(row)
    await session.flush()
    return row


async def _task(session, user, status, *, recording=None, **fields) -> Task:
    fields.setdefault("created_at", ago(days=1))
    fields.setdefault("updated_at", fields["created_at"])
    row = Task(
        user_id=user.id,
        status=status,
        recording_id=recording.id if recording else None,
        source_url=f"https://example.com/{MARKER}",
        source_title=MARKER,
        error_message=MARKER,
        artifact_dir="/nowhere",
        **fields,
    )
    session.add(row)
    await session.flush()
    return row


async def _step(session, task, name, status, **fields) -> Step:
    row = Step(task_id=task.id, name=name, status=status, message=MARKER, **fields)
    session.add(row)
    await session.flush()
    return row


async def _segment(session, task, index, *, raw_json) -> None:
    """A segment row as the pipeline writes it: an empty `raw_json` is the
    placeholder of segment_audio, the rest is a transcribed segment."""
    await Repo(session).add_asr_segment(
        recording_id=task.recording_id, task_id=task.id, segment_index=index,
        start_sec=index, end_sec=index + 1, text=MARKER if raw_json else "",
        raw_json=raw_json,
    )


async def _failed(session, user, at, *, step="transcribe_segments", recording=None) -> Task:
    task = await _task(session, user, TaskStatus.failed, recording=recording)
    await _step(session, task, step, StepStatus.failed, finished_at=at)
    return task


async def test_empty_installation(session):
    assert await read_runs(session, now=NOW) == {
        "queue": {"queued": 0, "running": 0, "oldest_queued_at": None},
        "runs": {"last_success_at": None, "failed_since_success": 0, "active": []},
        "failures": [],
    }


async def test_queue_counts_and_the_time_of_the_oldest_wait(session, user):
    # Created long ago and queued again an hour ago: it waits since then.
    await _task(
        session, user, TaskStatus.queued,
        created_at=ago(days=30), updated_at=ago(hours=1),
    )
    await _task(session, user, TaskStatus.queued, created_at=ago(hours=2))
    await _task(session, user, TaskStatus.running)
    await _task(session, user, TaskStatus.waiting)
    for other in (TaskStatus.paused, TaskStatus.awaiting_input, TaskStatus.canceled):
        await _task(session, user, other, created_at=ago(days=60))

    answer = await read_runs(session, now=NOW)

    assert answer["queue"] == {
        "queued": 2, "running": 2,
        "oldest_queued_at": "2026-12-25T10:00:00+00:00",
    }


@pytest.mark.parametrize(("lock", "oldest"), [
    # The open dialog holds the older run: the worker skips it on purpose.
    (timedelta(minutes=1), "2026-12-25T10:00:00+00:00"),
    # Until this very moment is still held, as for dequeue_task.
    (timedelta(0), "2026-12-25T10:00:00+00:00"),
    # An expired lock holds nothing.
    (timedelta(seconds=-1), "2026-12-25T07:00:00+00:00"),
])
async def test_a_queued_run_under_the_edit_lock_does_not_wait(session, user, lock, oldest):
    await _task(
        session, user, TaskStatus.queued, created_at=ago(hours=5),
        edit_lock_until=NOW + lock,
    )
    await _task(session, user, TaskStatus.queued, created_at=ago(hours=2))

    queue = (await read_runs(session, now=NOW))["queue"]

    assert queue == {"queued": 2, "running": 0, "oldest_queued_at": oldest}


async def test_only_locked_runs_are_queued(session, user):
    await _task(session, user, TaskStatus.queued, edit_lock_until=NOW + timedelta(minutes=1))

    queue = (await read_runs(session, now=NOW))["queue"]

    assert queue == {"queued": 1, "running": 0, "oldest_queued_at": None}


async def test_active_runs(session, user):
    working = await _task(session, user, TaskStatus.running, created_at=ago(hours=3))
    await _step(session, working, "download", StepStatus.completed, finished_at=ago(hours=2))
    await _step(
        session, working, "transcribe_segments", StepStatus.running,
        started_at=ago(minutes=5),
    )
    between = await _task(session, user, TaskStatus.waiting, created_at=ago(hours=1))
    await _step(session, between, "download", StepStatus.completed, finished_at=ago(hours=1))

    active = (await read_runs(session, now=NOW))["runs"]["active"]

    assert [{k: v for k, v in run.items() if k != "progress"} for run in active] == [
        {
            "task": str(working.id), "status": "running", "step": "transcribe_segments",
            "step_started_at": "2026-12-25T11:55:00+00:00",
        },
        {"task": str(between.id), "status": "waiting", "step": None, "step_started_at": None},
    ]
    assert all(re.fullmatch("[0-9a-f]{12}", run["progress"]) for run in active)


async def test_progress_changes_when_the_run_gets_on(session, user):
    task = await _task(
        session, user, TaskStatus.running, recording=await _recording(session, user),
    )
    step = await _step(session, task, "transcribe_segments", StepStatus.running)
    other = await _task(
        session, user, TaskStatus.running, recording=await _recording(session, user),
        created_at=ago(hours=1),
    )
    for index in range(3):
        await _segment(session, task, index, raw_json={})
    await _segment(session, other, 0, raw_json={})

    async def progress() -> str:
        active = (await read_runs(session, now=NOW))["runs"]["active"]
        return next(r["progress"] for r in active if r["task"] == str(task.id))

    seen = [await progress()]
    assert await progress() == seen[0]

    await _segment(session, task, 0, raw_json={"text": "a"})
    seen.append(await progress())
    assert await progress() == seen[-1]
    await _segment(session, task, 1, raw_json={"text": "b"})
    seen.append(await progress())
    await _segment(session, other, 0, raw_json={"text": "c"})
    assert await progress() == seen[-1]

    task.summary_progress = {"current": 1, "total": 3}
    await session.flush()
    seen.append(await progress())
    task.summary_progress = {"current": 2, "total": 3}
    await session.flush()
    seen.append(await progress())

    step.attempt = 1
    await session.flush()
    seen.append(await progress())
    step.status = StepStatus.completed
    await session.flush()
    seen.append(await progress())

    await _step(session, task, "merge_transcript", StepStatus.pending)
    seen.append(await progress())

    assert len(set(seen)) == len(seen) == 8


async def test_failed_since_success(session, user):
    a, b, c, d = [await _recording(session, user) for _ in range(4)]
    before = await _failed(session, user, ago(hours=10), recording=a)

    done = await _task(session, user, TaskStatus.completed)
    await _step(session, done, "download", StepStatus.completed, finished_at=ago(hours=8))
    await _step(session, done, "merge_transcript", StepStatus.completed, finished_at=ago(hours=6))
    archived = await _task(session, user, TaskStatus.archived)
    await _step(session, archived, "pack_window_notes", StepStatus.completed, finished_at=ago(hours=5))

    # One run for a recording can read failed; it counts once however many of
    # its steps failed.
    twice = await _failed(session, user, ago(hours=4), recording=b)
    await _step(session, twice, "merge_transcript", StepStatus.failed, finished_at=ago(hours=3))
    once = await _failed(session, user, ago(hours=2), recording=c)
    wrong_link = await _failed(session, user, ago(hours=1), step="download", recording=d)

    answer = await read_runs(session, now=NOW)

    assert answer["runs"]["last_success_at"] == "2026-12-25T07:00:00+00:00"
    assert answer["runs"]["failed_since_success"] == 2
    assert [(f["task"], f["step"], f["at"]) for f in answer["failures"]] == [
        (str(wrong_link.id), "download", "2026-12-25T11:00:00+00:00"),
        (str(once.id), "transcribe_segments", "2026-12-25T10:00:00+00:00"),
        (str(twice.id), "merge_transcript", "2026-12-25T09:00:00+00:00"),
        (str(before.id), "transcribe_segments", "2026-12-25T02:00:00+00:00"),
    ]


async def test_without_a_success_every_failure_counts_however_old(session, user):
    await _failed(session, user, ago(days=40))
    await _failed(session, user, ago(days=1))

    answer = await read_runs(session, now=NOW)

    assert answer["runs"]["failed_since_success"] == 2
    assert len(answer["failures"]) == 1


@pytest.mark.parametrize(("steps", "success"), [
    # Ran to its end, then archived.
    ([("download", StepStatus.completed), ("pack_window_notes", StepStatus.completed)], True),
    # No summary was ordered: the step is skipped, and finished all the same.
    ([("download", StepStatus.completed), ("pack_window_notes", StepStatus.skipped)], True),
    # Archived after a failure.
    ([("pack_window_notes", StepStatus.completed), ("summarize_final", StepStatus.failed)], False),
    # Archived after a crash that left its step as it was.
    ([("pack_window_notes", StepStatus.completed), ("summarize_final", StepStatus.running)], False),
    ([("pack_window_notes", StepStatus.completed), ("summarize_final", StepStatus.pending)], False),
    # Archived from awaiting_input: the later steps have no rows yet.
    ([("download", StepStatus.completed), ("match_speakers", StepStatus.completed)], False),
])
async def test_an_archived_run_is_a_success_only_if_it_reached_its_end(
    session, user, steps, success,
):
    task = await _task(session, user, TaskStatus.archived)
    for name, status in steps:
        done = status not in (StepStatus.pending, StepStatus.running)
        await _step(session, task, name, status, finished_at=ago(hours=1) if done else None)

    runs = (await read_runs(session, now=NOW))["runs"]

    assert runs["last_success_at"] == ("2026-12-25T11:00:00+00:00" if success else None)


@pytest.mark.parametrize("status", [TaskStatus.completed, TaskStatus.archived])
async def test_a_run_with_only_skipped_steps_is_no_success(session, user, status):
    task = await _task(session, user, status)
    for name in ("download", "pack_window_notes"):
        await _step(session, task, name, StepStatus.skipped)

    runs = (await read_runs(session, now=NOW))["runs"]

    assert runs["last_success_at"] is None


async def test_a_failure_without_a_failed_step_counts(session, user):
    task = await _task(session, user, TaskStatus.failed, updated_at=ago(minutes=30))
    await _step(session, task, "download", StepStatus.completed, finished_at=ago(hours=1))

    answer = await read_runs(session, now=NOW)

    assert answer["failures"] == [
        {"task": str(task.id), "step": None, "at": "2026-12-25T11:30:00+00:00"},
    ]
    assert answer["runs"]["failed_since_success"] == 1


async def test_failures_are_limited(session, user):
    tasks = [await _failed(session, user, ago(minutes=i)) for i in range(51)]
    old = await _failed(session, user, ago(days=8))

    answer = await read_runs(session, now=NOW)

    assert [f["task"] for f in answer["failures"]] == [str(t.id) for t in tasks[:50]]
    assert str(old.id) not in json.dumps(answer["failures"])
    assert answer["runs"]["failed_since_success"] == 52


async def test_nothing_of_the_content_is_in_the_answer(session, user):
    running = await _task(
        session, user, TaskStatus.running, recording=await _recording(session, user),
        summary_progress={"current": 1, "total": 2, "note": MARKER},
    )
    await _step(session, running, "transcribe_segments", StepStatus.running)
    await _segment(session, running, 0, raw_json={"text": MARKER})
    failed = await _failed(session, user, ago(hours=1))
    await session.execute(update(Task).values(options={"prompt": MARKER}))

    answer = await read_runs(session, now=NOW)

    assert [r["task"] for r in answer["runs"]["active"]] == [str(running.id)]
    assert [f["task"] for f in answer["failures"]] == [str(failed.id)]
    assert MARKER not in json.dumps(answer)
