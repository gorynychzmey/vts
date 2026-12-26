"""Editing an unfinished run in place (vts-6ybt, Stage 3b Task 2).

The reprocess dialog on a recording whose run is not finished edits that run
rather than starting a new one. It holds the run's edit lock; the worker turns
a lock on a running run into a pause between steps, and a Start pressed while
a step runs is stored as `pending_edit` and applied at the next boundary. The
current step is never interrupted.

Applying an edit: when the start stage is earlier than the run's position (the
stage of its first step not yet done), what the run computed from there on is
kept in a version and cleared, and those steps run again; otherwise the new
settings simply apply to the steps still to come.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from sqlalchemy import select, text

from tests.test_edit_lock import _CapturingRedis
from tests.test_process_task_deleted_midflight import _make_processor
from tests.test_reprocess_start import (  # noqa: F401 - _wire_redis is an autouse fixture
    BASE_OPTIONS,
    MEMO,
    NOTE,
    USER_ID,
    _seed,
    _stage,
    _start,
    _versions,
    _wire_redis,
    _write,
)
from tests.test_rerun_lifecycle import (
    _fail_a_rerun_from_transcription,
    _files,
    _rows,
)
from vts.db.models import (
    AsrSegment,
    Prompt,
    Recording,
    Step,
    StepStatus,
    Task,
    TaskStatus,
    User,
    utcnow,
)
from vts.db.repo import Repo
from vts.pipeline.processor import TaskProcessor

WITH_NOTE = [
    {"source": "system", "id": "summary"},
    {"source": "user", "id": MEMO},
    {"source": "user", "id": NOTE},
]


@pytest.fixture(autouse=True)
def _no_embeddings(monkeypatch):
    """Restoring a version re-indexes; no embedding service in tests."""
    monkeypatch.setattr("vts.services.indexing._embedding_model", lambda settings: "")


@pytest.fixture
def redis(authed_app):
    """Overrides the plain fake `_wire_redis` installs: this one keeps flags
    and publishes, so pause flags and queue wakeups can be asserted."""
    app, _factory = authed_app
    fake = _CapturingRedis()
    app.state.redis = fake
    return fake


class _Bus:
    """The worker's bus: pause flags, events, queue wakeups, in memory."""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.queued = 0
        self.paused: set[uuid.UUID] = set()
        self.cleared_before_notify: list[bool] = []

    async def publish_event(self, **kwargs) -> None:
        self.events.append(kwargs)

    async def is_pause_requested(self, task_id) -> bool:
        return task_id in self.paused

    async def clear_pause_request(self, task_id) -> None:
        self.paused.discard(task_id)

    async def clear_cancel_request(self, task_id) -> None:
        return None

    async def notify_queued(self) -> None:
        self.queued += 1
        # admit parks a dequeued run whose pause flag is still up.
        self.cleared_before_notify.append(not self.paused)

    def statuses(self) -> list[str]:
        return [e["data"]["status"] for e in self.events if e["event"] == "task_status"]


def _processor(factory, tmp_path, monkeypatch, bus: _Bus) -> TaskProcessor:
    proc = _make_processor(factory, bus, tmp_path)
    proc.settings.delivery_max_attempts = 3
    proc.lanes = type("L", (), {"slot": staticmethod(lambda *a, **k: contextlib.nullcontext())})()

    async def _no_push(session, user_id, payload) -> None:
        return None

    async def _passthrough_clone(self, session, repo, task, task_id):
        return task

    monkeypatch.setattr(proc._ctx, "send_push_safe", _no_push)
    monkeypatch.setattr(TaskProcessor, "_try_donor_clone", _passthrough_clone)
    return proc


# What the fake steps write: the real steps' outputs, so a clearing sees them.
STEP_OUTPUT = {
    "transcribe_segments": "asr/segments_raw.json",
    "merge_transcript": "outputs/transcript.txt",
}


def _fake_steps(
    monkeypatch, names: list[str], during: dict[str, Callable[[], Awaitable[None]]],
    root: Path | None = None,
) -> list[str]:
    """The processor walks `names`. Each step is marked running, runs its
    `during` hook (the user acting while the step works), writes its output
    (`STEP_OUTPUT`) when `root` is given, and completes. A completed step is
    skipped, as the real `_run_step` skips one whose output is there. Returns
    the names of the steps that ran to the end, in order."""
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: list(names))
    finished: list[str] = []

    async def _run_step(
        self, session, repo, task_id, user_id, step_name, dirs, logger, task_options, **kw,
    ):
        step = await repo.upsert_step(task_id, step_name)
        if step.status == StepStatus.completed:
            return
        await repo.set_step_status(step, StepStatus.running)
        await session.commit()
        if step_name in during:
            await during[step_name]()
        if root is not None and step_name in STEP_OUTPUT:
            _write(root, STEP_OUTPUT[step_name], f"by {step_name}")
        finished.append(step_name)
        await repo.set_step_status(step, StepStatus.completed)
        await session.commit()

    monkeypatch.setattr(TaskProcessor, "_run_step", _run_step)
    return finished


async def _run(factory, run_id) -> Task:
    async with factory() as session:
        return await session.scalar(
            select(Task).where(Task.id == run_id).execution_options(populate_existing=True)
        )


async def _steps(factory, run_id) -> dict[str, str]:
    async with factory() as session:
        rows = (await session.scalars(select(Step).where(Step.task_id == run_id))).all()
        return {row.name: row.status.value for row in rows}


async def _pending_edit_is_sql_null(factory, run_id) -> bool:
    async with factory() as session:
        return await session.scalar(
            text("SELECT pending_edit IS NULL FROM tasks WHERE id = :id"), {"id": run_id}
        )


async def _set(factory, run_id, *, status=None, steps: dict[str, StepStatus] | None = None, **cols):
    async with factory() as session:
        run = await session.get(Task, run_id)
        if status is not None:
            run.status = TaskStatus(status)
        for name, value in cols.items():
            setattr(run, name, value)
        for name, step_status in (steps or {}).items():
            step = await Repo(session).upsert_step(run_id, name)
            step.status = step_status
        await session.commit()


def _redis_bus(fake):
    """The real bus over the app's fake Redis: the worker sees the flags the
    API sets."""
    from vts.core.config import get_settings
    from vts.services.redis_bus import RedisBus

    return RedisBus(fake, get_settings())


def _flags(fake, run_id) -> set[str]:
    """Which of pause / cancel are up for the run."""
    prefix = f"{_flag_prefix()}task:{run_id}:"
    return {key[len(prefix):] for key in fake.store if key.startswith(prefix)}


def _status_events(fake, run_id) -> list[dict]:
    return [data for task_id, data in fake.status_events() if task_id == str(run_id)]


def _flag_prefix() -> str:
    from vts.core.config import get_settings

    return get_settings().redis_prefix


async def _lock(client, run_id) -> dict:
    resp = await client.post(f"/api/tasks/{run_id}/edit-lock")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _edit(client, rec_id, *, token, options, start_stage, resend=True):
    return await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": options, "start_stage": start_stage, "resend": resend,
        "lock_token": token,
    })


async def _dequeue(factory):
    async with factory() as session:
        got = await Repo(session).dequeue_task()
        await session.commit()
        return got


async def _queued_first_run(factory, root: Path) -> tuple[uuid.UUID, uuid.UUID]:
    """A recording's first run, queued, nothing done yet."""
    _write(root, "media/audio.original.m4a", b"audio")
    async with factory() as session:
        if await session.get(User, USER_ID) is None:
            session.add(User(id=USER_ID, username=f"u-{USER_ID.hex[:6]}"))
            await session.flush()
        for prompt_id, name in ((MEMO, "Memo"), (NOTE, "Note")):
            if await session.get(Prompt, uuid.UUID(prompt_id)) is None:
                session.add(Prompt(
                    id=uuid.UUID(prompt_id), user_id=USER_ID, name=name, system_prompt=name,
                ))
        await session.flush()
        task = await Repo(session).create_task(
            user_id=USER_ID, source_url="https://example.com/talk",
            options=dict(BASE_OPTIONS), artifact_dir=str(root),
        )
        await session.commit()
        return task.id, task.recording_id


TRANSCRIPTION_DONE = {
    "detect_language": StepStatus.completed,
    "transcribe_segments": StepStatus.completed,
    "diarize": StepStatus.completed,
    "merge_transcript": StepStatus.completed,
}


async def _paused_rerun_from_transcription(factory, root, *, status="paused"):
    """A rerun from Transcription that transcribed and merged, then stopped.
    Returns (rec_id, run_id)."""
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    _write(root, "asr/segments_raw.json", json.dumps({"segments": ["rerun"]}))
    _write(root, "outputs/transcript.json", json.dumps({"entries": [{"text": "rerun words"}]}))
    _write(root, "outputs/transcript.txt", "rerun words")
    _write(root, "outputs/diarization.json", json.dumps({"segments": ["rerun"]}))
    async with factory() as session:
        session.add(AsrSegment(
            recording_id=rec_id, task_id=run.id, segment_index=0, start_sec=0.0,
            end_sec=10.0, text="rerun", raw_json={}, payload=None,
        ))
        recording = await session.get(Recording, rec_id)
        recording.transcript_path = str(root / "outputs/transcript.txt")
        await session.commit()
    await _set(factory, run.id, status=status, steps=TRANSCRIPTION_DONE)
    return rec_id, run.id


# --- the worker honours the lock ----------------------------------------------


@pytest.mark.asyncio
async def test_lock_on_running_task_pauses_at_the_step_boundary(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    run_id, _rec = await _queued_first_run(factory, tmp_path / "art")
    bus = _Bus()
    held: dict = {}

    async def _take_lock() -> None:
        held.update(await _lock(client, run_id))
        assert held["mode"] == "running"

    finished = _fake_steps(
        monkeypatch, ["transcribe_segments", "merge_transcript"],
        {"transcribe_segments": _take_lock},
    )

    await _processor(factory, tmp_path, monkeypatch, bus).process_task(run_id)

    assert finished == ["transcribe_segments"]
    assert await _steps(factory, run_id) == {"transcribe_segments": "completed"}
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.paused
    assert run.paused_for_edit is True
    # The dialog still holds its lock.
    assert run.edit_lock_token == uuid.UUID(held["token"])
    assert bus.statuses() == ["running", "paused"]


@pytest.mark.asyncio
async def test_user_pause_and_edit_lock_together_the_user_pause_wins(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Both at one boundary: the run pauses, but not for the dialog, so
    closing the dialog unchanged leaves it paused, as the user asked. The
    pause goes through the real endpoint: status and flag."""
    _app, factory = authed_app
    run_id, _rec = await _queued_first_run(factory, tmp_path / "art")

    async def _lock_and_pause() -> None:
        await _lock(client, run_id)
        resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run_id)]})
        assert resp.json()["results"] == {str(run_id): "paused"}

    _fake_steps(
        monkeypatch, ["transcribe_segments", "merge_transcript"],
        {"transcribe_segments": _lock_and_pause},
    )

    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run_id)

    run = await _run(factory, run_id)
    assert run.status == TaskStatus.paused
    assert run.paused_for_edit is False
    assert _flags(redis, run_id) == set()


@pytest.mark.asyncio
async def test_an_expired_lock_does_not_pause(authed_app, tmp_path, monkeypatch):
    from datetime import timedelta

    _app, factory = authed_app
    run_id, _rec = await _queued_first_run(factory, tmp_path / "art")
    await _set(
        factory, run_id, edit_lock_token=uuid.uuid4(),
        edit_lock_until=utcnow() - timedelta(seconds=1),
    )
    bus = _Bus()
    finished = _fake_steps(monkeypatch, ["transcribe_segments", "merge_transcript"], {})

    await _processor(factory, tmp_path, monkeypatch, bus).process_task(run_id)

    assert finished == ["transcribe_segments", "merge_transcript"]
    assert (await _run(factory, run_id)).status == TaskStatus.completed


# --- Start on a running run: pending, applied at the boundary -----------------


@pytest.mark.asyncio
async def test_pending_edit_on_running_task_applies_at_boundary_without_interrupting(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Review Focus 2, start EARLIER than the step running: the step finishes,
    then the run restarts from the start stage. What it computed is kept in
    a version, not thrown away."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    bus = _Bus()
    answers: list = []

    async def _edit_while_merging() -> None:
        held = await _lock(client, run.id)
        resp = await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
        )
        answers.append((resp.status_code, resp.json()))
        stored = await _run(factory, run.id)
        # Stored only: the step keeps running, nothing is cleared yet.
        assert stored.status == TaskStatus.running
        assert stored.pending_edit == {
            "options": {**BASE_OPTIONS, "language": "en"},
            "start_stage": "transcription", "resend": True,
        }
        assert stored.options["language"] is None

    finished = _fake_steps(
        monkeypatch,
        ["detect_language", "transcribe_segments", "merge_transcript", "summarize_final"],
        {"merge_transcript": _edit_while_merging},
        root=root,
    )

    await _processor(factory, tmp_path, monkeypatch, bus).process_task(run.id)

    assert answers == [(202, {"applied": False, "pending": True})]
    # merge_transcript was not interrupted: it ran to its end.
    assert finished == ["detect_language", "transcribe_segments", "merge_transcript"]
    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.queued
    assert stored.options["language"] == "en"
    assert await _pending_edit_is_sql_null(factory, run.id)
    steps = await _steps(factory, run.id)
    assert steps["detect_language"] == "pending"
    assert steps["transcribe_segments"] == "pending"
    assert steps["merge_transcript"] == "pending"
    assert steps["download"] == "completed"
    # Cleared from Transcription on, and kept in the edit's version.
    assert not (root / "outputs/transcript.txt").exists()
    assert not (root / "asr/segments_raw.json").exists()
    edit_version = _versions(root)[-1]
    manifest = json.loads((edit_version / "manifest.json").read_text())
    assert manifest["reason"] == f"edit-{run.id}"
    assert (edit_version / "outputs/transcript.txt").read_text() == "by merge_transcript"
    assert (edit_version / "asr/segments_raw.json").read_text() == "by transcribe_segments"
    assert bus.statuses() == ["running", "queued"]
    assert bus.queued == 1
    assert bus.paused == set()
    assert bus.cleared_before_notify == [True]
    # Not held back by a lock: the worker takes it at once.
    assert await _dequeue(factory) == run.id


@pytest.mark.asyncio
async def test_pending_edit_starting_later_than_the_step_continues(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Review Focus 2, start LATER: the transcription that was running is kept
    and the run goes on with the new settings."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    bus = _Bus()
    answers: list = []

    async def _edit_while_transcribing() -> None:
        held = await _lock(client, run.id)
        resp = await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
        )
        answers.append((resp.status_code, resp.json()))

    finished = _fake_steps(
        monkeypatch,
        ["transcribe_segments", "merge_transcript", "summarize_final"],
        {"transcribe_segments": _edit_while_transcribing},
        root=root,
    )

    await _processor(factory, tmp_path, monkeypatch, bus).process_task(run.id)

    assert answers == [(202, {"applied": False, "pending": True})]
    assert finished == ["transcribe_segments"]
    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.queued
    assert stored.options["prompts"] == WITH_NOTE
    assert stored.options["start_stage"] == "transcription"
    assert await _pending_edit_is_sql_null(factory, run.id)
    steps = await _steps(factory, run.id)
    assert steps["transcribe_segments"] == "completed"
    assert (root / "asr/segments_raw.json").read_text() == "by transcribe_segments"
    # No version beyond the run's base: nothing was cleared.
    assert [v.name for v in _versions(root)] == [run.options["base_version"]]

    # The worker picks it up again and finishes with the new settings.
    finished.clear()
    await _processor(factory, tmp_path, monkeypatch, bus).process_task(run.id)
    assert finished == ["merge_transcript", "summarize_final"]
    assert (await _run(factory, run.id)).status == TaskStatus.completed


@pytest.mark.asyncio
async def test_pending_edit_during_the_last_step_is_applied_not_lost(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """A 202 given while the last step runs: the run must not complete over
    it."""
    _app, factory = authed_app
    run_id, rec_id = await _queued_first_run(factory, tmp_path / "art")
    bus = _Bus()

    async def _edit_during_last() -> None:
        held = await _lock(client, run_id)
        resp = await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
        )
        assert resp.status_code == 202, resp.text

    _fake_steps(monkeypatch, ["transcribe_segments"], {"transcribe_segments": _edit_during_last})

    await _processor(factory, tmp_path, monkeypatch, bus).process_task(run_id)

    stored = await _run(factory, run_id)
    assert stored.status == TaskStatus.queued
    assert stored.options["prompts"] == WITH_NOTE
    assert await _pending_edit_is_sql_null(factory, run_id)


# --- edits applied at once -----------------------------------------------------


@pytest.mark.asyncio
async def test_edit_paused_run_earlier_stage_restarts_from_it(
    authed_app, client, redis, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    base = (await _run(factory, run_id)).options["base_version"]
    held = await _lock(client, run_id)
    assert held["mode"] == "paused"
    # A stale request against the run: a Start withdraws it, as Resume does
    # (a cancel flag would make the worker cancel the edited run unseen).
    redis.store[f"{_flag_prefix()}task:{run_id}:cancel"] = b"1"

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
    )

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"applied": True}
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.queued
    assert run.options["language"] == "en"
    assert run.options["base_version"] == base
    assert run.options["start_stage"] == "transcription"
    assert run.edit_lock_token is None
    assert run.edit_lock_until is None
    assert run.paused_for_edit is False
    steps = await _steps(factory, run_id)
    for name in TRANSCRIPTION_DONE:
        assert steps[name] == "pending", name
    assert steps["download"] == "completed"
    assert not (root / "asr/segments_raw.json").exists()
    assert not (root / "outputs/transcript.json").exists()
    asr, _decisions = await _rows(factory, rec_id)
    assert asr == []
    [_base, edit_version] = _versions(root)
    assert _base.name == base
    manifest = json.loads((edit_version / "manifest.json").read_text())
    assert manifest["reason"] == f"edit-{run_id}"
    assert manifest["has_asr"] is True
    assert (edit_version / "outputs/transcript.txt").read_text() == "rerun words"
    assert redis.queue_notifies() == 1
    assert redis.store == {}
    assert await _dequeue(factory) == run_id


@pytest.mark.asyncio
async def test_edit_paused_run_later_stage_continues(authed_app, client, redis, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    before = _files(root)
    held = await _lock(client, run_id)

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts", resend=False,
    )

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"applied": True}
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.queued
    assert run.options["prompts"] == WITH_NOTE
    assert run.options["resend"] is False
    assert run.options["start_stage"] == "transcription"
    steps = await _steps(factory, run_id)
    for name in TRANSCRIPTION_DONE:
        assert steps[name] == "completed", name
    assert _files(root) == before
    asr, _decisions = await _rows(factory, rec_id)
    assert [(index, text) for index, text, _p, _t in asr] == [(0, "rerun")]
    assert len(_versions(root)) == 1
    assert await _dequeue(factory) == run_id


async def _partly_transcribed(factory, root, *, run_options: dict | None = None):
    """A rerun from Transcription that detected the language and transcribed
    one segment of several, then paused: its position is Transcription."""
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    async with factory() as session:
        session.add(AsrSegment(
            recording_id=rec_id, task_id=run.id, segment_index=0, start_sec=0.0,
            end_sec=10.0, text="half in German", raw_json={}, payload=None,
        ))
        stored = await session.get(Task, run.id)
        stored.options = {
            **stored.options, "detected_language": "de",
            "detected_language_confidence": 0.9, **(run_options or {}),
        }
        await session.commit()
    _write(root, "outputs/language_detection.json", json.dumps({"language": "de"}))
    await _set(factory, run.id, status="paused", steps={
        "detect_language": StepStatus.completed, "transcribe_segments": StepStatus.pending,
    })
    return rec_id, run.id


@pytest.mark.asyncio
async def test_edit_starting_at_the_runs_position_restarts_a_partly_transcribed_run(
    authed_app, client, redis, tmp_path,
):
    """Ruling O: a stage is not atomic. Continuing would finish a transcript
    half in the old language, half in the new one."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _partly_transcribed(factory, root)
    held = await _lock(client, run_id)

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
    )

    assert resp.status_code == 200, resp.text
    steps = await _steps(factory, run_id)
    assert steps["detect_language"] == "pending"
    assert steps["transcribe_segments"] == "pending"
    asr, _decisions = await _rows(factory, rec_id)
    assert asr == []
    stored = await _run(factory, run_id)
    assert stored.options["language"] == "en"
    assert "detected_language" not in stored.options
    edit_version = _versions(root)[-1]
    manifest = json.loads((edit_version / "manifest.json").read_text())
    assert manifest["reason"] == f"edit-{run_id}"
    held_rows = json.loads((edit_version / "asr.json").read_text())["rows"]
    assert [row[manifest_field_index(edit_version, "text")] for row in held_rows] == [
        "half in German",
    ]


def manifest_field_index(version: Path, field: str) -> int:
    return json.loads((version / "asr.json").read_text())["fields"].index(field)


@pytest.mark.asyncio
async def test_edit_back_to_automatic_language_detects_again(
    authed_app, client, redis, tmp_path,
):
    """The run asked for German and detect_language is done. Back to
    automatic: the old detection must not silently stand in for it."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _partly_transcribed(factory, root, run_options={"language": "de"})
    held = await _lock(client, run_id)

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": None}, start_stage="transcription",
    )

    assert resp.status_code == 200, resp.text
    stored = await _run(factory, run_id)
    assert stored.options["language"] is None
    assert "detected_language" not in stored.options
    assert "detected_language_confidence" not in stored.options
    assert (await _steps(factory, run_id))["detect_language"] == "pending"


@pytest.mark.asyncio
async def test_a_removed_prompt_goes_into_the_version(authed_app, client, redis, tmp_path):
    """From Prompts, now always a restart: the removed prompt's result is
    kept in the edit's version and is no longer the recording's."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(
        factory, rec_id, options={**BASE_OPTIONS, "prompts": WITH_NOTE},
        start_stage=_stage("prompts"),
    )
    # The run computed the summary and the memo; the note is still to come.
    _write(root, "summary/final.md", "# run summary")
    _write(root, f"summary/results/user__{MEMO}.md", "run memo")
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.prompt_results = [
            {"source": "system", "id": "summary", "name": "Summary",
             "path": str(root / "summary/final.md"), "status": "completed"},
            {"source": "user", "id": MEMO, "name": "Memo",
             "path": str(root / f"summary/results/user__{MEMO}.md"), "status": "completed"},
        ]
        await session.commit()
    await _set(factory, run.id, status="paused", steps={
        "summarize_final": StepStatus.completed,
        f"finalize:user:{MEMO}": StepStatus.completed,
    })
    held = await _lock(client, run.id)

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "prompts": [WITH_NOTE[0], WITH_NOTE[2]]}, start_stage="prompts",
    )

    assert resp.status_code == 200, resp.text
    assert not (root / f"summary/results/user__{MEMO}.md").exists()
    # The unchanged summary stays for finalize to reuse.
    assert (root / "summary/final.md").read_text() == "# run summary"
    edit_version = _versions(root)[-1]
    assert json.loads((edit_version / "manifest.json").read_text())["reason"] == f"edit-{run.id}"
    assert (edit_version / f"summary/results/user__{MEMO}.md").read_text() == "run memo"
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        assert [(e["source"], e["id"]) for e in recording.prompt_results] == [("system", "summary")]
    steps = await _steps(factory, run.id)
    assert f"finalize:user:{MEMO}" not in steps


@pytest.mark.asyncio
async def test_a_delivery_only_edit_of_a_finished_looking_run_makes_no_version(
    authed_app, client, redis, tmp_path,
):
    """Every step done (paused after the last), only the delivery changes:
    nothing is cleared, so nothing is versioned."""
    from vts.pipeline.types import build_dag_steps

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    run = await _run(factory, run_id)
    await _set(factory, run_id, steps={
        name: StepStatus.completed for name in build_dag_steps(run.options)
    })
    before = _files(root)
    held = await _lock(client, run_id)

    resp = await _edit(
        client, rec_id, token=held["token"], options=BASE_OPTIONS, start_stage="delivery",
        resend=False,
    )

    assert resp.status_code == 200, resp.text
    assert len(_versions(root)) == 1
    assert _files(root) == before
    assert (await _run(factory, run_id)).options["resend"] is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("copies_leave_the_loop_free")
async def test_a_failed_edit_puts_the_files_back_and_leaves_no_version(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    before = _files(root)
    rows_before = await _rows(factory, rec_id)
    held = await _lock(client, run_id)
    real = __import__("vts.services.reprocess", fromlist=["x"]).clear_results_from_stage

    async def _clear_then_fail(*args, **kwargs):
        await real(*args, **kwargs)
        raise RuntimeError("disk gone")

    monkeypatch.setattr("vts.services.reprocess.clear_results_from_stage", _clear_then_fail)
    with pytest.raises(RuntimeError):
        await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
        )

    assert _files(root) == before
    assert await _rows(factory, rec_id) == rows_before
    assert len(_versions(root)) == 1
    assert not [p for p in (root / "versions").iterdir() if p.name.startswith(".")]
    assert (await _run(factory, run_id)).status == TaskStatus.paused


@pytest.mark.asyncio
async def test_edit_failed_rerun_restores_partial_then_applies(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Retry continues: the transcription the run did before it failed is
    kept when the edit starts from Prompts."""
    factory, root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    parked = await _run(factory, run_id)
    assert parked.options["base_restored"] is True
    held = await _lock(client, run_id)
    assert held["mode"] == "paused"

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "de", "prompts": WITH_NOTE}, start_stage="prompts",
    )

    assert resp.status_code == 200, resp.text
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.queued
    assert "partial_version" not in run.options
    assert "base_restored" not in run.options
    assert run.options["prompts"] == WITH_NOTE
    asr, _decisions = await _rows(factory, rec_id)
    assert [text for _i, text, _p, _t in asr] == ["new0", "new1"]
    assert (root / "outputs/transcript.txt").read_text() == "new words"
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        assert recording.source_task_id == run_id
    steps = await _steps(factory, run_id)
    assert steps["transcribe_segments"] == "completed"
    assert steps["merge_transcript"] == "completed"


@pytest.mark.asyncio
async def test_awaiting_input_is_edited_like_paused(authed_app, client, redis, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root, status="awaiting_input")
    await _set(factory, run_id, awaiting_step="match_speakers")
    held = await _lock(client, run_id)
    assert held["mode"] == "paused"

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
    )

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"applied": True}
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.queued
    assert run.awaiting_step is None
    assert run.options["language"] == "en"
    assert (await _steps(factory, run_id))["transcribe_segments"] == "pending"


@pytest.mark.asyncio
async def test_edit_queued_run_releases_its_lock_and_wakes_the_worker(
    authed_app, client, redis, tmp_path,
):
    _app, factory = authed_app
    run_id, rec_id = await _queued_first_run(factory, tmp_path / "art")
    held = await _lock(client, run_id)
    assert held["mode"] == "queued"
    assert await _dequeue(factory) is None

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "diarize": False}, start_stage="download",
    )

    assert resp.status_code == 200, resp.text
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.queued
    assert run.options["diarize"] is False
    assert "start_stage" not in run.options
    assert run.edit_lock_token is None
    assert redis.queue_notifies() == 1
    assert await _dequeue(factory) == run_id


# --- refusals -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_in_place_edit_without_lock_is_409(authed_app, client, redis, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    before = _files(root)
    options = {**BASE_OPTIONS, "language": "en"}

    missing = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": options, "start_stage": "transcription",
    })
    assert missing.status_code == 409
    assert missing.json()["detail"] == "lock_required"

    held = await _lock(client, run_id)
    wrong = await _edit(
        client, rec_id, token=str(uuid.uuid4()), options=options, start_stage="transcription",
    )
    assert wrong.status_code == 409
    assert wrong.json()["detail"] == "lock_lost"

    run = await _run(factory, run_id)
    assert run.status == TaskStatus.paused
    assert run.options["language"] is None
    assert run.edit_lock_token == uuid.UUID(held["token"])
    assert _files(root) == before
    async with factory() as session:
        runs = (await session.scalars(select(Task).where(Task.recording_id == rec_id))).all()
        assert len(runs) == 2


@pytest.mark.asyncio
async def test_lock_token_without_an_unfinished_run_is_not_editable(
    authed_app, client, redis, tmp_path,
):
    """Never a silent new run: the dialog thought it was editing one."""
    _app, factory = authed_app
    _first, rec_id = await _seed(factory, tmp_path / "art")

    resp = await _edit(
        client, rec_id, token=str(uuid.uuid4()), options=BASE_OPTIONS, start_stage="prompts",
    )

    assert resp.status_code == 409
    assert resp.json()["detail"] == "not_editable"
    async with factory() as session:
        runs = (await session.scalars(select(Task).where(Task.recording_id == rec_id))).all()
        assert len(runs) == 1


@pytest.mark.asyncio
async def test_edit_of_a_run_marked_for_deletion_is_being_deleted(
    authed_app, client, redis, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    held = await _lock(client, run_id)
    run = await _run(factory, run_id)
    await _set(factory, run_id, options={**run.options, "delete_requested": True})
    before = _files(root)

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
    )

    assert resp.status_code == 409
    assert resp.json()["detail"] == "being_deleted"
    assert (await _run(factory, run_id)).status == TaskStatus.paused
    assert _files(root) == before


@pytest.mark.asyncio
async def test_edit_start_after_the_first_change_is_refused_against_the_runs_options(
    authed_app, client, redis, tmp_path,
):
    """The run's own options are the comparison base: the run already asks for
    German, so asking for German again is not a change, and asking for
    English is one at Transcription."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    run = await _run(factory, run_id)
    await _set(factory, run_id, options={**run.options, "language": "de"})
    held = await _lock(client, run_id)

    late = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="prompts",
    )
    assert late.status_code == 422
    assert late.json()["detail"] == "stage_after_change"

    same = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "de", "prompts": WITH_NOTE}, start_stage="prompts",
    )
    assert same.status_code == 200, same.text


@pytest.mark.asyncio
async def test_preview_compares_with_the_unfinished_runs_options(
    authed_app, client, redis, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    run = await _run(factory, run_id)
    await _set(factory, run_id, options={**run.options, "language": "de"})

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess/preview", json={
        "options": {**BASE_OPTIONS, "language": "de"},
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["first_changed"] is None


@pytest.mark.asyncio
async def test_preview_of_a_first_run_offers_every_stage_up_to_the_change(
    authed_app, client, redis, tmp_path,
):
    """A queued first run has detected no language yet; that limits nothing
    for an edit in place, which never skips a detection it still needs. The
    preview must offer what the edit accepts."""
    _app, factory = authed_app
    _run_id, rec_id = await _queued_first_run(factory, tmp_path / "art")

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess/preview", json={
        "options": {**BASE_OPTIONS, "prompts": WITH_NOTE},
    })

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["first_changed"] == "prompts"
    assert body["stages"] == [
        {"stage": "download", "selectable": True},
        {"stage": "transcription", "selectable": True},
        {"stage": "diarization", "selectable": True},
        {"stage": "speaker_matching", "selectable": True},
        {"stage": "clean_text", "selectable": True},
        {"stage": "prompts", "selectable": True},
        {"stage": "delivery", "selectable": False},
    ]


# --- restarting earlier than the run's own start (carry 2) -------------------


@pytest.mark.asyncio
async def test_restart_earlier_than_the_runs_start_rebases_so_a_failure_restores_the_original(
    authed_app, client, redis, tmp_path,
):
    """A rerun from Prompts holds no ASR in its base version. Edited to start
    from Transcription, it must first keep the original transcription in a
    new base; a failure after that shows the original again in full."""
    from vts.services.reprocess import on_rerun_failed

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    original_files = _files(root)
    original_rows = await _rows(factory, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    old_base = run.options["base_version"]
    await _set(factory, run.id, status="paused")
    held = await _lock(client, run.id)

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "de"}, start_stage="transcription",
    )
    assert resp.status_code == 200, resp.text

    edited = await _run(factory, run.id)
    new_base = edited.options["base_version"]
    assert new_base != old_base
    assert edited.options["start_stage"] == "transcription"
    manifest = json.loads((root / "versions" / new_base / "manifest.json").read_text())
    assert manifest["stage"]["start_stage"] == "transcription"
    assert manifest["has_asr"] is True
    asr_rows = json.loads((root / "versions" / new_base / "asr.json").read_text())["rows"]
    assert len(asr_rows) == 3
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        assert recording.source_task_id == run.id
    assert (await _rows(factory, rec_id))[0] == []
    # The old base stays: versions are never removed.
    assert (root / "versions" / old_base / "manifest.json").is_file()

    # The run transcribes something new, then fails.
    _write(root, "outputs/transcript.txt", "half new")
    async with factory() as session:
        session.add(AsrSegment(
            recording_id=rec_id, task_id=run.id, segment_index=0, start_sec=0.0,
            end_sec=1.0, text="half", raw_json={}, payload=None,
        ))
        failed = await session.get(Task, run.id)
        failed.status = TaskStatus.failed
        await session.commit()
    async with factory() as session:
        await on_rerun_failed(session, await session.get(Task, run.id))

    assert await _rows(factory, rec_id) == original_rows
    restored = _files(root)
    for rel, content in original_files.items():
        if rel.startswith("logs/"):
            continue
        assert restored.get(rel) == content, rel


# --- a user's command after the 202 (fix round 1, item 3) --------------------


async def _store_edit(client, factory, rec_id, run_id, *, options, start_stage) -> None:
    held = await _lock(client, run_id)
    resp = await _edit(client, rec_id, token=held["token"], options=options, start_stage=start_stage)
    assert (resp.status_code, resp.json()) == (202, {"applied": False, "pending": True})


@pytest.mark.asyncio
async def test_start_then_pause_the_pause_wins_and_the_edit_still_applies(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))

    async def _start_then_pause() -> None:
        await _store_edit(
            client, factory, rec_id, run.id,
            options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
        )
        resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run.id)]})
        assert resp.json()["results"] == {str(run.id): "paused"}

    finished = _fake_steps(
        monkeypatch, ["detect_language", "transcribe_segments", "merge_transcript"],
        {"transcribe_segments": _start_then_pause}, root=root,
    )

    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    assert finished == ["detect_language", "transcribe_segments"]
    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.paused
    assert stored.paused_for_edit is False
    assert stored.options["language"] == "en"
    assert await _pending_edit_is_sql_null(factory, run.id)
    assert (await _steps(factory, run.id))["transcribe_segments"] == "pending"
    assert not (root / "asr/segments_raw.json").exists()
    assert _flags(redis, run.id) == set()
    assert _status_events(redis, run.id)[-1]["status"] == "paused"
    assert redis.queue_notifies() == 0


@pytest.mark.asyncio
async def test_start_then_cancel_the_cancel_wins(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))

    async def _start_then_delete() -> None:
        await _store_edit(
            client, factory, rec_id, run.id,
            options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
        )
        resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})
        assert resp.status_code == 200, resp.text

    _fake_steps(
        monkeypatch, ["detect_language", "transcribe_segments", "merge_transcript"],
        {"transcribe_segments": _start_then_delete}, root=root,
    )

    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    stored = await _run(factory, run.id)
    assert stored.options["language"] is None
    assert stored.options["delete_requested"] is True
    assert await _pending_edit_is_sql_null(factory, run.id)
    assert "cancel" in _flags(redis, run.id)
    refused = [e for e in _status_events(redis, run.id) if "edit_refused" in e]
    assert refused == [{
        "status": "running", "recording_id": str(rec_id), "edit_refused": "being_deleted",
    }]


@pytest.mark.asyncio
async def test_start_while_a_pause_is_pending_is_pausing(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Ruling P: Pause, then Start while the worker is still in its step
    (the flag is up): 409 `pausing`, try again in a moment. Nothing changes,
    and the pause stays pending."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    seen: dict = {}

    async def _pause_then_start() -> None:
        resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run.id)]})
        assert resp.json()["results"] == {str(run.id): "paused"}
        held = await _lock(client, run.id)
        resp = await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
        )
        seen["answer"] = (resp.status_code, resp.json()["detail"])
        seen["flags"] = _flags(redis, run.id)
        stored = await _run(factory, run.id)
        seen["pending"] = stored.pending_edit
        seen["prompts"] = stored.options["prompts"]

    _fake_steps(
        monkeypatch, ["detect_language", "transcribe_segments", "merge_transcript"],
        {"transcribe_segments": _pause_then_start}, root=root,
    )

    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    assert seen == {
        "answer": (409, "pausing"), "flags": {"pause"}, "pending": None,
        "prompts": BASE_OPTIONS["prompts"],
    }
    # The pause was honoured at the boundary.
    assert (await _run(factory, run.id)).status == TaskStatus.paused
    assert _flags(redis, run.id) == set()


@pytest.mark.asyncio
async def test_start_after_the_pause_was_honoured_applies_in_place(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))

    async def _pause() -> None:
        resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run.id)]})
        assert resp.json()["results"] == {str(run.id): "paused"}

    _fake_steps(
        monkeypatch, ["detect_language", "transcribe_segments", "merge_transcript"],
        {"transcribe_segments": _pause}, root=root,
    )
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)
    assert (await _run(factory, run.id)).status == TaskStatus.paused
    assert _flags(redis, run.id) == set()

    held = await _lock(client, run.id)
    assert held["mode"] == "paused"
    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
    )

    assert (resp.status_code, resp.json()) == (200, {"applied": True})
    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.queued
    assert stored.options["prompts"] == WITH_NOTE


@pytest.mark.asyncio
async def test_start_then_delete_while_the_step_runs_is_deferred(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Nothing is restored under the worker: the delete waits for it."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    seen: dict = {}

    async def _start_then_delete() -> None:
        await _store_edit(
            client, factory, rec_id, run.id,
            options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
        )
        before = _files(root)
        resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})
        seen["answer"] = resp.json()["results"]
        seen["files_kept"] = _files(root) == before
        async with factory() as session:
            seen["source"] = (await session.get(Recording, rec_id)).source_task_id

    _fake_steps(
        monkeypatch, ["detect_language", "transcribe_segments"],
        {"transcribe_segments": _start_then_delete}, root=root,
    )
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    assert seen == {
        "answer": {str(run.id): "deleting"}, "files_kept": True, "source": run.id,
    }


async def _hold(factory, run_id) -> uuid.UUID:
    """The edit lock of the run, taken without the API; returns its token."""
    from vts.services import edit_lock

    async with factory() as session:
        held = await edit_lock.acquire(
            session, None, await session.get(Task, run_id), now=utcnow(),
        )
        await session.commit()
    return held.token


@pytest.mark.asyncio
async def test_an_applied_edit_withdraws_the_flags_before_its_commit(
    authed_app, redis, tmp_path,
):
    """From the commit on a worker may take the run, and a flag still up would
    cancel or park it unseen. The wakeup and the event follow the commit."""
    from vts.services.reprocess import apply_edit

    _app, factory = authed_app
    _rec, run_id = await _paused_rerun_from_transcription(factory, tmp_path / "art")
    seen: list[tuple[str, str]] = []

    async def _note(what: str) -> None:
        seen.append((what, (await _run(factory, run_id)).status.value))

    class _Watching(_Bus):
        async def clear_pause_request(self, task_id) -> None:
            await _note("pause")

        async def clear_cancel_request(self, task_id) -> None:
            await _note("cancel")

        async def notify_queued(self) -> None:
            await _note("wakeup")

        async def publish_event(self, **kwargs) -> None:
            await _note(kwargs["data"]["status"])

    token = await _hold(factory, run_id)
    async with factory() as session:
        await apply_edit(
            session, _Watching(), await session.get(Task, run_id),
            options={**BASE_OPTIONS, "language": "en"}, start_stage=_stage("transcription"),
            resend=True, lock_token=token,
        )

    assert seen == [
        ("cancel", "paused"), ("pause", "paused"), ("wakeup", "queued"), ("queued", "queued"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["cancel", "pause", "wakeup"])
async def test_a_redis_error_never_leaves_an_edit_half_applied(
    authed_app, client, redis, tmp_path, monkeypatch, broken,
):
    """A request that cannot be withdrawn fails the edit before its commit:
    nothing is applied, the files are back and the dialog keeps its lock. A
    wakeup that fails takes nothing back: the edit is committed, and the
    worker looks by itself."""
    from vts.services.reprocess import apply_edit

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    files, rows = _files(root), await _rows(factory, rec_id)
    versions = [p.name for p in _versions(root)]
    redis.store[f"{_flag_prefix()}task:{run_id}:cancel"] = b"1"
    real_delete, real_publish = redis.delete, redis.publish

    async def _delete(*keys):
        if any(key.endswith(f":{broken}") for key in keys):
            raise ConnectionError("redis is away")
        await real_delete(*keys)

    async def _publish(channel, message):
        if broken == "wakeup":
            raise ConnectionError("redis is away")
        return await real_publish(channel, message)

    monkeypatch.setattr(redis, "delete", _delete)
    monkeypatch.setattr(redis, "publish", _publish)
    token = await _hold(factory, run_id)
    async with factory() as session:
        call = apply_edit(
            session, _redis_bus(redis), await session.get(Task, run_id),
            options={**BASE_OPTIONS, "language": "en"}, start_stage=_stage("transcription"),
            resend=True, lock_token=token,
        )
        if broken == "wakeup":
            await call
        else:
            with pytest.raises(ConnectionError):
                await call

    stored = await _run(factory, run_id)
    if broken == "wakeup":
        assert stored.status == TaskStatus.queued
        assert stored.options["language"] == "en"
        assert _flags(redis, run_id) == set()
        return
    assert stored.status == TaskStatus.paused
    assert stored.options["language"] is None
    assert stored.edit_lock_token == token
    assert (_files(root), await _rows(factory, rec_id)) == (files, rows)
    assert [p.name for p in _versions(root)] == versions


# --- the worker lets go with an edit pending (fix round 1, item 4) ------------


@pytest.mark.asyncio
@pytest.mark.parametrize("start, status, match_step", [
    ("prompts", TaskStatus.awaiting_input, "completed"),
    ("speaker_matching", TaskStatus.queued, "pending"),
])
async def test_entering_the_label_wait_applies_a_pending_edit(
    authed_app, client, redis, tmp_path, monkeypatch, start, status, match_step,
):
    """A later start: the user labels voices under the new settings. A start
    at or before Speaker matching: applied before the wait begins, so no
    labelling is thrown away."""
    from vts.pipeline.processor import TaskAwaitingInput

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("speaker_matching"))
    change = (
        {"prompts": WITH_NOTE} if start == "prompts" else {"speaker_no_manual_stop": True}
    )

    async def _edit_then_wait() -> None:
        await _store_edit(
            client, factory, rec_id, run.id, options={**BASE_OPTIONS, **change},
            start_stage=start,
        )
        raise TaskAwaitingInput("match_speakers")

    finished = _fake_steps(monkeypatch, ["match_speakers", "summarize_final"], {})

    async def _run_step(self, session, repo, task_id, user_id, step_name, *a, **kw):
        step = await repo.upsert_step(task_id, step_name)
        step.status = StepStatus.completed
        await session.commit()
        finished.append(step_name)
        await _edit_then_wait()

    monkeypatch.setattr(TaskProcessor, "_run_step", _run_step)

    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    stored = await _run(factory, run.id)
    assert stored.status == status
    assert await _pending_edit_is_sql_null(factory, run.id)
    assert (await _steps(factory, run.id))["match_speakers"] == match_step
    if start == "prompts":
        assert stored.options["prompts"] == WITH_NOTE
        assert stored.awaiting_step == "match_speakers"


@pytest.mark.asyncio
async def test_a_pause_holds_when_an_edit_replaces_the_label_wait(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The edit starts at Speaker matching, so the wait never begins and the
    run goes on: the pause is not moot and must stop it (vts-vvjo)."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("speaker_matching"))
    _fake_steps(monkeypatch, ["match_speakers", "summarize_final"], {})

    async def _run_step(self, session, repo, task_id, user_id, step_name, *a, **kw):
        step = await repo.upsert_step(task_id, step_name)
        step.status = StepStatus.completed
        await session.commit()
        await _store_edit(
            client, factory, rec_id, run.id,
            options={**BASE_OPTIONS, "speaker_no_manual_stop": True},
            start_stage="speaker_matching",
        )
        resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run.id)]})
        assert resp.json()["results"] == {str(run.id): "paused"}
        raise TaskAwaitingInput("match_speakers")

    from vts.pipeline.processor import TaskAwaitingInput

    monkeypatch.setattr(TaskProcessor, "_run_step", _run_step)
    bus = _redis_bus(redis)
    await _processor(factory, tmp_path, monkeypatch, bus).process_task(run.id)

    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.paused
    assert stored.options["speaker_no_manual_stop"] is True
    assert await _pending_edit_is_sql_null(factory, run.id)
    assert (await _steps(factory, run.id))["match_speakers"] == "pending"
    assert await bus.is_pause_requested(run.id) is False

    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run.id)]})
    assert resp.json()["results"] == {str(run.id): "queued"}


@pytest.mark.asyncio
async def test_a_failure_applies_a_pending_edit_and_stays_failed(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))

    async def _edit_then_fail() -> None:
        await _store_edit(
            client, factory, rec_id, run.id,
            options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
        )
        raise RuntimeError("whisper down")

    _fake_steps(
        monkeypatch, ["detect_language", "transcribe_segments"],
        {"transcribe_segments": _edit_then_fail},
    )

    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.failed
    assert stored.error_message == "whisper down"
    assert stored.options["prompts"] == WITH_NOTE
    assert await _pending_edit_is_sql_null(factory, run.id)


@pytest.mark.asyncio
async def test_a_shutdown_mid_step_keeps_the_edit_for_the_requeue(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """`cancel_all` on every deploy interrupts the step with no flag: the run
    stays `running`, the start-up requeue queues it, and its first boundary
    applies the edit."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))

    async def _edit_then_shutdown() -> None:
        await _store_edit(
            client, factory, rec_id, run.id,
            options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
        )
        raise asyncio.CancelledError()

    _fake_steps(
        monkeypatch, ["detect_language", "transcribe_segments"],
        {"transcribe_segments": _edit_then_shutdown},
    )
    with pytest.raises(asyncio.CancelledError):
        await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.running
    assert stored.pending_edit is not None

    async with factory() as session:
        assert await Repo(session).requeue_running_tasks() == [run.id]
        await session.commit()
    _fake_steps(monkeypatch, ["detect_language", "transcribe_segments"], {})
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.queued
    assert stored.options["prompts"] == WITH_NOTE
    assert await _pending_edit_is_sql_null(factory, run.id)


def _pool(factory, proc, fake_redis):
    from vts.worker.main import WorkerPool

    return WorkerPool(
        session_factory=factory, bus=_redis_bus(fake_redis), processor=proc, max_active=1,
    )


async def _until(predicate, *, tries: int = 300) -> None:
    for _ in range(tries):
        if await predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition never held")


@pytest.mark.asyncio
async def test_a_forced_pause_after_the_start_keeps_the_edit_and_stays_paused(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The pause comes after the 202, and the step ignores it past the grace:
    the pool interrupts it. When the pool reaps the run, the edit is applied
    under the pause."""
    import vts.worker.main as main_mod

    monkeypatch.setattr(main_mod, "_PAUSE_GRACE_S", 0.0)
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    inside = asyncio.Event()

    async def _start_pause_and_hang() -> None:
        await _store_edit(
            client, factory, rec_id, run.id,
            options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
        )
        await client.post("/api/tasks/pause", json={"task_ids": [str(run.id)]})
        inside.set()
        await asyncio.Event().wait()

    _fake_steps(
        monkeypatch, ["detect_language", "transcribe_segments"],
        {"transcribe_segments": _start_pause_and_hang},
    )
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    pool = _pool(factory, proc, redis)
    assert await pool.admit() is True
    await asyncio.wait_for(inside.wait(), timeout=10)
    await pool.watch_cancels()
    await pool.watch_cancels()

    async def _reaped() -> bool:
        await pool.reap()
        return pool.active_count == 0

    await _until(_reaped)

    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.paused
    assert stored.paused_for_edit is False
    assert stored.options["prompts"] == WITH_NOTE
    assert await _pending_edit_is_sql_null(factory, run.id)


@pytest.mark.asyncio
async def test_a_cancel_after_the_start_drops_the_edit_and_announces_it(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    inside = asyncio.Event()

    async def _start_delete_and_hang() -> None:
        await _store_edit(
            client, factory, rec_id, run.id,
            options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
        )
        resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})
        assert resp.json()["results"] == {str(run.id): "deleting"}
        inside.set()
        await asyncio.Event().wait()

    _fake_steps(
        monkeypatch, ["detect_language", "transcribe_segments"],
        {"transcribe_segments": _start_delete_and_hang},
    )
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    pool = _pool(factory, proc, redis)
    assert await pool.admit() is True
    await asyncio.wait_for(inside.wait(), timeout=10)
    await pool.watch_cancels()

    async def _reaped() -> bool:
        await pool.reap()
        return pool.active_count == 0

    await _until(_reaped)

    refused = [e for e in _status_events(redis, run.id) if "edit_refused" in e]
    assert [e["edit_refused"] for e in refused] == ["being_deleted"]
    # The delete went through after the edit was dropped.
    assert await _run(factory, run.id) is None


@pytest.mark.asyncio
async def test_worker_start_up_settles_an_edit_left_on_a_paused_run(
    authed_app, client, redis, tmp_path,
):
    from vts.services.reprocess import settle_paused_pending_edits

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    await _set(factory, run_id, pending_edit={
        "options": {**BASE_OPTIONS, "prompts": WITH_NOTE}, "start_stage": "prompts",
        "resend": True,
    })

    async with factory() as session:
        settled = await settle_paused_pending_edits(session, _redis_bus(redis))

    assert settled == [run_id]
    stored = await _run(factory, run_id)
    assert stored.status == TaskStatus.paused
    assert stored.options["prompts"] == WITH_NOTE
    assert await _pending_edit_is_sql_null(factory, run_id)


@pytest.mark.asyncio
async def test_start_up_settling_goes_on_after_one_run_fails(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    import vts.services.reprocess as reprocess
    from vts.services.reprocess import settle_paused_pending_edits

    _app, factory = authed_app
    edit = {
        "options": {**BASE_OPTIONS, "prompts": WITH_NOTE}, "start_stage": "prompts", "resend": True,
    }
    _rec_a, broken = await _paused_rerun_from_transcription(factory, tmp_path / "art-a")
    _rec_b, healthy = await _paused_rerun_from_transcription(factory, tmp_path / "art-b")
    for run_id in (broken, healthy):
        await _set(factory, run_id, pending_edit=edit)
    real = reprocess.settle_pending_edit

    async def _fails_for_the_first(session, bus, run_id, **kwargs):
        if run_id == broken:
            raise RuntimeError("boom")
        return await real(session, bus, run_id, **kwargs)

    monkeypatch.setattr(reprocess, "settle_pending_edit", _fails_for_the_first)

    async with factory() as session:
        settled = await settle_paused_pending_edits(session, _redis_bus(redis))

    assert settled == [healthy]
    assert (await _run(factory, healthy)).options["prompts"] == WITH_NOTE
    assert await _pending_edit_is_sql_null(factory, healthy)


@pytest.mark.asyncio
async def test_resume_with_an_edit_pending_applies_it_at_the_first_boundary(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    await _set(factory, run_id, pending_edit={
        "options": {**BASE_OPTIONS, "prompts": WITH_NOTE}, "start_stage": "prompts",
        "resend": True,
    })

    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "queued"}
    finished = _fake_steps(monkeypatch, ["prepare_llama_model", "summarize_final"], {})
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run_id)

    assert finished == []
    stored = await _run(factory, run_id)
    assert stored.status == TaskStatus.queued
    assert stored.options["prompts"] == WITH_NOTE
    assert await _pending_edit_is_sql_null(factory, run_id)


@pytest.mark.asyncio
async def test_resume_of_a_label_wait_runs_the_steps_its_pending_edit_reset(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """An edit that starts before the run's position resets the earlier steps;
    Resume of the awaiting-input run then runs them again, in order."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _paused_rerun_from_transcription(factory, root, status="awaiting_input")
    await _set(factory, run_id, awaiting_step="match_speakers", pending_edit={
        "options": {**BASE_OPTIONS, "prompts": WITH_NOTE}, "start_stage": "transcription",
        "resend": True,
    })
    done = {name: "completed" for name in TRANSCRIPTION_DONE}

    async def _mine() -> dict[str, str]:
        return {k: v for k, v in (await _steps(factory, run_id)).items() if k in done}

    assert await _mine() == done

    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "queued"}
    finished = _fake_steps(monkeypatch, list(TRANSCRIPTION_DONE), {}, root)
    bus = _redis_bus(redis)
    await _processor(factory, tmp_path, monkeypatch, bus).process_task(run_id)
    # The first boundary applies the edit and puts the run back in the queue.
    assert (await _run(factory, run_id)).status == TaskStatus.queued
    assert await _pending_edit_is_sql_null(factory, run_id)
    assert await _mine() == {name: "pending" for name in done}

    await _processor(factory, tmp_path, monkeypatch, bus).process_task(run_id)

    assert finished == list(TRANSCRIPTION_DONE)
    assert await _mine() == done


# --- the pipeline's options write (carry 5) ------------------------------------


@pytest.mark.asyncio
async def test_pipeline_options_write_keeps_an_edit_made_while_the_step_ran(authed_app, tmp_path):
    """extract_audio writes back the source files' offsets from the options
    copy it started with; an edit applied meanwhile must survive."""
    from vts.pipeline.context import PipelineContext

    _app, factory = authed_app
    run_id, _rec = await _queued_first_run(factory, tmp_path / "art")
    started_with = dict((await _run(factory, run_id)).options)
    await _set(factory, run_id, options={**started_with, "prompts": WITH_NOTE, "diarize": False})
    ctx = PipelineContext.__new__(PipelineContext)
    ctx.session_factory = factory

    await ctx.persist_task_options(run_id, {
        **started_with,
        "source_files": [{"name": "a.m4a", "offset_sec": 0.0}],
        "source_files_kind": "audio",
    })

    stored = (await _run(factory, run_id)).options
    assert stored["prompts"] == WITH_NOTE
    assert stored["diarize"] is False
    assert stored["source_files"] == [{"name": "a.m4a", "offset_sec": 0.0}]
    assert stored["source_files_kind"] == "audio"



# --- fix round 3 -----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_kind", ["failed", "awaiting_input"])
async def test_a_pause_left_by_a_failure_or_label_wait_does_not_block_start(
    authed_app, client, redis, tmp_path, monkeypatch, exit_kind,
):
    """Pause during a step that then fails, or enters the label wait: the
    worker lets go, and a later Start is applied in place, not 409
    `pausing`."""
    from vts.pipeline.processor import TaskAwaitingInput

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))

    async def _pause_then_stop() -> None:
        resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run.id)]})
        assert resp.json()["results"] == {str(run.id): "paused"}
        if exit_kind == "failed":
            raise RuntimeError("whisper down")
        raise TaskAwaitingInput("match_speakers")

    _fake_steps(
        monkeypatch, ["detect_language", "transcribe_segments"],
        {"transcribe_segments": _pause_then_stop},
    )
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)
    assert (await _run(factory, run.id)).status == TaskStatus(exit_kind)
    assert _flags(redis, run.id) == set()

    held = await _lock(client, run.id)
    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
    )

    assert (resp.status_code, resp.json()) == (200, {"applied": True})
    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.queued
    assert stored.options["prompts"] == WITH_NOTE


@pytest.mark.asyncio
async def test_start_on_an_unpaused_run_with_a_stale_pause_flag_is_applied(
    authed_app, client, redis, tmp_path,
):
    """Whatever left the flag up, only a paused run is "pausing"."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root, status="awaiting_input")
    redis.store[f"{_flag_prefix()}task:{run_id}:pause"] = b"1"
    held = await _lock(client, run_id)

    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
    )

    assert (resp.status_code, resp.json()) == (200, {"applied": True})


@pytest.mark.asyncio
async def test_settle_applies_an_edit_left_on_a_failed_rerun_and_parks_it_again(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """An edit stored in the gap before the failure was written: settled
    when the pool lets go. Applied over the run's own results (Retry
    continues), then the run is parked again, still failed."""
    from vts.services.reprocess import settle_pending_edit

    factory, root, rec_id, run_id, before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    await _set(factory, run_id, pending_edit={
        "options": {**BASE_OPTIONS, "language": "de", "prompts": WITH_NOTE},
        "start_stage": "prompts", "resend": True,
    })

    async with factory() as session:
        assert await settle_pending_edit(session, _redis_bus(redis), run_id) == "applied"

    stored = await _run(factory, run_id)
    assert stored.status == TaskStatus.failed
    assert stored.options["prompts"] == WITH_NOTE
    assert stored.options["base_restored"] is True
    assert stored.options["partial_version"]
    assert await _pending_edit_is_sql_null(factory, run_id)
    # The recording shows its previous version while the run is failed.
    assert await _rows(factory, rec_id) == before["rows"]


@pytest.mark.asyncio
async def test_settle_applies_an_edit_left_on_a_label_wait(authed_app, redis, tmp_path):
    from vts.services.reprocess import settle_paused_pending_edits

    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _paused_rerun_from_transcription(factory, root, status="awaiting_input")
    await _set(factory, run_id, awaiting_step="match_speakers", pending_edit={
        "options": {**BASE_OPTIONS, "prompts": WITH_NOTE}, "start_stage": "prompts",
        "resend": True,
    })

    async with factory() as session:
        assert await settle_paused_pending_edits(session, _redis_bus(redis)) == [run_id]

    stored = await _run(factory, run_id)
    assert stored.status == TaskStatus.awaiting_input
    assert stored.awaiting_step == "match_speakers"
    assert stored.options["prompts"] == WITH_NOTE
    assert await _pending_edit_is_sql_null(factory, run_id)


@pytest.mark.asyncio
async def test_a_first_run_with_an_edit_pending_is_not_cloned_from_a_donor(
    authed_app, tmp_path, monkeypatch,
):
    """The donor's result is for the old settings."""
    _app, factory = authed_app
    run_id, _rec = await _queued_first_run(factory, tmp_path / "art")
    await _set(factory, run_id, pending_edit={
        "options": {**BASE_OPTIONS, "prompts": WITH_NOTE}, "start_stage": "prompts",
        "resend": True,
    })
    asked: list[str] = []

    async def _no_other_run(self, task) -> bool:
        asked.append("has_other_run")
        return False

    async def _no_donor(self, **kwargs):
        asked.append("find_completed_donor")
        return None

    monkeypatch.setattr(Repo, "has_other_run", _no_other_run)
    monkeypatch.setattr(Repo, "find_completed_donor", _no_donor)
    proc = _make_processor(factory, _Bus(), tmp_path)
    proc.settings.features_donor_clone = True

    async with factory() as session:
        repo = Repo(session)
        task = await repo.get_task_by_id(run_id)
        assert await proc._try_donor_clone(session, repo, task, run_id) is task

    assert asked == []


# --- an accepted edit is never dropped in silence (vts-0248, vts-eyqh) ----------


async def _broken_apply(*_args, **_kwargs):
    raise OSError("disk full")


def _refusals(fake, run_id) -> list[dict]:
    return [e for e in _status_events(fake, run_id) if "edit_refused" in e]


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_, status_then, status_after", [
    ("boundary", "running", "failed"),
    ("last_boundary", "running", "failed"),
    ("pause", "paused", "paused"),
    ("label_wait", "running", "awaiting_input"),
    ("failure", "running", "failed"),
])
async def test_an_edit_the_worker_could_not_apply_is_announced(
    authed_app, client, redis, tmp_path, monkeypatch, exit_, status_then, status_after,
):
    """The dialog was told 202. An internal error on the way (disk, database)
    drops the edit; the page must learn that the run goes on without it."""
    from vts.pipeline.processor import TaskAwaitingInput, TaskPaused

    _app, factory = authed_app
    _first, rec_id = await _seed(factory, tmp_path / "art")
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    monkeypatch.setattr("vts.services.reprocess.apply_edit", _broken_apply)

    async def _start_then_leave() -> None:
        await _store_edit(
            client, factory, rec_id, run.id,
            options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
        )
        if exit_ == "pause":
            await _set(factory, run.id, status="paused")
            raise TaskPaused()
        if exit_ == "label_wait":
            raise TaskAwaitingInput("transcribe_segments")
        if exit_ == "failure":
            raise RuntimeError("whisper down")

    names = ["detect_language", "transcribe_segments", "merge_transcript"]
    if exit_ == "last_boundary":
        names = names[:2]
    _fake_steps(monkeypatch, names, {"transcribe_segments": _start_then_leave})

    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    assert _refusals(redis, run.id) == [
        {"status": status_then, "recording_id": str(rec_id), "edit_refused": "apply_failed"},
    ]
    stored = await _run(factory, run.id)
    assert stored.status.value == status_after
    assert stored.options["prompts"] == BASE_OPTIONS["prompts"]
    assert await _pending_edit_is_sql_null(factory, run.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_edit", ["applies_badly", "unreadable"])
async def test_an_edit_that_cannot_be_settled_is_announced(
    authed_app, redis, tmp_path, monkeypatch, stored_edit,
):
    from vts.services.reprocess import settle_paused_pending_edits

    _app, factory = authed_app
    rec_id, run_id = await _paused_rerun_from_transcription(factory, tmp_path / "art")
    edit = {"options": dict(BASE_OPTIONS), "start_stage": "prompts", "resend": True}
    if stored_edit == "applies_badly":
        monkeypatch.setattr("vts.services.reprocess.apply_edit", _broken_apply)
    else:
        edit["start_stage"] = "no such stage"
    await _set(factory, run_id, pending_edit=edit)

    async with factory() as session:
        assert await settle_paused_pending_edits(session, _redis_bus(redis)) == []

    assert _refusals(redis, run_id) == [
        {"status": "paused", "recording_id": str(rec_id), "edit_refused": "apply_failed"},
    ]
    assert await _pending_edit_is_sql_null(factory, run_id)
    assert (await _run(factory, run_id)).status == TaskStatus.paused


# --- a commit whose answer was lost (vts-fn2a) ----------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [True, False])
@pytest.mark.parametrize("path", ["dialog", "worker"])
async def test_an_edit_whose_commit_raised_is_settled_by_what_was_committed(
    authed_app, redis, tmp_path, committed, path,
):
    """The connection broke during the commit. When the server had committed,
    the steps are pending and the files stay cleared: brought back, they would
    make a step find its old output and skip the edit. When it had not,
    everything is as it was."""
    from vts.services import edit_lock
    from vts.services.reprocess import apply_edit

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    files, rows = _files(root), await _rows(factory, rec_id)
    versions = [p.name for p in _versions(root)]
    lock_token = None
    if path == "dialog":
        async with factory() as session:
            held = await edit_lock.acquire(
                session, None, await session.get(Task, run_id), now=utcnow(),
            )
            await session.commit()
            lock_token = held.token
    else:
        await _set(factory, run_id, pending_edit={
            "options": {**BASE_OPTIONS, "language": "en"}, "start_stage": "transcription",
            "resend": True,
        })
    bus = _Bus()

    async with factory() as session:
        real_commit = session.commit
        broken = {"left": 1}

        async def _commit():
            if broken["left"]:
                broken["left"] -= 1
                if committed:
                    await real_commit()
                raise ConnectionError("connection lost during commit")
            await real_commit()

        session.commit = _commit
        call = apply_edit(
            session, bus, await session.get(Task, run_id),
            options={**BASE_OPTIONS, "language": "en"}, start_stage=_stage("transcription"),
            resend=True, lock_token=lock_token,
        )
        if committed:
            await call
        else:
            with pytest.raises(ConnectionError):
                await call

    stored = await _run(factory, run_id)
    if committed:
        assert stored.status == TaskStatus.queued
        assert stored.options["language"] == "en"
        assert stored.edit_lock_token is None and stored.pending_edit is None
        assert (await _steps(factory, run_id))["transcribe_segments"] == "pending"
        assert not (root / "asr/segments_raw.json").exists()
        assert not (root / "outputs/transcript.json").exists()
        assert (await _rows(factory, rec_id))[0] == []
        # What was cleared is in the edit's version.
        assert len(_versions(root)) == len(versions) + 1
        assert (_versions(root)[-1] / "outputs/transcript.txt").read_text() == "rerun words"
        # The dialog is answered and the worker woken, as for any applied edit.
        assert bus.queued == 1
        assert bus.statuses() == ["queued"]
        return
    assert stored.status == TaskStatus.paused
    assert stored.options["language"] is None
    assert stored.edit_lock_token == lock_token
    assert (await _steps(factory, run_id))["transcribe_segments"] == "completed"
    assert _files(root) == files
    assert await _rows(factory, rec_id) == rows
    assert [p.name for p in _versions(root)] == versions
    assert (bus.queued, bus.events) == (0, [])


# --- a Start while a donor's result is being copied (vts-6uwx) -------------------


@pytest.mark.asyncio
async def test_an_edit_stored_during_a_donor_clone_sends_the_run_to_the_pipeline(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The clone saw no edit, then the dialog's Start was accepted (202) while
    it copied. The donor's result was made with the old settings: the clone is
    given up, nothing of the donor stays in the run's directory, and the
    pipeline's first boundary applies the edit."""
    import vts.pipeline.processor as processor_module

    real_try_clone = TaskProcessor._try_donor_clone
    _app, factory = authed_app
    donor_id, _donor_rec = await _seed(factory, tmp_path / "donor")
    root = tmp_path / "art"
    run_id, rec_id = await _queued_first_run(factory, root)
    before = _files(root)

    async def _no_other_run(self, task) -> bool:
        return False

    async def _the_donor(self, **kwargs):
        return await self.get_task_by_id(donor_id)

    monkeypatch.setattr(Repo, "has_other_run", _no_other_run)
    monkeypatch.setattr(Repo, "find_completed_donor", _the_donor)

    loop = asyncio.get_running_loop()
    real_copy = processor_module.cow_copy_dir

    def _copy_while_the_user_starts(src, dst, **kwargs):
        real_copy(src, dst, **kwargs)
        asyncio.run_coroutine_threadsafe(_store_edit(
            client, factory, rec_id, run_id,
            options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
        ), loop).result(timeout=10)

    monkeypatch.setattr(processor_module, "cow_copy_dir", _copy_while_the_user_starts)
    finished = _fake_steps(monkeypatch, ["download"], {})
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    monkeypatch.setattr(TaskProcessor, "_try_donor_clone", real_try_clone)
    proc.settings.features_donor_clone = True
    assert await _dequeue(factory) == run_id

    await proc.process_task(run_id)

    stored = await _run(factory, run_id)
    assert stored.status == TaskStatus.queued
    assert stored.options["prompts"] == WITH_NOTE
    assert await _pending_edit_is_sql_null(factory, run_id)
    assert finished == []
    files = _files(root)
    # The run's own log, not the donor's.
    assert b"first run log" not in files.pop("logs/task.log")
    assert files == before
    assert (await _rows(factory, rec_id))[0] == []
    assert [e["status"] for e in _status_events(redis, run_id)] == ["running", "queued"]


@pytest.mark.asyncio
async def test_a_donor_clone_leaves_only_the_donors_files(authed_app, tmp_path):
    """Copied aside first, then moved in: no trace of the side copy."""
    _app, factory = authed_app
    donor_id, _donor_rec = await _seed(factory, tmp_path / "donor")
    root = tmp_path / "art"
    run_id, _rec = await _queued_first_run(factory, root)
    donor_files = _files(tmp_path / "donor")
    proc = _make_processor(factory, _Bus(), tmp_path)

    async with factory() as session:
        repo = Repo(session)
        await proc._clone_from_donor(
            session, repo, await repo.get_task_by_id(run_id), await repo.get_task_by_id(donor_id),
        )
        await session.commit()

    assert _files(root) == donor_files
    assert sorted(p.name for p in root.iterdir()) == sorted(
        p.name for p in (tmp_path / "donor").iterdir()
    )
    assert (await _run(factory, run_id)).status == TaskStatus.completed


@pytest.mark.asyncio
@pytest.mark.parametrize("path, committed", [("dialog", False), ("worker", True)])
async def test_what_others_do_to_the_run_does_not_say_whether_the_edit_committed(
    authed_app, redis, tmp_path, path, committed,
):
    """Between the commit that raised and the look at the database another
    page acts on the run. The dialog's lock was released though its edit did
    not commit: the files must come back. A new edit is pending though this
    one did commit: the files must stay cleared."""
    from vts.services import edit_lock
    from vts.services.reprocess import apply_edit

    _app, factory = authed_app
    root = tmp_path / "art"
    _rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    files, versions = _files(root), [p.name for p in _versions(root)]
    edit = {
        "options": {**BASE_OPTIONS, "language": "en"}, "start_stage": "transcription",
        "resend": True,
    }
    later = {**edit, "options": {**BASE_OPTIONS, "language": "de"}}
    token = None
    if path == "dialog":
        async with factory() as session:
            held = await edit_lock.acquire(
                session, None, await session.get(Task, run_id), now=utcnow(),
            )
            await session.commit()
            token = held.token
    else:
        await _set(factory, run_id, pending_edit=edit)

    async with factory() as session:
        real_commit = session.commit
        broken = {"left": 1}

        async def _commit():
            if not broken["left"]:
                return await real_commit()
            broken["left"] -= 1
            if committed:
                await real_commit()
                await _set(factory, run_id, pending_edit=later)
            else:
                await session.rollback()
                await _set(factory, run_id, edit_lock_token=None, edit_lock_until=None)
            raise ConnectionError("connection lost during commit")

        session.commit = _commit
        call = apply_edit(
            session, _Bus(), await session.get(Task, run_id),
            options=dict(edit["options"]), start_stage=_stage("transcription"),
            resend=True, lock_token=token,
        )
        if committed:
            await call
        else:
            with pytest.raises(ConnectionError):
                await call

    stored = await _run(factory, run_id)
    if committed:
        assert stored.options["language"] == "en"
        assert stored.pending_edit == later
        assert not (root / "asr/segments_raw.json").exists()
        assert len(_versions(root)) == len(versions) + 1
    else:
        assert stored.options["language"] is None
        assert _files(root) == files
        assert [p.name for p in _versions(root)] == versions


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [True, False])
async def test_an_edit_the_database_cannot_answer_for_is_settled_later(
    authed_app, redis, tmp_path, monkeypatch, committed,
):
    """The connection breaks as the edit commits, and nothing can be read any
    more: whether the rows are the edit's is not known, so neither are the
    files they describe. The caller gets the error that happened, and the
    files are made the rows' own before the run goes on (vts-tidn): cleared
    when the edit had committed, back when it had not."""
    from vts.services.reprocess import apply_edit

    _app, factory = authed_app
    root = tmp_path / "art"
    _rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    files, versions = _files(root), {p.name for p in _versions(root)}

    async with factory() as session:
        async def _gone(*_args, **_kwargs):
            raise ConnectionError("the database is away")

        real_commit = session.commit

        async def _commit():
            await (real_commit() if committed else session.rollback())
            session.scalar = session.refresh = session.execute = _gone
            raise ConnectionError("connection lost during commit")

        session.commit = _commit
        with pytest.raises(ConnectionError, match="lost during commit"):
            await apply_edit(
                session, _Bus(), await session.get(Task, run_id),
                options={**BASE_OPTIONS, "language": "en"},
                start_stage=_stage("transcription"), resend=True,
            )

    # Not known, so what the edit cleared is kept.
    assert versions < {p.name for p in _versions(root)}
    seen = await _files_at_the_first_step(factory, tmp_path, monkeypatch, redis, run_id, root)
    if committed:
        assert "asr/segments_raw.json" not in seen
        assert "outputs/transcript.txt" not in seen
    else:
        assert seen == _without_logs(files)


@pytest.mark.asyncio
async def test_the_mark_of_an_edit_stays_on_the_run(authed_app, client, redis, tmp_path):
    """A bookkeeping id: in no answer and not in the recording's order."""
    from vts.services.recording_meta import recording_options_snapshot

    _app, factory = authed_app
    rec_id, run_id = await _paused_rerun_from_transcription(factory, tmp_path / "art")
    held = await _lock(client, run_id)
    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
    )
    assert resp.status_code == 200, resp.text

    options = (await _run(factory, run_id)).options
    mark = options["edit_id"]
    assert uuid.UUID(mark)
    assert "edit_id" not in recording_options_snapshot(options)
    for url in (
        f"/api/tasks/{run_id}", "/api/tasks", f"/api/recordings/{rec_id}",
        f"/api/recordings/{rec_id}/runs",
    ):
        answer = await client.get(url)
        assert answer.status_code == 200, url
        assert mark not in answer.text and "edit_id" not in answer.text


# --- the API process ends while the files are being swapped (vts-isid) -------


class _Died(BaseException):
    """The process is gone: nothing after this point runs in it."""


async def _rebase_that_dies(authed_app, client, redis, tmp_path, monkeypatch):
    """A paused rerun from Prompts, edited to start from Transcription, whose
    API process ends after the base's files are back and before the commit.
    Returns (factory, root, rec_id, run_id, the original files, the rerun's
    files before the edit)."""
    from vts.services import reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    original = _files(root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    await _set(factory, run.id, status="paused")
    _write(root, "outputs/transcript.txt", "of the rerun")
    mine = _files(root)
    held = await _lock(client, run.id)
    real = reprocess.restore_version

    async def _restore_and_die(*args, **kwargs):
        await real(*args, **kwargs)
        raise _Died()

    def _die(*args, **kwargs):
        raise _Died()

    with monkeypatch.context() as dying:
        dying.setattr(reprocess, "restore_version", _restore_and_die)
        dying.setattr(reprocess, "_undo_edit_files", _die)
        async with factory() as session:
            with pytest.raises(_Died):
                await reprocess.submit_edit(
                    session, _redis_bus(redis), await session.get(Task, run.id),
                    lock_token=uuid.UUID(held["token"]),
                    options={**BASE_OPTIONS, "language": "de"},
                    start_stage=_stage("transcription"), resend=True,
                )
    assert _files(root)["outputs/transcript.txt"] == original["outputs/transcript.txt"]
    return factory, root, rec_id, run.id, original, mine


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["the worker's start", "a resume"])
async def test_an_edit_whose_process_died_mid_swap_is_applied_again(
    authed_app, client, redis, tmp_path, monkeypatch, by,
):
    """The rows say the rerun has a transcript, the files are the base's:
    going on from there would pass the old results off as the new ones."""
    from vts.services.reprocess import apply_pending_edit, settle_paused_pending_edits

    factory, root, rec_id, run_id, original, _mine = await _rebase_that_dies(
        authed_app, client, redis, tmp_path, monkeypatch,
    )

    if by == "a resume":
        resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
        assert resp.json()["results"] == {str(run_id): "queued"}
        # What the worker does before the run's first step.
        async with factory() as session:
            await apply_pending_edit(session, _redis_bus(redis), run_id, requeue=True)
    else:
        async with factory() as session:
            await settle_paused_pending_edits(session, _redis_bus(redis))

    run = await _run(factory, run_id)
    assert (run.options["start_stage"], run.options["language"]) == ("transcription", "de")
    assert run.pending_edit is None
    assert (await _rows(factory, rec_id))[0] == []
    assert "outputs/transcript.txt" not in _files(root)
    base = root / "versions" / run.options["base_version"]
    assert (base / "outputs/transcript.txt").read_bytes() == original["outputs/transcript.txt"]


@pytest.mark.asyncio
async def test_an_edit_that_failed_is_not_applied_later(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The dialog was told it failed."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    before = (await _run(factory, run_id)).options
    held = await _lock(client, run_id)

    async def _fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("vts.services.reprocess.clear_results_from_stage", _fail)
    with pytest.raises(OSError):
        await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
        )

    run = await _run(factory, run_id)
    assert run.pending_edit is None
    assert run.options == before


@pytest.mark.asyncio
async def test_a_run_taken_while_its_edit_was_stored_is_left_to_the_worker(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The dialog's lock ran out as the edit was stored, and a worker took the
    queued run: the edit waits for it, and no file is touched under it."""
    from vts.services import reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    files = _files(root)
    held = await _lock(client, run_id)
    real, calls = reprocess._editable_run, []

    async def _taken_before_the_second_look(session, *args):
        calls.append(1)
        if len(calls) == 2 and not session.in_transaction():
            await _set(factory, run_id, status="running")
        return await real(session, *args)

    monkeypatch.setattr(reprocess, "_editable_run", _taken_before_the_second_look)
    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
    )

    assert (resp.status_code, resp.json()) == (202, {"applied": False, "pending": True})
    run = await _run(factory, run_id)
    assert (run.status, run.edit_lock_token) == (TaskStatus.running, None)
    assert run.pending_edit["options"]["language"] == "en"
    assert _files(root) == files


@pytest.mark.asyncio
async def test_an_edit_refused_after_it_was_stored_is_not_applied_later(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Another page took the lock over in between: this Start answers 409."""
    from vts.services import edit_lock, reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    held = await _lock(client, run_id)
    real, calls = reprocess._editable_run, []

    async def _refused_the_second_time(session, *args):
        calls.append(1)
        if len(calls) == 2:
            raise edit_lock.LockLost()
        return await real(session, *args)

    monkeypatch.setattr(reprocess, "_editable_run", _refused_the_second_time)
    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
    )

    assert resp.status_code == 409
    assert (await _run(factory, run_id)).pending_edit is None


# --- files a failed edit left behind are never run over (vts-isid) -----------


def _without_logs(files: dict[str, bytes]) -> dict[str, bytes]:
    return {rel: data for rel, data in files.items() if not rel.startswith("logs/")}


async def _files_at_the_first_step(
    factory, tmp_path, monkeypatch, redis, run_id, root,
) -> dict[str, bytes] | None:
    """Let a worker take the run, once the dialog's lock has run out: the files
    its first step finds, or None when it never gets to one."""
    seen: list[dict[str, bytes]] = []

    async def _look() -> None:
        seen.append(_without_logs(_files(root)))

    _fake_steps(monkeypatch, ["a_step"], {"a_step": _look})
    await _set(
        factory, run_id, status="queued", edit_lock_token=None, edit_lock_until=None,
    )
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run_id)
    return seen[0] if seen else None


def _marks(root: Path) -> list:
    return [
        mark for version in _versions(root)
        if (mark := json.loads((version / "manifest.json").read_text()).get("edit_swap"))
    ]


def _full_disk(monkeypatch, *names: str) -> None:
    """These functions of `reprocess` meet a full disk."""
    def _raise(*args, **kwargs):
        raise OSError("disk full")

    for name in names:
        monkeypatch.setattr(f"vts.services.reprocess.{name}", _raise)


@pytest.mark.asyncio
async def test_an_edit_that_fails_when_applied_again_leaves_the_runs_own_files(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The API died mid-swap, and applying the edit again fails too. What lay
    there by then was the base's: putting that back is not enough."""
    from vts.services.reprocess import settle_paused_pending_edits

    factory, root, _rec, run_id, _original, mine = await _rebase_that_dies(
        authed_app, client, redis, tmp_path, monkeypatch,
    )
    options = (await _run(factory, run_id)).options

    with monkeypatch.context() as full:
        _full_disk(full, "clear_results_from_stage")
        async with factory() as session:
            assert await settle_paused_pending_edits(session, _redis_bus(redis)) == []

    run = await _run(factory, run_id)
    assert (run.pending_edit, run.options) == (None, options)
    assert _files(root) == mine
    assert _marks(root) == []
    seen = await _files_at_the_first_step(factory, tmp_path, monkeypatch, redis, run_id, root)
    assert seen == _without_logs(mine)


@pytest.mark.asyncio
@pytest.mark.parametrize("left_by", ["a process that died", "an undo that failed"])
async def test_a_run_waits_for_its_own_files_and_gets_them_once_the_disk_has_room(
    authed_app, client, redis, tmp_path, monkeypatch, left_by,
):
    """Nothing can be copied: the edit is dropped, but the run does not go on
    over the base's files. It fails, keeping nothing of theirs as its own
    results, and a Retry goes on over its own once there is room."""
    from vts.services.reprocess import settle_paused_pending_edits

    if left_by == "a process that died":
        factory, root, rec_id, run_id, _original, mine = await _rebase_that_dies(
            authed_app, client, redis, tmp_path, monkeypatch,
        )
        with monkeypatch.context() as full:
            _full_disk(full, "restore_version_files")
            async with factory() as session:
                assert await settle_paused_pending_edits(session, _redis_bus(redis)) == []
    else:
        _app, factory = authed_app
        root = tmp_path / "art"
        _first, rec_id = await _seed(factory, root)
        run = await _start(
            factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"),
        )
        run_id = run.id
        await _set(factory, run_id, status="paused")
        _write(root, "outputs/transcript.txt", "of the rerun")
        mine = _files(root)
        held = await _lock(client, run_id)
        with monkeypatch.context() as full:
            _full_disk(full, "clear_results_from_stage", "restore_version_files")
            with pytest.raises(OSError):
                await _edit(
                    client, rec_id, token=held["token"],
                    options={**BASE_OPTIONS, "language": "de"}, start_stage="transcription",
                )
        await client.request("DELETE", f"/api/tasks/{run_id}/edit-lock", json={
            "token": held["token"], "changed": False,
        })
    assert (await _run(factory, run_id)).pending_edit is None
    assert _files(root)["outputs/transcript.txt"] != b"of the rerun"

    with monkeypatch.context() as full:
        _full_disk(full, "restore_version_files")
        assert await _files_at_the_first_step(
            factory, tmp_path, full, redis, run_id, root,
        ) is None
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.failed
    assert "partial_version" not in run.options

    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "queued"}
    seen = await _files_at_the_first_step(factory, tmp_path, monkeypatch, redis, run_id, root)
    assert seen == _without_logs(mine)
    assert _marks(root) == []


@pytest.mark.asyncio
async def test_a_run_whose_files_cannot_be_put_back_can_be_deleted(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The way out when its own files are gone for good: the recording shows
    its previous version again."""
    factory, root, _rec, run_id, original, _mine = await _rebase_that_dies(
        authed_app, client, redis, tmp_path, monkeypatch,
    )
    _full_disk(monkeypatch, "restore_version_files")

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    assert resp.json()["results"] == {str(run_id): "deleted"}
    assert await _run(factory, run_id) is None
    assert _files(root) == original


@pytest.mark.asyncio
async def test_a_failed_rerun_keeps_its_own_results_not_those_of_a_failed_edit(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The worker applies the edit between steps, and neither that nor putting
    the files back works. The run fails: what it keeps for Retry must be its
    own results, not the base's that lie there."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    _write(root, "outputs/transcript.txt", "of the rerun")
    await _set(factory, run.id, status="queued", pending_edit={
        "options": {**BASE_OPTIONS, "language": "de"}, "start_stage": "transcription",
        "resend": True,
    })
    _fake_steps(monkeypatch, ["a_step"], {})
    _full_disk(monkeypatch, "clear_results_from_stage")
    from vts.services import reprocess

    real, calls = reprocess.restore_version_files, []

    def _fails_once(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise OSError("disk full")
        real(*args, **kwargs)

    monkeypatch.setattr(reprocess, "restore_version_files", _fails_once)
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    failed = await _run(factory, run.id)
    assert failed.status == TaskStatus.failed and failed.pending_edit is None
    partial = root / "versions" / failed.options["partial_version"]
    assert (partial / "outputs/transcript.txt").read_text() == "of the rerun"


@pytest.mark.asyncio
async def test_a_committed_edit_whose_mark_stayed_is_not_undone(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The process ended between the edit's commit and the removal of its mark,
    or that failed: the run starts from the cleared files. Nor does a later
    edit of the run take the first one for one that never committed."""
    from vts.services import reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    held = await _lock(client, run_id)
    real = reprocess.annotate_version

    def _keeps_the_mark(recording, version_id, **entries):
        if entries == {"edit_swap": None}:
            raise OSError("disk full")
        real(recording, version_id, **entries)

    with monkeypatch.context() as full:
        full.setattr(reprocess, "annotate_version", _keeps_the_mark)
        resp = await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
        )
    assert resp.status_code == 200, resp.text
    assert len(_marks(root)) == 1
    cleared = _without_logs(_files(root))
    assert "outputs/transcript.txt" not in cleared

    held = await _lock(client, run_id)
    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "de"}, start_stage="transcription",
    )
    assert resp.status_code == 200, resp.text

    seen = await _files_at_the_first_step(factory, tmp_path, monkeypatch, redis, run_id, root)
    assert seen == cleared
    assert _marks(root) == []


@pytest.mark.asyncio
async def test_a_retry_after_an_edit_died_on_a_parked_run_gets_the_partial_results(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Two swaps lie on top of each other there: the Retry's (the partial
    results come back) and the edit's. Both are undone, the edit's first."""
    from vts.services import reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root, status="failed")
    mine = _files(root)
    async with factory() as session:
        assert await reprocess.recover_failed_reruns(session) == [run_id]
    parked = _files(root)
    assert parked != mine
    held = await _lock(client, run_id)

    def _die(*args, **kwargs):
        raise _Died()

    with monkeypatch.context() as dying:
        dying.setattr(reprocess, "_undo_edit_files", _die)
        dying.setattr(reprocess, "clear_results_from_stage", _die)
        async with factory() as session:
            with pytest.raises(_Died):
                await reprocess.submit_edit(
                    session, _redis_bus(redis), await session.get(Task, run_id),
                    lock_token=uuid.UUID(held["token"]),
                    options={**BASE_OPTIONS, "language": "de"},
                    start_stage=_stage("transcription"), resend=True,
                )
    await _set(factory, run_id, pending_edit=None, edit_lock_token=None, edit_lock_until=None)

    async with factory() as session:
        run = await session.get(Task, run_id)
        await reprocess.settle_edit_files(session, run)
        await session.commit()
    assert _files(root) == parked
    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "queued"}
    seen = await _files_at_the_first_step(factory, tmp_path, monkeypatch, redis, run_id, root)
    assert seen == _without_logs(mine)


# --- what became of a stored edit when its Start failed (vts-isid) -----------


def _database_away(monkeypatch, answers_again_after: int | None) -> list:
    """From the moment an edit clears files the database answers nothing: no
    row can be locked. It comes back after that many tries, or never. Returns
    the tries."""
    from vts.services import reprocess

    real, tries, away = Repo.lock_task, [], []

    async def _lock_task(self, *args, **kwargs):
        if away:
            tries.append(1)
            if answers_again_after is None or len(tries) <= answers_again_after:
                raise ConnectionError("the database is away")
        return await real(self, *args, **kwargs)

    async def _goes_away(*args, **kwargs):
        away.append(1)
        raise ConnectionError("the database is away")

    monkeypatch.setattr(Repo, "lock_task", _lock_task)
    monkeypatch.setattr(reprocess, "clear_results_from_stage", _goes_away)
    monkeypatch.setattr(reprocess, "_WITHDRAW_PAUSES_S", (0.0, 0.0, 0.0))
    return tries


@pytest.mark.asyncio
@pytest.mark.parametrize("back_after", [2, None])
async def test_a_failed_edit_is_withdrawn_or_said_to_be_stored(
    authed_app, client, redis, tmp_path, monkeypatch, back_after,
):
    """The database goes away under the edit. Back in a moment, the stored
    edit is withdrawn and the Start failed. Else it stays and will be applied:
    then the answer must say that, not that the Start failed."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    files = _files(root)
    held = await _lock(client, run_id)
    start = _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
    )

    with monkeypatch.context() as broken:
        _database_away(broken, back_after)
        if back_after is None:
            resp = await start
            assert (resp.status_code, resp.json()) == (409, {"detail": "edit_stored"})
        else:
            with pytest.raises(ConnectionError):
                await start

    run = await _run(factory, run_id)
    assert _files(root) == files
    if back_after is not None:
        assert run.pending_edit is None
        return
    assert run.pending_edit["options"]["language"] == "en"
    seen = await _files_at_the_first_step(factory, tmp_path, monkeypatch, redis, run_id, root)
    assert seen is None  # applied first, which queues the run again
    assert (await _run(factory, run_id)).options["language"] == "en"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["paused", "failed"])
@pytest.mark.parametrize("seen_by", ["the second look", "the withdrawal"])
async def test_an_edit_a_worker_applied_meanwhile_is_not_applied_twice(
    authed_app, client, redis, tmp_path, monkeypatch, status, seen_by,
):
    """A worker started right after the edit was stored, and applied it under
    the run's pause. The Start asked for more: the run is queued."""
    from vts.services import reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root, status=status)
    if status == "failed":
        async with factory() as session:
            assert await reprocess.recover_failed_reruns(session) == [run_id]
    held = await _lock(client, run_id)
    real, calls = reprocess._editable_run, []

    async def _applied_before_the_second_look(session, *args):
        calls.append(1)
        if len(calls) == 2:
            await session.rollback()
            async with factory() as other:
                applied = await reprocess.settle_paused_pending_edits(other, _redis_bus(redis))
            assert applied == [run_id]
            if seen_by == "the withdrawal":
                raise ConnectionError("the database went away for a moment")
        return await real(session, *args)

    monkeypatch.setattr(reprocess, "_editable_run", _applied_before_the_second_look)
    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
    )

    assert (resp.status_code, resp.json()) == (200, {"applied": True})
    run = await _run(factory, run_id)
    assert (run.status, run.pending_edit, run.edit_lock_token) == (TaskStatus.queued, None, None)
    assert run.options["language"] == "en"
    assert not reprocess.is_parked(run) and "partial_version" not in run.options
    edits = [
        v for v in _versions(root)
        if json.loads((v / "manifest.json").read_text())["reason"] == f"edit-{run_id}"
    ]
    assert len(edits) == 1
    assert _status_events(redis, run_id)[-1]["status"] == "queued"
    # The worker takes it, and starts from cleared files.
    assert await _dequeue(factory) == run_id
    seen = await _files_at_the_first_step(factory, tmp_path, monkeypatch, redis, run_id, root)
    assert "outputs/transcript.txt" not in seen


@pytest.mark.asyncio
async def test_an_edit_the_database_lost_sight_of_was_applied_after_all(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The commit went through, its answer was lost, and for a moment nothing
    could be read: once it can, the Start is answered as applied."""
    from vts.services import reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    held = await _lock(client, run_id)
    from vts.services import edit_lock

    real = edit_lock.release

    async def _release(*args, **kwargs):
        await real(*args, **kwargs)
        raise ConnectionError("connection lost during commit")

    async def _cannot_say(*args):
        return None

    monkeypatch.setattr(edit_lock, "release", _release)
    monkeypatch.setattr(reprocess, "_edit_committed", _cannot_say)
    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
    )

    assert (resp.status_code, resp.json()) == (200, {"applied": True})
    run = await _run(factory, run_id)
    assert (run.status, run.options["language"]) == (TaskStatus.queued, "en")
    assert "outputs/transcript.txt" not in _files(root)
    assert _marks(root) == []
