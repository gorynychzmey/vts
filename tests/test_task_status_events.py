"""Every `task_status` event names the recording its run belongs to (vts-6ybt).

A recording has several runs, so a list or a recording page cannot tell from a
task id alone which recording an event is about: a run it has never seen may
be a new run of the recording it shows, or a run of another recording. The
event's `data.recording_id` answers that without a read. A legacy task without
a recording carries null.
"""
from __future__ import annotations

import ast
import json
import uuid
from pathlib import Path

import pytest

from tests.conftest import _TEST_USER_ID

USER = uuid.UUID(_TEST_USER_ID)
VTS_ROOT = Path(__file__).resolve().parent.parent / "vts"


class _CapturingRedis:
    """Enough for RedisBus.notify_queued / publish and the queue cache; keeps
    every published event."""

    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        self.published: list[dict] = []

    async def publish(self, channel, message) -> int:
        if str(channel).endswith("events"):
            self.published.append(json.loads(message))
        return 0

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None) -> None:
        self.store[key] = value

    async def setex(self, key, ttl, value) -> None:
        self.store[key] = value.encode("utf-8") if isinstance(value, str) else value

    async def delete(self, *keys) -> None:
        for key in keys:
            self.store.pop(key, None)

    async def exists(self, *keys) -> int:
        return 0


def _status_events(redis: _CapturingRedis) -> list[tuple[str, str, dict]]:
    return [
        (m["user_id"], m["task_id"], m["data"])
        for m in redis.published if m.get("event") == "task_status"
    ]


@pytest.fixture(autouse=True)
def _tmp_artifacts(monkeypatch, tmp_path):
    # Autouse, so it is set before the app reads its settings.
    monkeypatch.setenv("VTS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))


@pytest.fixture
def wired(authed_app):
    app, factory = authed_app
    redis = _CapturingRedis()
    app.state.redis = redis
    return redis, factory


async def _recording_of(factory, task_id) -> str:
    from vts.db.models import Task

    async with factory() as session:
        task = await session.get(Task, uuid.UUID(str(task_id)))
        assert task.recording_id is not None
        return str(task.recording_id)


@pytest.mark.asyncio
async def test_create_announces_queued_with_its_recording(wired, client):
    redis, factory = wired

    r = await client.post("/api/tasks", json={"url": "https://example.com/v"})

    assert r.status_code == 200, r.text
    task_id = r.json()["id"]
    recording_id = await _recording_of(factory, task_id)
    assert _status_events(redis) == [
        (str(USER), task_id, {"status": "queued", "recording_id": recording_id}),
    ]


@pytest.mark.asyncio
async def test_upload_announces_queued_with_its_recording(wired, client):
    redis, factory = wired

    r = await client.post(
        "/api/tasks/upload",
        files={"file": ("clip.mp4", b"abcdef", "video/mp4")},
        data={"transcript": "true"},
    )

    assert r.status_code == 200, r.text
    task_id = r.json()["id"]
    recording_id = await _recording_of(factory, task_id)
    assert _status_events(redis) == [
        (str(USER), task_id, {"status": "queued", "recording_id": recording_id}),
    ]


@pytest.mark.asyncio
async def test_reprocess_start_announces_queued_with_its_recording(authed_app, tmp_path):
    from tests.test_reprocess_start import BASE_OPTIONS, _Bus, _seed, _stage, _start

    _app, factory = authed_app
    _first, rec_id = await _seed(factory, tmp_path / "art")
    bus = _Bus()

    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"), bus=bus)

    assert [(e["user_id"], e["task_id"], e["event"], e["data"]) for e in bus.events] == [
        (str(USER), str(run.id), "task_status", {"status": "queued", "recording_id": str(rec_id)}),
    ]


def test_the_bus_logs_and_publishes_a_task_status_without_recording_id(caplog):
    """A publisher that forgets the field must not break the run that
    publishes (a raise after the commit could fail a finished rerun): the bus
    logs an error and publishes with recording_id null. The source scan below
    is the loud gate."""
    import asyncio
    import logging

    from vts.core.config import get_settings
    from vts.services.redis_bus import RedisBus

    redis = _CapturingRedis()
    bus = RedisBus(redis, get_settings())
    with caplog.at_level(logging.ERROR, logger="vts.services.redis_bus"):
        asyncio.run(bus.publish_event(
            user_id="u", task_id="t", event="task_status", data={"status": "queued"},
        ))
    assert [(r.levelname, r.getMessage()) for r in caplog.records if r.name == "vts.services.redis_bus"] == [
        ("ERROR", "task_status event for task t has no recording_id; published with null"),
    ]
    assert redis.published == [{
        "user_id": "u", "task_id": "t", "event": "task_status",
        "data": {"status": "queued", "recording_id": None},
    }]
    # Other events need no recording.
    asyncio.run(bus.publish_event(user_id="u", task_id="t", event="step", data={"name": "x"}))
    assert [m["event"] for m in redis.published] == ["task_status", "step"]


def test_task_status_data_shape():
    from vts.services.redis_bus import task_status_data

    rec = uuid.uuid4()
    assert task_status_data("failed", rec, error="boom", failure_code=None) == {
        "status": "failed", "recording_id": str(rec), "error": "boom", "failure_code": None,
    }
    assert task_status_data("archived", None) == {"status": "archived", "recording_id": None}


def _task_status_publishes() -> list[tuple[str, int, str]]:
    """(file, line, how `data` is built) for every publish of a task_status
    event in the package."""
    found = []
    for path in sorted(VTS_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            kwargs = {k.arg: k.value for k in node.keywords if k.arg}
            event = kwargs.get("event")
            if not (isinstance(event, ast.Constant) and event.value == "task_status"):
                continue
            data = kwargs.get("data")
            how = (
                data.func.id if isinstance(data, ast.Call) and isinstance(data.func, ast.Name)
                else type(data).__name__
            )
            found.append((str(path.relative_to(VTS_ROOT)), node.lineno, how))
    return found


def test_every_task_status_publish_builds_its_data_with_the_helper():
    """Structural: a new publisher cannot leave the recording out by building
    the payload by hand."""
    publishes = _task_status_publishes()
    assert len(publishes) >= 10, publishes  # the scan does find them
    assert [p for p in publishes if p[2] != "task_status_data"] == []


# --- the worker ------------------------------------------------------------------


def _proc_status_events(proc) -> list[tuple[str, str, dict]]:
    return [
        (e["user_id"], e["task_id"], e["data"])
        for e in proc.bus.events if e["event"] == "task_status"
    ]


@pytest.mark.asyncio
async def test_worker_announces_running_and_completed_with_the_recording(
    authed_app, tmp_path, monkeypatch,
):
    from tests.test_rerun_lifecycle import _processor
    from tests.test_reprocess_start import BASE_OPTIONS, _seed, _stage, _start

    _app, factory = authed_app
    _first, rec_id = await _seed(factory, tmp_path / "art")
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: [])
    proc = _processor(factory, tmp_path, monkeypatch)

    await proc.process_task(run.id)

    rec = str(rec_id)
    assert _proc_status_events(proc) == [
        (str(USER), str(run.id), {"status": "running", "recording_id": rec}),
        (str(USER), str(run.id), {"status": "completed", "recording_id": rec}),
    ]


@pytest.mark.asyncio
async def test_worker_announces_a_failure_with_the_recording(authed_app, tmp_path, monkeypatch):
    from tests.test_rerun_lifecycle import _fail_a_rerun_from_transcription, _run

    factory, _root, rec_id, run_id, _before, _calls, proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )

    stored = await _run(factory, run_id)
    rec = str(rec_id)
    assert _proc_status_events(proc) == [
        (str(USER), str(run_id), {"status": "running", "recording_id": rec}),
        (str(USER), str(run_id), {
            "status": "failed", "recording_id": rec,
            "error": stored.error_message, "failure_code": None,
        }),
    ]
    assert stored.error_message  # the event carries the stored error, not None


@pytest.mark.asyncio
async def test_worker_announces_a_pause_with_the_recording(authed_app, tmp_path, monkeypatch):
    from tests.test_rerun_lifecycle import _processor
    from tests.test_reprocess_start import BASE_OPTIONS, _seed, _stage, _start
    from vts.pipeline.processor import TaskPaused

    _app, factory = authed_app
    _first, rec_id = await _seed(factory, tmp_path / "art")
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: ["summarize_final"])

    class _Pauses:
        lane = None

        async def already_done(self, ctx, st):
            return False

        async def run(self, ctx, st):
            # The user's pause, as the step finds it: its flag is up.
            asked.append(st.task_id)
            raise TaskPaused()

    asked: list = []

    async def _requested(task_id) -> bool:
        return task_id in asked

    monkeypatch.setattr("vts.pipeline.processor.resolve_step", lambda name: _Pauses())
    proc = _processor(factory, tmp_path, monkeypatch)
    monkeypatch.setattr(proc.bus, "is_pause_requested", _requested)

    await proc.process_task(run.id)

    rec = str(rec_id)
    assert _proc_status_events(proc) == [
        (str(USER), str(run.id), {"status": "running", "recording_id": rec}),
        (str(USER), str(run.id), {"status": "paused", "recording_id": rec}),
    ]


@pytest.mark.asyncio
async def test_worker_announces_awaiting_input_with_the_recording(
    authed_app, tmp_path, monkeypatch,
):
    from tests.test_rerun_lifecycle import _processor
    from tests.test_reprocess_start import BASE_OPTIONS, _seed, _stage, _start
    from vts.pipeline.processor import TaskAwaitingInput

    _app, factory = authed_app
    _first, rec_id = await _seed(factory, tmp_path / "art")
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: ["summarize_final"])

    class _Waits:
        lane = None

        async def already_done(self, ctx, st):
            return False

        async def run(self, ctx, st):
            raise TaskAwaitingInput("match_speakers")

    monkeypatch.setattr("vts.pipeline.processor.resolve_step", lambda name: _Waits())
    proc = _processor(factory, tmp_path, monkeypatch)

    await proc.process_task(run.id)

    rec = str(rec_id)
    assert _proc_status_events(proc) == [
        (str(USER), str(run.id), {"status": "running", "recording_id": rec}),
        (str(USER), str(run.id), {
            "status": "awaiting_input", "recording_id": rec, "awaiting_step": "match_speakers",
        }),
    ]


@pytest.mark.asyncio
async def test_lane_flips_announce_the_recording(authed_app):
    """waiting/running from a contended lane (PipelineContext.mark_waiting /
    mark_running) read the run's recording from the database."""
    from tests.test_reprocess_start import _Bus
    from vts.db.repo import Repo
    from vts.db.models import TaskStatus
    from vts.pipeline.context import PipelineContext

    _app, factory = authed_app
    async with factory() as session:
        task = await Repo(session).create_task(
            user_id=USER, source_url="https://example.com/v", options={}, artifact_dir="/tmp/lane",
        )
        task.status = TaskStatus.running
        await session.commit()
        task_id, rec_id = task.id, task.recording_id
    ctx = PipelineContext.__new__(PipelineContext)
    ctx.session_factory = factory
    ctx.bus = _Bus()

    await ctx.mark_waiting(task_id, str(USER), "gpu")
    await ctx.mark_running(task_id, str(USER))

    assert [(e["task_id"], e["event"], e["data"]) for e in ctx.bus.events] == [
        (str(task_id), "task_status", {"status": "waiting", "recording_id": str(rec_id), "queue": "gpu"}),
        (str(task_id), "task_status", {"status": "running", "recording_id": str(rec_id)}),
    ]


# --- fix round 1: pause/resume, donor clone, pause between steps ---------------


async def _run_of_recording(factory, status) -> tuple[uuid.UUID, uuid.UUID]:
    from vts.db.models import TaskStatus
    from vts.db.repo import Repo

    async with factory() as session:
        task = await Repo(session).create_task(
            user_id=USER, source_url="https://example.com/v", options={}, artifact_dir="/tmp/pr",
        )
        task.status = TaskStatus(status)
        await session.commit()
        return task.id, task.recording_id


@pytest.mark.asyncio
async def test_pause_announces_paused_with_the_recording(wired, client):
    redis, factory = wired
    task_id, rec_id = await _run_of_recording(factory, "queued")

    r = await client.post("/api/tasks/pause", json={"task_ids": [str(task_id)]})

    assert r.json()["results"] == {str(task_id): "paused"}
    assert _status_events(redis) == [
        (str(USER), str(task_id), {"status": "paused", "recording_id": str(rec_id)}),
    ]


@pytest.mark.asyncio
async def test_a_refused_pause_announces_nothing(wired, client):
    redis, factory = wired
    task_id, _rec = await _run_of_recording(factory, "completed")

    r = await client.post("/api/tasks/pause", json={"task_ids": [str(task_id)]})

    assert r.json()["results"] == {str(task_id): "cannot_pause:completed"}
    assert _status_events(redis) == []


@pytest.mark.asyncio
async def test_resume_announces_queued_with_the_recording(wired, client):
    redis, factory = wired
    task_id, rec_id = await _run_of_recording(factory, "paused")

    r = await client.post("/api/tasks/resume", json={"task_ids": [str(task_id)]})

    assert r.json()["results"] == {str(task_id): "queued"}
    assert _status_events(redis) == [
        (str(USER), str(task_id), {"status": "queued", "recording_id": str(rec_id)}),
    ]


class _EventsDownRedis(_CapturingRedis):
    """Redis whose event channel fails: the pause and queue keys still work."""

    async def publish(self, channel, message) -> int:
        if str(channel).endswith("events"):
            raise ConnectionError("redis events channel down")
        return await super().publish(channel, message)


@pytest.mark.asyncio
@pytest.mark.parametrize(("action", "before", "after"), [
    ("pause", "queued", "paused"),
    ("resume", "paused", "queued"),
])
async def test_a_failing_announce_leaves_pause_and_resume_done(
    authed_app, client, action, before, after,
):
    """The announce follows the commit and is a courtesy: an event channel
    that raises leaves the operation answered 200 and the status changed."""
    from vts.db.models import Task, TaskStatus

    app, factory = authed_app
    app.state.redis = _EventsDownRedis()
    task_id, _rec = await _run_of_recording(factory, before)

    r = await client.post(f"/api/tasks/{action}", json={"task_ids": [str(task_id)]})

    assert r.status_code == 200, r.text
    assert r.json()["results"] == {str(task_id): after}
    async with factory() as session:
        assert (await session.get(Task, task_id)).status == TaskStatus(after)


@pytest.mark.asyncio
async def test_retry_of_a_parked_rerun_announces_queued(authed_app, client, tmp_path, monkeypatch):
    """Retry restores the run's partial version: the Library row must learn
    at once that the content changed, not when a worker picks the run up."""
    from tests.test_rerun_lifecycle import _fail_a_rerun_from_transcription

    # Restoring a version re-indexes; no embedding service in tests.
    monkeypatch.setattr("vts.services.indexing._embedding_model", lambda settings: "")
    factory, _root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    app, _factory = authed_app
    redis = _CapturingRedis()
    app.state.redis = redis

    r = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})

    assert r.json()["results"] == {str(run_id): "queued"}
    assert _status_events(redis) == [
        (str(USER), str(run_id), {"status": "queued", "recording_id": str(rec_id)}),
    ]


@pytest.mark.asyncio
async def test_a_refused_resume_announces_nothing(wired, client):
    redis, factory = wired
    task_id, _rec = await _run_of_recording(factory, "running")

    r = await client.post("/api/tasks/resume", json={"task_ids": [str(task_id)]})

    assert r.json()["results"] == {str(task_id): "cannot_resume:running"}
    assert _status_events(redis) == []


@pytest.mark.asyncio
async def test_donor_clone_announces_completed_with_the_recording(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from tests.test_process_task_donor_clone import (
        _CapturingBus, _make_engine_and_task, _make_processor,
    )
    from vts.db.models import Task
    from vts.db.repo import Repo

    _engine, session_factory, tid = await _make_engine_and_task(tmp_path)
    async with session_factory() as session:
        task = await session.get(Task, tid)
        await Repo(session).upsert_recording_for_task(task)
        await session.commit()
        rec_id = task.recording_id
    assert rec_id is not None
    bus = _CapturingBus()
    proc = _make_processor(session_factory, bus)
    donor = SimpleNamespace(id=uuid.uuid4())

    async def _find(self, **kwargs):
        return donor

    async def _clone(self, session, repo, task, donor):
        return None

    monkeypatch.setattr(Repo, "find_completed_donor", _find)
    monkeypatch.setattr(type(proc), "_clone_from_donor", _clone)

    await proc.process_task(tid)

    assert [(e["task_id"], e["data"]) for e in bus.events if e["event"] == "task_status"] == [
        (str(tid), {"status": "completed", "recording_id": str(rec_id)}),
    ]


@pytest.mark.asyncio
async def test_a_pause_that_interrupts_a_step_announces_paused_with_the_recording(
    authed_app, tmp_path, monkeypatch,
):
    """A pause the worker pool delivers as a cancellation of the running step
    (processor._record_cancellation), not a TaskPaused a step raises."""
    import asyncio

    from tests.test_rerun_lifecycle import _processor
    from tests.test_reprocess_start import BASE_OPTIONS, _seed, _stage, _start

    _app, factory = authed_app
    _first, rec_id = await _seed(factory, tmp_path / "art")
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: ["summarize_final"])
    proc = _processor(factory, tmp_path, monkeypatch)
    pause = {"requested": False}

    async def _requested(task_id) -> bool:
        return pause["requested"]

    proc.bus.is_pause_requested = _requested

    class _Interrupted:
        lane = None

        async def already_done(self, ctx, st):
            return False

        async def run(self, ctx, st):
            pause["requested"] = True
            raise asyncio.CancelledError()

    monkeypatch.setattr("vts.pipeline.processor.resolve_step", lambda name: _Interrupted())

    with pytest.raises(asyncio.CancelledError):
        await proc.process_task(run.id)

    rec = str(rec_id)
    assert _proc_status_events(proc) == [
        (str(USER), str(run.id), {"status": "running", "recording_id": rec}),
        (str(USER), str(run.id), {"status": "paused", "recording_id": rec}),
    ]
