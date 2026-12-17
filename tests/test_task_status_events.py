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


def test_the_bus_refuses_a_task_status_without_recording_id():
    """A publisher that forgets the field fails loudly, not silently."""
    import asyncio

    from vts.core.config import get_settings
    from vts.services.redis_bus import RedisBus

    redis = _CapturingRedis()
    bus = RedisBus(redis, get_settings())
    with pytest.raises(ValueError, match="recording_id"):
        asyncio.run(bus.publish_event(
            user_id="u", task_id="t", event="task_status", data={"status": "queued"},
        ))
    assert redis.published == []
    # Other events need no recording.
    asyncio.run(bus.publish_event(user_id="u", task_id="t", event="step", data={"name": "x"}))
    assert [m["event"] for m in redis.published] == ["step"]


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
            raise TaskPaused()

    monkeypatch.setattr("vts.pipeline.processor.resolve_step", lambda name: _Pauses())
    proc = _processor(factory, tmp_path, monkeypatch)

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
