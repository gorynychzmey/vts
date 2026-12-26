"""The worker outlives a Redis outage of any length (vts-8p5y).

An error of the pool's flag lookups used to end `worker_loop`, whose teardown
cancels every run in hand. The cases here run the real loop, pool, bus and
(mostly) processor over a Redis that goes away and comes back.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from types import SimpleNamespace

import pytest
from redis.exceptions import BusyLoadingError, DataError, NoPermissionError, ResponseError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

import vts.delivery.consumer as consumer_mod
import vts.pipeline.processor as processor_mod
import vts.services.redis_outage as outage_mod
import vts.worker.main as main_mod
from tests.test_edit_apply import (  # noqa: F401 - fixtures
    BASE_OPTIONS,
    _edit,
    _flags,
    _lock,
    _no_embeddings,
    _pool,
    _processor,
    _queued_first_run,
    _redis_bus,
    _run,
    _set,
    _store_edit,
    _until,
    _wire_redis,
)
from tests.test_edit_lock import _CapturingRedis
from tests.test_worker_holds_run import STEPS, _rerun, _status_is, _steps_that_tell_their_settings, _write
from vts.db.models import Recording, TaskStatus
from vts.delivery.consumer import delivery_loop
from vts.pipeline.processor import TaskAwaitingInput
from vts.services.reprocess import PAUSE_WITHDRAWN_KEY
from vts.worker.lanes import LaneManager


class _PubSub:
    def __init__(self, redis: _Redis) -> None:
        self._redis = redis
        self._messages: asyncio.Queue = asyncio.Queue()
        self.channels: set[str] = set()

    async def subscribe(self, channel: str) -> None:
        await self._redis.answer()
        self.channels.add(channel)
        self._redis.subscriptions.append(self)

    async def unsubscribe(self, *_channels) -> None:
        await self._redis.answer()

    async def aclose(self) -> None:
        if self in self._redis.subscriptions:
            self._redis.subscriptions.remove(self)

    async def listen(self):
        while True:
            message = await self._messages.get()
            if message is None:
                raise RedisConnectionError("connection closed by server")
            yield message


class _Redis(_CapturingRedis):
    """An in-memory Redis with a switch: away, every call is refused and the
    subscriptions break; silent, every call waits for an answer and the
    subscriptions stay, dead."""

    def __init__(self) -> None:
        super().__init__()
        self.away = False
        self.silent = False
        self.refused = 0
        self.subscriptions: list[_PubSub] = []

    async def answer(self) -> None:
        if self.away:
            self.refused += 1
            if self.silent:
                await asyncio.Event().wait()
            raise RedisConnectionError("connection refused")

    def go_away(self, *, silent: bool = False) -> None:
        self.away, self.silent = True, silent
        if silent:
            return
        for sub in self.subscriptions:
            sub._messages.put_nowait(None)

    def pubsub(self) -> _PubSub:
        return _PubSub(self)

    async def aclose(self) -> None:
        return None

    async def publish(self, channel, message) -> int:
        await self.answer()
        for sub in self.subscriptions:
            if channel in sub.channels:
                sub._messages.put_nowait({"type": "message"})
        return await super().publish(channel, message)

    async def set(self, key, value, ex=None) -> None:
        await self.answer()
        await super().set(key, value, ex=ex)

    async def setex(self, key, ttl, value) -> None:
        await self.answer()
        await super().setex(key, ttl, value)

    async def delete(self, *keys) -> None:
        await self.answer()
        await super().delete(*keys)

    async def exists(self, *keys) -> int:
        await self.answer()
        return await super().exists(*keys)


@pytest.fixture
def redis(authed_app):
    app, _factory = authed_app
    app.state.redis = fake = _Redis()
    return fake


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    """A tracker of its own for each test, and no waits of seconds."""
    monkeypatch.setattr(outage_mod, "redis_outage", outage_mod.RedisOutage())
    monkeypatch.setattr(main_mod, "redis_outage", outage_mod.redis_outage, raising=False)
    monkeypatch.setattr(outage_mod, "_RESUBSCRIBE_PAUSE_S", 0.01)
    monkeypatch.setattr(outage_mod, "_ANSWER_LIMIT_S", 0.05, raising=False)
    monkeypatch.setattr(outage_mod, "_QUIET_S", 0.05, raising=False)
    monkeypatch.setattr(main_mod, "_UNHELD_SWEEP_S", 0.0)


@contextlib.asynccontextmanager
async def _worker(monkeypatch, factory, redis, proc):
    """The real `worker_loop` with the given processor, without the start-up
    recovery and the other background loops."""
    async def _nothing(*args, **kwargs):
        return None

    settings = main_mod.get_settings().model_copy(update={
        "progress_weights_enabled": False, "upload_gc_enabled": False,
        "session_gc_enabled": False, "worker_max_active_tasks": 1,
    })
    monkeypatch.setattr(main_mod, "get_settings", lambda: settings)
    monkeypatch.setattr(main_mod, "SessionLocal", factory)
    monkeypatch.setattr(main_mod, "make_redis", lambda url: redis)
    monkeypatch.setattr(main_mod, "TaskProcessor", lambda **kwargs: proc)
    for name in (
        "recover_pending_tasks", "reconcile_diarization_jobs", "_finish_archives",
        "_versions_gc_loop", "delivery_loop",
    ):
        monkeypatch.setattr(main_mod, name, _nothing)
    worker = asyncio.create_task(main_mod.worker_loop())
    try:
        yield worker
    finally:
        worker.cancel()
        with contextlib.suppress(asyncio.CancelledError, RedisConnectionError):
            await worker


async def _nothing(*args) -> None:
    return None


async def _refused(redis, times: int = 3) -> None:
    """Wait until Redis has refused some more calls: the outage was met."""
    wanted = redis.refused + times

    async def _met() -> bool:
        return redis.refused >= wanted

    await _until(_met, tries=500)


def _blocking(inside: asyncio.Event, go_on: asyncio.Event):
    async def _step() -> None:
        inside.set()
        await go_on.wait()
    return _step


# --- the loop -----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("silent", [False, True])
async def test_a_running_run_outlives_the_outage_and_completes(
    authed_app, client, redis, tmp_path, monkeypatch, silent,
):
    """Its step ends, and the next ones start and end, while Redis is away."""
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    inside, go_on = asyncio.Event(), asyncio.Event()
    finished = _steps_that_tell_their_settings(
        monkeypatch, tmp_path / "art", {"transcribe_segments": _blocking(inside, go_on)},
    )
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    async with _worker(monkeypatch, factory, redis, proc) as worker:
        await asyncio.wait_for(inside.wait(), timeout=10)
        redis.go_away(silent=silent)
        await _refused(redis)
        go_on.set()
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=500)
        assert (await _run(factory, run_id)).status == TaskStatus.completed
        assert finished == STEPS
        assert not worker.done()


@pytest.mark.asyncio
async def test_a_failure_handler_finishes_the_restore_during_the_outage(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    inside, go_on = asyncio.Event(), asyncio.Event()

    async def _fail() -> None:
        raise RuntimeError("no such model")

    _steps_that_tell_their_settings(
        monkeypatch, tmp_path / "art", {"transcribe_segments": _fail},
    )
    real = processor_mod.on_rerun_failed

    async def _slow_restore(*args, **kwargs):
        inside.set()
        await go_on.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(processor_mod, "on_rerun_failed", _slow_restore)
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    async with _worker(monkeypatch, factory, redis, proc) as worker:
        await asyncio.wait_for(inside.wait(), timeout=10)
        redis.go_away()
        await _refused(redis)
        go_on.set()

        async def _restored() -> bool:
            return (await _run(factory, run_id)).options.get("base_restored") is True

        await _until(_restored, tries=300)
        assert not worker.done()
    assert (await _run(factory, run_id)).status == TaskStatus.failed


@pytest.mark.asyncio
async def test_a_renewed_subscription_wakes_the_loop(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """A run queued while nobody listened is taken when Redis is back, not at
    the idle loop's next look seconds later; and so is one announced on the new
    subscription."""
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    await _set(factory, run_id, status="paused")
    _steps_that_tell_their_settings(monkeypatch, tmp_path / "art", {})
    ticks = 0
    real = main_mod.WorkerPool.tick

    async def _tick(self) -> bool:
        nonlocal ticks
        result = await real(self)
        ticks += 1
        return result

    monkeypatch.setattr(main_mod.WorkerPool, "tick", _tick)
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))

    async def _idle() -> bool:
        return ticks > 0 and bool(redis.subscriptions)

    async with _worker(monkeypatch, factory, redis, proc):
        await _until(_idle)
        redis.go_away()
        await _refused(redis)
        await _set(factory, run_id, status="queued")
        redis.away = False
        started = time.monotonic()
        await _until(_status_is(factory, run_id, "completed"), tries=200)

        # Idle again: the message on the new subscription wakes it.
        await asyncio.sleep(0.3)
        seen = ticks

        async def _woken() -> bool:
            return ticks > seen

        await _redis_bus(redis).notify_queued()
        await _until(_woken, tries=200)
        assert time.monotonic() - started < 4.5, "the idle wait ran out instead"


@pytest.mark.asyncio
@pytest.mark.parametrize("silent", [False, True])
async def test_a_shutdown_during_the_outage_is_prompt(
    authed_app, client, redis, tmp_path, monkeypatch, silent,
):
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    inside = asyncio.Event()
    _steps_that_tell_their_settings(
        monkeypatch, tmp_path / "art",
        {"transcribe_segments": _blocking(inside, asyncio.Event())},
    )
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    async with _worker(monkeypatch, factory, redis, proc) as worker:
        await asyncio.wait_for(inside.wait(), timeout=10)
        redis.go_away(silent=silent)
        await _refused(redis)
        assert not worker.done()
        started = time.monotonic()
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(worker, timeout=5)
        assert time.monotonic() - started < 1.0
    # For the start-up requeue, as after any shutdown.
    assert (await _run(factory, run_id)).status == TaskStatus.running


@pytest.mark.asyncio
async def test_the_outage_is_logged_once_and_its_end_once(
    authed_app, client, redis, tmp_path, monkeypatch, caplog,
):
    _app, factory = authed_app
    await _rerun(factory, tmp_path / "art")
    inside = asyncio.Event()
    _steps_that_tell_their_settings(
        monkeypatch, tmp_path / "art",
        {"transcribe_segments": _blocking(inside, asyncio.Event())},
    )
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    async with _worker(monkeypatch, factory, redis, proc):
        await asyncio.wait_for(inside.wait(), timeout=10)
        caplog.set_level(logging.INFO)
        caplog.clear()
        redis.go_away()
        await _refused(redis, times=20)
        redis.away = False

        async def _said() -> bool:
            return any("answers again" in r.getMessage() for r in caplog.records)

        await _until(_said)
        await asyncio.sleep(0.05)
    said = [r for r in caplog.records if r.name == outage_mod.__name__]
    assert [r.levelname for r in said] == ["WARNING", "INFO"]
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == said[:1]


# --- the reprocess dialog at a step boundary ----------------------------------


async def _at_the_end_of(step, authed_app, redis, tmp_path, monkeypatch):
    """A worker inside `step`; the events that say so and let it end."""
    # A silent Redis breaks no subscription, whose renewal would wake the loop.
    monkeypatch.setattr(main_mod, "_IDLE_WAIT_S", 0.05)
    _app, factory = authed_app
    rec_id, run_id = await _rerun(factory, tmp_path / "art")
    inside, go_on = asyncio.Event(), asyncio.Event()
    finished = _steps_that_tell_their_settings(
        monkeypatch, tmp_path / "art", {step: _blocking(inside, go_on)},
    )
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    return factory, rec_id, run_id, inside, go_on, finished, proc


def _edit_is_settled(factory, run_id):
    async def _check() -> bool:
        run = await _run(factory, run_id)
        return run.pending_edit is None or run.status.value in ("completed", "failed")
    return _check


_BOUNDARIES = pytest.mark.parametrize(("step", "silent"), [
    ("transcribe_segments", False), ("transcribe_segments", True), (STEPS[-1], False), (STEPS[-1], True),
])


@pytest.mark.asyncio
@_BOUNDARIES
async def test_a_stored_edit_is_applied_during_the_outage(
    authed_app, client, redis, tmp_path, monkeypatch, step, silent,
):
    """At the boundary, not after it and not over it: the run waits in the
    queue with the new settings, and runs with them when Redis is back."""
    factory, rec_id, run_id, inside, go_on, finished, proc = await _at_the_end_of(
        step, authed_app, redis, tmp_path, monkeypatch)
    async with _worker(monkeypatch, factory, redis, proc) as worker:
        await asyncio.wait_for(inside.wait(), timeout=10)
        held = await _lock(client, run_id)
        resp = await _edit(
            client, rec_id, token=held["token"], options={**BASE_OPTIONS, "language": "de"},
            start_stage="transcription",
        )
        assert resp.status_code == 202, resp.text
        redis.go_away(silent=silent)
        await _refused(redis)
        go_on.set()
        await _until(_edit_is_settled(factory, run_id))
        run = await _run(factory, run_id)
        # `running` if the pool looked before the run's coroutine had ended
        # (`hold_active`; the test below makes sure of it).
        assert run.status in (TaskStatus.queued, TaskStatus.running)
        assert (run.error_message, run.options["language"]) == (None, "de")
        done = len(finished)
        redis.away = False
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=500)
        assert (await _run(factory, run_id)).status == TaskStatus.completed
        assert finished[done:] == STEPS
        assert not worker.done()


@pytest.mark.asyncio
@_BOUNDARIES
async def test_an_applied_edit_the_pool_still_holds_is_queued_after_the_outage(
    authed_app, client, redis, tmp_path, monkeypatch, step, silent,
):
    """The pool looks between the edit's commit and the end of the run's
    coroutine and puts the run back to `running`. Nobody works on it then:
    it is queued when Redis is back, and runs with the new settings."""
    factory, rec_id, run_id, inside, go_on, finished, proc = await _at_the_end_of(
        step, authed_app, redis, tmp_path, monkeypatch)
    real, put_back = proc.bus.notify_queued, asyncio.Event()
    settle, reaped = main_mod.WorkerPool._settle_let_go, asyncio.Event()

    async def _settle(pool, task_id, **kwargs) -> bool:
        queued = await settle(pool, task_id, **kwargs)
        reaped.set()
        return queued

    monkeypatch.setattr(main_mod.WorkerPool, "_settle_let_go", _settle)

    async def _notify_once_the_pool_has_looked() -> None:
        if not put_back.is_set():
            assert (await _run(factory, run_id)).status == TaskStatus.queued
            await _until(_status_is(factory, run_id, "running"))
            put_back.set()
        await real()

    async with _worker(monkeypatch, factory, redis, proc) as worker:
        await asyncio.wait_for(inside.wait(), timeout=10)
        held = await _lock(client, run_id)
        resp = await _edit(
            client, rec_id, token=held["token"], options={**BASE_OPTIONS, "language": "de"},
            start_stage="transcription",
        )
        assert resp.status_code == 202, resp.text
        redis.go_away(silent=silent)
        await _refused(redis)
        monkeypatch.setattr(proc.bus, "notify_queued", _notify_once_the_pool_has_looked)
        go_on.set()
        await asyncio.wait_for(put_back.wait(), timeout=10)
        # Reaped while Redis is still away, which leaves the run to the sweep.
        await asyncio.wait_for(reaped.wait(), timeout=10)
        assert (await _run(factory, run_id)).status == TaskStatus.running
        done = len(finished)
        redis.away = False
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=500)
        run = await _run(factory, run_id)
        assert (run.status, run.options["language"]) == (TaskStatus.completed, "de")
        assert finished[done:] == STEPS
        assert not worker.done()


@pytest.mark.asyncio
@_BOUNDARIES
async def test_an_open_dialog_pauses_the_run_during_the_outage(
    authed_app, client, redis, tmp_path, monkeypatch, step, silent,
):
    """For the dialog, so that closing it unchanged lets the run go on."""
    factory, _rec_id, run_id, inside, go_on, finished, proc = await _at_the_end_of(
        step, authed_app, redis, tmp_path, monkeypatch)
    async with _worker(monkeypatch, factory, redis, proc):
        await asyncio.wait_for(inside.wait(), timeout=10)
        held = await _lock(client, run_id)
        redis.go_away(silent=silent)
        await _refused(redis)
        go_on.set()
        await _until(_status_is(factory, run_id, "paused", "completed", "failed"))
        run = await _run(factory, run_id)
        assert (run.status, run.paused_for_edit) == (TaskStatus.paused, True)
        redis.away = False
        resp = await client.request(
            "DELETE", f"/api/tasks/{run_id}/edit-lock",
            json={"token": held["token"], "changed": False},
        )
        assert resp.status_code == 204, resp.text
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=500)
        assert (await _run(factory, run_id)).status == TaskStatus.completed
        assert finished == STEPS


@pytest.mark.asyncio
@pytest.mark.parametrize("silent", [False, True])
@pytest.mark.parametrize("edited", [False, True])
async def test_a_users_pause_beside_the_dialog_holds_during_the_outage(
    authed_app, client, redis, tmp_path, monkeypatch, edited, silent,
):
    """The row says that the user paused the run, whatever Redis does: it
    neither goes on under the open dialog, nor is it queued by the edit."""
    factory, rec_id, run_id, inside, go_on, finished, proc = await _at_the_end_of(
        "transcribe_segments", authed_app, redis, tmp_path, monkeypatch)
    let_go = asyncio.Event()
    real = proc.process_task

    async def _process(task_id) -> None:
        await real(task_id)
        let_go.set()

    monkeypatch.setattr(proc, "process_task", _process)
    async with _worker(monkeypatch, factory, redis, proc):
        await asyncio.wait_for(inside.wait(), timeout=10)
        held = await _lock(client, run_id)
        if edited:
            resp = await _edit(
                client, rec_id, token=held["token"], options={**BASE_OPTIONS, "language": "de"},
                start_stage="transcription",
            )
            assert resp.status_code == 202, resp.text
        # Between two looks of the pool, which would interrupt the step.
        redis.go_away(silent=silent)
        await _set(factory, run_id, status="paused")
        await _refused(redis)
        go_on.set()
        await asyncio.wait_for(let_go.wait(), timeout=5)
        redis.away = False
        await redis.set(_redis_bus(redis)._pause_key(run_id), "1")

        async def _settled() -> bool:
            return _flags(redis, run_id) == set()

        await _until(_settled)
        run = await _run(factory, run_id)
        assert (run.status, run.paused_for_edit) == (TaskStatus.paused, False)
        assert run.options.get("language") == ("de" if edited else BASE_OPTIONS.get("language"))
        assert finished[-1] == "transcribe_segments"


# --- a Redis that takes the connection and does not answer ---------------------


@pytest.mark.asyncio
async def test_a_silent_redis_does_not_keep_the_runs_row_locked(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The worker asks about a run under its row lock: without a limit the
    API could not pause that run for as long as Redis stays silent."""
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    redis.go_away(silent=True)
    turn = asyncio.create_task(pool.tick())
    try:
        await _refused(redis, times=1)
        resp = await asyncio.wait_for(
            client.post("/api/tasks/pause", json={"task_ids": [str(run_id)]}), timeout=2,
        )
        assert resp.json()["results"] == {str(run_id): "paused"}
        assert await asyncio.wait_for(turn, timeout=2) is False
    finally:
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)


@pytest.mark.asyncio
async def test_only_one_of_many_events_waits_for_a_silent_redis(redis, monkeypatch):
    monkeypatch.setattr(outage_mod, "_QUIET_S", 60.0, raising=False)
    bus = _redis_bus(redis)

    async def _publish() -> None:
        await bus.publish_event(user_id="u", task_id="t", event="phase", data={})

    redis.go_away(silent=True)
    for _ in range(50):
        await asyncio.wait_for(_publish(), timeout=2)
    assert redis.refused == 1

    # Its time over, one asks for all; its answer lets all ask again.
    outage_mod.redis_outage._quiet_until = 0.0
    await asyncio.gather(*[_publish() for _ in range(5)])
    assert redis.refused == 2
    outage_mod.redis_outage._quiet_until = 0.0
    redis.away = False
    for _ in range(3):
        await _publish()
    assert len(redis.published) == 3


@pytest.mark.asyncio
async def test_a_request_repeated_to_a_silent_redis_is_repeated_again(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """It fell silent between its answer and the repeated request, which must
    not pass for made."""
    factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)
    await _set(factory, run_id, status="paused")
    pool._requests_unknown = True
    redis.go_away(silent=True)
    await asyncio.wait_for(pool._repeat_requests(), timeout=2)
    assert pool._requests_unknown
    redis.away = False
    await pool._repeat_requests()
    assert not pool._requests_unknown and _flags(redis, run_id) == {"pause"}
    await pool.cancel_all()


# --- what is no outage --------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    DataError("invalid input of type: 'UUID'"), ResponseError("WRONGTYPE"), NoPermissionError("NOPERM"),
])
async def test_a_refused_command_is_not_taken_for_an_outage(redis, monkeypatch, error, caplog):
    async def _refuse(*args, **kwargs):
        raise error

    with pytest.raises(type(error)):
        await outage_mod.ask(_refuse())
    monkeypatch.setattr(redis, "publish", _refuse)
    with pytest.raises(type(error)):
        await _redis_bus(redis).publish_event(user_id="u", task_id="t", event="phase", data={})
    monkeypatch.setattr(_PubSub, "subscribe", _refuse)
    await asyncio.wait_for(
        outage_mod.wake_on_message(redis, "c", asyncio.Event()), timeout=1,
    )
    assert "the subscription to c ended" in caplog.text
    assert outage_mod.redis_outage._away_since is None


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    RedisConnectionError("refused"), RedisTimeoutError("timeout"), BusyLoadingError("LOADING"),
])
async def test_what_an_outage_looks_like(error):
    async def _fail():
        raise error

    assert await outage_mod.ask(_fail()) is None


def test_each_outage_is_timed_from_its_own_beginning(monkeypatch, caplog):
    """Also one that begins too soon after the last warning for its own."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(outage_mod, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    caplog.set_level(logging.INFO, logger=outage_mod.__name__)
    outage = outage_mod.RedisOutage()
    refused = RedisConnectionError("refused")
    outage.failed(refused)
    clock["now"] += 5
    outage.answered()
    clock["now"] += 5
    outage.failed(refused)
    clock["now"] += 70
    outage.failed(refused)
    outage.answered()
    said = [r.getMessage() for r in caplog.records]
    assert [r.levelname for r in caplog.records] == ["WARNING", "INFO", "WARNING", "INFO"]
    assert said[1].endswith("after 5 s") and said[3].endswith("after 70 s")


# --- what was asked around the outage -----------------------------------------


async def _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch):
    """A pool whose one run is inside a step that ends only when interrupted."""
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    inside = asyncio.Event()
    _steps_that_tell_their_settings(
        monkeypatch, tmp_path / "art",
        {"transcribe_segments": _blocking(inside, asyncio.Event())},
    )
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    assert await pool.tick() is True
    await asyncio.wait_for(inside.wait(), timeout=10)
    return factory, run_id, pool


async def _ticks_until(pool, condition) -> None:
    async def _turn() -> bool:
        await pool.tick()
        return await condition()

    await _until(_turn, tries=500)


@pytest.mark.asyncio
async def test_a_delete_during_the_outage_takes_effect_after_it(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The mark is committed, the cancel request is refused: the step is
    interrupted once Redis is back, not left to run to its end."""
    # Without the pool's own look at the deletes, which needs no Redis.
    monkeypatch.setattr(main_mod.WorkerPool, "interrupt_deleted", _nothing, raising=False)
    factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)
    redis.go_away()
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert (resp.status_code, resp.json()["results"]) == (200, {str(run_id): "deleting"})
    assert (await _run(factory, run_id)).options.get("delete_requested")
    for _ in range(3):
        await pool.tick()
    assert pool.active_count == 1

    redis.away = False
    await _ticks_until(pool, _status_is(factory, run_id, "gone"))
    assert pool.active_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("run_of", ["a rerun", "a first run"])
@pytest.mark.parametrize("redis_is", ["back", "still away"])
async def test_a_delete_whose_cancel_only_the_api_could_not_send(
    authed_app, client, redis, tmp_path, monkeypatch, run_of, redis_is,
):
    """The answer to the API was late, and the worker's own calls were all
    answered: nothing told it of the delete, and it worked the step to its
    end. The pool looks at the rows of its runs."""
    monkeypatch.setattr(main_mod, "_DELETED_LOOK_S", 0.0, raising=False)
    factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)
    if run_of == "a first run":
        run = await _run(factory, run_id)
        await _set(factory, run_id, options={
            k: v for k, v in run.options.items() if k != "base_version"
        })
    redis.go_away(silent=True)
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert (resp.status_code, resp.json()["results"]) == (
        200, {str(run_id): "deleting" if run_of == "a rerun" else "deleted"},
    )
    redis.away = redis_is == "still away"
    assert _flags(redis, run_id) == set()

    async def _let_go() -> bool:
        return pool.active_count == 0

    await _ticks_until(pool, _let_go)
    assert await _run(factory, run_id) is None


@pytest.mark.asyncio
async def test_the_pool_asks_once_for_the_deletes_of_all_its_runs_and_not_on_every_tick(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)
    opened, session_factory = 0, pool._session_factory

    def _counted():
        nonlocal opened
        opened += 1
        return session_factory()

    monkeypatch.setattr(pool, "_session_factory", _counted)
    clock = {"now": 1000.0}
    monkeypatch.setattr(main_mod.time, "monotonic", lambda: clock["now"])
    pool._active.update({uuid.uuid4(): pool._active[run_id] for _ in range(3)})
    pool._cancel_sent.update(set(pool._active) - {run_id})
    pool._next_deleted_look = 0.0
    for _ in range(3):
        await pool.interrupt_deleted()
    assert opened == 1
    clock["now"] += main_mod._DELETED_LOOK_S
    await pool.interrupt_deleted()
    assert opened == 2
    assert not pool._active[run_id].cancelling()
    await pool.cancel_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["late", "refused"])
async def test_a_first_run_is_deleted_though_its_cancel_cannot_be_sent(
    authed_app, client, redis, tmp_path, monkeypatch, answer,
):
    """The cancel was asked for before the commit: a late answer refused the
    delete and left the flag, and the worker canceled the queued run for good."""
    _app, factory = authed_app
    run_id, _rec = await _queued_first_run(factory, tmp_path / "art")

    async def _late(self, key, value, ex=None):
        redis.store[key] = value
        if answer == "late":
            await asyncio.Event().wait()
        raise RedisConnectionError("connection lost")

    monkeypatch.setattr(_Redis, "set", _late)
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert (resp.status_code, resp.json()["results"]) == (200, {str(run_id): "deleted"})
    assert await _run(factory, run_id) is None


@pytest.mark.asyncio
async def test_a_delete_that_is_not_committed_asks_for_no_cancel(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    run_id, _rec = await _queued_first_run(factory, tmp_path / "art")

    async def _no_connection(*args, **kwargs):
        raise OSError("the database is gone")

    with monkeypatch.context() as broken:
        broken.setattr("vts.api.routers.tasks.cancel_and_delete_run", _no_connection)
        with pytest.raises(OSError):
            await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert _flags(redis, run_id) == set()
    assert (await _run(factory, run_id)).status == TaskStatus.queued


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [True, False])
async def test_deleting_a_recording_asks_for_the_cancel_once_it_is_committed(
    authed_app, client, redis, tmp_path, monkeypatch, committed,
):
    """Asked for before, a delete that failed interrupted the run all the same."""
    from vts.api._helpers import recordings as helpers

    _app, factory = authed_app
    run_id, rec_id = await _queued_first_run(factory, tmp_path / "art")
    if committed:
        resp = await client.delete(f"/api/recordings/{rec_id}")
        assert resp.status_code == 200
        assert await _run(factory, run_id) is None
        assert _flags(redis, run_id) == {"cancel"}
        return

    async def _no_connection(*args, **kwargs):
        raise OSError("the database is gone")

    monkeypatch.setattr(helpers, "delete_recording", _no_connection)
    with pytest.raises(OSError):
        await client.delete(f"/api/recordings/{rec_id}")
    assert _flags(redis, run_id) == set()
    assert (await _run(factory, run_id)).status == TaskStatus.queued


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [True, False])
async def test_the_mcp_delete_of_a_run_without_a_recording_does_so_too(
    authed_app, redis, tmp_path, monkeypatch, committed,
):
    from fastmcp import Client

    import vts.mcp.server as server_mod
    import vts.mcp.tools_registry.tasks as tools_mod

    _app, factory = authed_app
    run_id, rec_id = await _queued_first_run(factory, tmp_path / "art")
    user_id = (await _run(factory, run_id)).user_id
    await _set(factory, run_id, recording_id=None)
    async with factory() as session:
        await session.delete(await session.get(Recording, rec_id))
        await session.commit()

    async def _user(_session):
        user = SimpleNamespace(id=str(user_id), requested_by="u", acting_as="u")
        return user, main_mod.get_settings()

    async def _no_connection(*args, **kwargs):
        raise OSError("the database is gone")

    monkeypatch.setattr(tools_mod, "mcp_authenticate", _user)
    monkeypatch.setattr(tools_mod, "get_db_session_factory", lambda: factory)
    monkeypatch.setattr(tools_mod, "make_redis", lambda url: redis)
    if not committed:
        monkeypatch.setattr(tools_mod, "cancel_and_delete_run", _no_connection)
    async with Client(server_mod.build_mcp_server()) as mcp:
        answer = await mcp.call_tool(
            "delete_task", {"task_id": str(run_id)}, raise_on_error=False,
        )
    assert answer.is_error is not committed
    assert _flags(redis, run_id) == ({"cancel"} if committed else set())
    left = await _run(factory, run_id)
    assert left is None if committed else left.status == TaskStatus.queued


@pytest.mark.asyncio
@pytest.mark.parametrize("flags_lost", [False, True])
async def test_a_pause_before_the_outage_takes_effect_after_it(
    authed_app, client, redis, tmp_path, monkeypatch, flags_lost,
):
    """Also when Redis comes back empty."""
    monkeypatch.setattr(main_mod, "_PAUSE_GRACE_S", 0.05)
    factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)
    resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "paused"}
    redis.go_away()
    await pool.tick()
    if flags_lost:
        redis.store.clear()
    redis.away = False

    async def _let_go() -> bool:
        return pool.active_count == 0

    await _ticks_until(pool, _let_go)
    assert (await _run(factory, run_id)).status == TaskStatus.paused
    assert _flags(redis, run_id) == set()


async def _named_during_the_outage(
    authed_app, client, redis, tmp_path, monkeypatch, *, silent: bool = False,
):
    """A run paused in the very moment its label wait began, whose voices were
    then named, both while Redis was away: queued, its pause flag still up.
    Redis is still away. `second` is set when the run is on its step again,
    which `go_on` ends."""
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    _write(tmp_path / "art", "outputs/speaker_matches.json", json.dumps({"speakers": {}}))
    second, go_on = asyncio.Event(), asyncio.Event()
    during: dict = {}

    async def _pause_then_wait() -> None:
        resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run_id)]})
        assert resp.json()["results"] == {str(run_id): "paused"}
        redis.go_away(silent=silent)
        during["transcribe_segments"] = _blocking(second, go_on)
        raise TaskAwaitingInput("match_speakers")

    during["transcribe_segments"] = _pause_then_wait
    finished = _steps_that_tell_their_settings(monkeypatch, tmp_path / "art", during)
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)

    async def _waiting() -> bool:
        return pool.active_count == 0

    await pool.tick()
    await _ticks_until(pool, _waiting)
    assert (await _run(factory, run_id)).status == TaskStatus.awaiting_input
    assert _flags(redis, run_id) == {"pause"}

    resp = await client.post(
        f"/api/tasks/{run_id}/speakers", json={"resolutions": [], "continue_task": True},
    )
    assert resp.status_code == 200, resp.text
    assert (await _run(factory, run_id)).status == TaskStatus.queued
    assert _flags(redis, run_id) == {"pause"}
    return factory, run_id, pool, finished, second, go_on


def _is_set(event: asyncio.Event):
    async def _check() -> bool:
        return event.is_set()
    return _check


async def _pause(client, run_id) -> None:
    resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "paused"}


@pytest.mark.asyncio
@pytest.mark.parametrize("silent", [False, True])
async def test_a_pause_from_before_the_label_wait_does_not_stop_the_named_run(
    authed_app, client, redis, tmp_path, monkeypatch, silent,
):
    """The label wait made the pause moot, but neither the worker nor the
    dialog could withdraw it (vts-3we4)."""
    factory, run_id, pool, finished, second, go_on = await _named_during_the_outage(
        authed_app, client, redis, tmp_path, monkeypatch, silent=silent)
    go_on.set()
    redis.away = False
    await _ticks_until(pool, _status_is(factory, run_id, "completed", "paused"))
    run = await _run(factory, run_id)
    assert (run.status, _flags(redis, run_id)) == (TaskStatus.completed, set())
    assert PAUSE_WITHDRAWN_KEY not in run.options
    assert finished == STEPS


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["up", "expired"])
async def test_a_pause_after_the_named_run_was_taken_up_holds(
    authed_app, client, redis, tmp_path, monkeypatch, flag,
):
    """What withdrew the old pause ends as the run is taken up, also when the
    old flag was gone by then."""
    monkeypatch.setattr(main_mod, "_PAUSE_GRACE_S", 0.05)
    factory, run_id, pool, finished, second, _go_on = await _named_during_the_outage(
        authed_app, client, redis, tmp_path, monkeypatch)
    if flag == "expired":
        redis.store.clear()
    redis.away = False
    await _ticks_until(pool, _is_set(second))
    assert PAUSE_WITHDRAWN_KEY not in (await _run(factory, run_id)).options
    await _pause(client, run_id)

    async def _let_go() -> bool:
        return pool.active_count == 0

    await _ticks_until(pool, _let_go)
    for _ in range(3):
        await pool.tick()
    assert (await _run(factory, run_id)).status == TaskStatus.paused
    assert (_flags(redis, run_id), finished) == (set(), STEPS[:1])


@pytest.mark.asyncio
async def test_a_pause_of_the_named_run_in_the_queue_holds(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """And a Resume of it runs, whatever is left of the old one."""
    factory, run_id, pool, finished, _second, go_on = await _named_during_the_outage(
        authed_app, client, redis, tmp_path, monkeypatch)
    await _pause(client, run_id)
    redis.away = False
    for _ in range(3):
        await pool.tick()
    assert (await _run(factory, run_id)).status == TaskStatus.paused
    assert (_flags(redis, run_id), finished) == (set(), STEPS[:1])

    go_on.set()
    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "queued"}
    await _ticks_until(pool, _status_is(factory, run_id, "completed", "paused"))
    assert (await _run(factory, run_id)).status == TaskStatus.completed


@pytest.mark.asyncio
async def test_a_pause_while_the_old_one_is_withdrawn_holds(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Between the worker taking the run and its dropping the old flag the run
    reads `running`, and the user may pause it."""
    factory, run_id, pool, finished, _second, _go_on = await _named_during_the_outage(
        authed_app, client, redis, tmp_path, monkeypatch)
    redis.away = False
    settle = pool._settle_let_go

    async def _paused_first(task_id, **kw) -> bool:
        await _pause(client, run_id)
        return await settle(task_id, **kw)

    monkeypatch.setattr(pool, "_settle_let_go", _paused_first)
    await pool.admit()
    assert (await _run(factory, run_id)).status == TaskStatus.paused
    assert (_flags(redis, run_id), finished) == (set(), STEPS[:1])


@pytest.mark.asyncio
async def test_an_old_pause_that_cannot_be_dropped_does_not_hold_the_worker(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Redis answers everything but loses the connection on each delete: the
    run is left for the next turn, not taken again and again in this one."""
    factory, run_id, pool, finished, _second, go_on = await _named_during_the_outage(
        authed_app, client, redis, tmp_path, monkeypatch)
    redis.away = False
    delete = redis.delete

    async def _lost(*_keys):
        raise RedisConnectionError("lost")

    monkeypatch.setattr(redis, "delete", _lost)
    await asyncio.wait_for(pool.admit(), 5)
    assert (await _run(factory, run_id)).status == TaskStatus.queued
    assert finished == STEPS[:1]

    monkeypatch.setattr(redis, "delete", delete)
    go_on.set()
    await _ticks_until(pool, _status_is(factory, run_id, "completed", "paused"))
    assert (await _run(factory, run_id)).status == TaskStatus.completed


@pytest.mark.asyncio
async def test_an_old_pause_redis_refuses_to_drop_does_not_pause_the_named_run(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Redis is back, but takes no writes at first: the run waits, and goes on
    once the flag is gone."""
    factory, run_id, pool, finished, _second, go_on = await _named_during_the_outage(
        authed_app, client, redis, tmp_path, monkeypatch)
    go_on.set()

    async def _refuse(*keys):
        raise ResponseError("MISCONF")

    with monkeypatch.context() as refusing:
        refusing.setattr(redis, "delete", _refuse)
        redis.away = False
        for _ in range(3):
            await pool.tick()
        assert pool.active_count == 0
        assert (await _run(factory, run_id)).status == TaskStatus.running
        assert finished == STEPS[:1]
    await _ticks_until(pool, _status_is(factory, run_id, "completed", "paused"))
    assert (await _run(factory, run_id)).status == TaskStatus.completed


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["up", "expired"])
async def test_an_old_pause_beside_a_leftover_cancel_does_not_stop_the_named_run(
    authed_app, client, redis, tmp_path, monkeypatch, flag,
):
    """The mark goes too, though the pause is not looked for beside a cancel."""
    factory, run_id, pool, _finished, _second, go_on = await _named_during_the_outage(
        authed_app, client, redis, tmp_path, monkeypatch)
    go_on.set()
    if flag == "expired":
        redis.store.clear()
    redis.away = False
    await _redis_bus(redis).request_cancel(run_id)
    await _ticks_until(pool, _status_is(factory, run_id, "completed", "paused"))
    run = await _run(factory, run_id)
    assert (run.status, _flags(redis, run_id)) == (TaskStatus.completed, set())
    assert PAUSE_WITHDRAWN_KEY not in run.options


@pytest.mark.asyncio
async def test_a_delete_of_the_named_run_is_not_lost(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    factory, run_id, pool, finished, _second, _go_on = await _named_during_the_outage(
        authed_app, client, redis, tmp_path, monkeypatch)
    await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    redis.away = False
    await _ticks_until(pool, _status_is(factory, run_id, "gone"))
    assert (pool.active_count, finished) == (0, STEPS[:1])


@pytest.mark.asyncio
async def test_a_pause_stands_when_an_edit_replaces_the_label_wait(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """No wait begins, so nothing made this pause moot. It holds while Redis is
    away and after, and a Resume goes on with the edit (vts-vvjo)."""
    _app, factory = authed_app
    rec_id, run_id = await _rerun(factory, tmp_path / "art")

    async def _edit_pause_then_wait() -> None:
        await _store_edit(
            client, factory, rec_id, run_id, options={**BASE_OPTIONS, "language": "de"},
            start_stage="transcription",
        )
        await _pause(client, run_id)
        redis.go_away()
        raise TaskAwaitingInput("match_speakers")

    async def _nothing() -> None:
        return None

    during = {"transcribe_segments": _edit_pause_then_wait}
    finished = _steps_that_tell_their_settings(monkeypatch, tmp_path / "art", during)
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    await pool.tick()

    async def _let_go() -> bool:
        return pool.active_count == 0

    await _ticks_until(pool, _let_go)
    assert (await _run(factory, run_id)).status == TaskStatus.paused
    redis.away = False

    async def _flag_gone() -> bool:
        return _flags(redis, run_id) == set()

    await _ticks_until(pool, _flag_gone)
    run = await _run(factory, run_id)
    assert (run.status, run.options["language"]) == (TaskStatus.paused, "de")
    assert finished == STEPS[:1]

    during["transcribe_segments"] = _nothing
    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "queued"}
    await _ticks_until(pool, _status_is(factory, run_id, "completed", "paused"))
    assert (await _run(factory, run_id)).status == TaskStatus.completed


@pytest.mark.asyncio
async def test_naming_with_redis_there_leaves_no_mark(
    authed_app, client, redis, tmp_path,
):
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    _write(tmp_path / "art", "outputs/speaker_matches.json", json.dumps({"speakers": {}}))
    await _set(factory, run_id, status="awaiting_input")
    await _redis_bus(redis).request_pause(run_id)
    resp = await client.post(
        f"/api/tasks/{run_id}/speakers", json={"resolutions": [], "continue_task": True},
    )
    assert resp.status_code == 200, resp.text
    run = await _run(factory, run_id)
    assert (run.status, _flags(redis, run_id)) == (TaskStatus.queued, set())
    assert PAUSE_WITHDRAWN_KEY not in run.options


@pytest.mark.asyncio
async def test_a_pause_withdrawn_as_redis_is_back_is_not_enforced(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """And the grace of one that stands starts anew: the step could not see
    the flag either while Redis was away."""
    factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)
    clock = {"now": 1000.0}
    monkeypatch.setattr(main_mod.time, "monotonic", lambda: clock["now"])
    await client.post("/api/tasks/pause", json={"task_ids": [str(run_id)]})
    await pool.watch_cancels()
    redis.go_away()
    clock["now"] += 100
    await pool.watch_cancels()
    assert pool._pause_deadline == {run_id: clock["now"] + main_mod._PAUSE_GRACE_S}

    redis.away = False
    clock["now"] += main_mod._PAUSE_GRACE_S - 1
    await pool.watch_cancels()
    assert not pool._cancel_sent
    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "queued"}
    clock["now"] += 100
    await pool.watch_cancels()
    assert not pool._cancel_sent and not pool._pause_deadline
    await pool.cancel_all()


@pytest.mark.asyncio
async def test_no_run_is_taken_while_redis_is_away(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    finished = _steps_that_tell_their_settings(monkeypatch, tmp_path / "art", {})
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    redis.go_away()
    for _ in range(3):
        assert await pool.tick() is False
        assert (await _run(factory, run_id)).status == TaskStatus.queued
    redis.away = False
    await _ticks_until(pool, _status_is(factory, run_id, "completed"))
    assert finished == STEPS


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "status"), [
    # Its own crash: written at once, with what follows from it.
    (OSError("no space left on device"), "failed"),
    (DataError("invalid input of type: 'UUID'"), "failed"),
    # Not the run's fault: it goes on when Redis is back.
    (RedisConnectionError("connection refused"), "running"),
])
async def test_a_run_that_crashed_during_the_outage(
    authed_app, client, redis, tmp_path, monkeypatch, error, status,
):
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    go_on = asyncio.Event()

    async def _crash(_task_id) -> None:
        await go_on.wait()
        raise error

    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    monkeypatch.setattr(proc, "process_task", _crash)
    pool = _pool(factory, proc, redis)
    await pool.tick()
    redis.go_away()
    go_on.set()

    async def _reaped() -> bool:
        return pool.active_count == 0

    await _ticks_until(pool, _reaped)
    run = await _run(factory, run_id)
    assert run.status.value == status
    assert (run.options.get("base_restored") is True) == (status == "failed")
    redis.away = False
    monkeypatch.setattr(pool, "admit", _nobody_admitted)
    await pool.settle_unheld()
    after = {"failed": "failed", "running": "queued"}[status]
    assert (await _run(factory, run_id)).status.value == after


async def _nobody_admitted() -> bool:
    return False


@pytest.mark.asyncio
async def test_an_error_that_is_not_redis_is_not_taken_for_an_outage(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _factory, _run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)

    async def _broken(_task_id):
        raise AttributeError("a bug")

    monkeypatch.setattr(pool._bus, "is_cancel_requested", _broken)
    with pytest.raises(AttributeError):
        await pool.tick()
    await pool.cancel_all()


@pytest.mark.asyncio
async def test_a_cancel_right_after_the_look_is_honoured(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Admission used to withdraw it unseen as it started the run."""
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    _steps_that_tell_their_settings(
        monkeypatch, tmp_path / "art",
        {"transcribe_segments": _blocking(asyncio.Event(), asyncio.Event())},
    )
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    look = pool._bus.is_cancel_requested

    async def _look_then_cancel(task_id) -> bool:
        seen = await look(task_id)
        await pool._bus.request_cancel(task_id)
        return seen

    monkeypatch.setattr(pool._bus, "is_cancel_requested", _look_then_cancel)
    assert await pool.admit() is True
    monkeypatch.setattr(pool._bus, "is_cancel_requested", look)
    await pool.watch_cancels()
    assert pool._cancel_sent == {run_id}
    await pool.cancel_all()


# --- beside the pool ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_lane_slot_is_not_lost_to_an_outage(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The status events of a wait raised inside the lane's `__aenter__`: the
    slot granted to that run was never given back, and only a restart of the
    worker freed the lane."""
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    await _set(factory, run_id, status="running")
    ctx = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))._ctx
    ctx.lanes = LaneManager(main_mod.get_settings().model_copy(update={"lane_gpu_slots": 1}),
                            night_allowed=lambda: True)
    redis.go_away()

    async def _use() -> None:
        async with ctx.gpu_slot(run_id, "u", "asr"):
            await asyncio.sleep(0.01)

    first = ctx.lanes.slot("gpu", run_id, "asr")
    await first.__aenter__()
    waiting = asyncio.create_task(_use())

    async def _in_line() -> bool:
        return (await _run(factory, run_id)).status == TaskStatus.waiting

    await _until(_in_line)
    await first.__aexit__(None, None, None)
    await asyncio.gather(waiting, return_exceptions=True)
    await asyncio.wait_for(_use(), timeout=2)


@pytest.mark.asyncio
async def test_deliveries_go_on_when_redis_is_away_from_the_start(monkeypatch):
    """The loop ended for good, unseen, when it could not subscribe."""
    redis, ticks = _Redis(), 0
    redis.away = True

    async def _tick(*args) -> int:
        nonlocal ticks
        ticks += 1
        return 0

    monkeypatch.setattr("vts.delivery.consumer.delivery_tick", _tick)
    settings = main_mod.get_settings()
    loop = asyncio.create_task(delivery_loop(None, settings, redis))
    try:
        await _refused(redis)
        assert ticks == 1 and not loop.done()
        redis.away = False

        async def _woken() -> bool:
            return ticks == 2

        await _until(_woken)
        await redis.publish(f"{settings.redis_prefix}delivery:notify", "1")

        async def _woken_again() -> bool:
            return ticks == 3

        await _until(_woken_again)
    finally:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError, RedisConnectionError):
            await loop


@pytest.mark.asyncio
@pytest.mark.parametrize("loop", ["worker", "delivery"])
async def test_a_message_during_a_turn_is_not_lost(redis, monkeypatch, loop):
    """The loop looks again at once: what the message announced may have come
    too late for the turn it arrived in. The idle wait is endless here."""
    turns = 0
    twice = asyncio.Event()
    module = {"worker": main_mod, "delivery": consumer_mod}[loop]
    monkeypatch.setattr(module, "_IDLE_WAIT_S", None, raising=False)
    wakeups: list[asyncio.Event] = []

    async def _no_pump(_redis, _channel, wakeup, **kwargs) -> None:
        wakeups.append(wakeup)

    monkeypatch.setattr(module, "wake_on_message", _no_pump)

    async def _turn(*args):
        nonlocal turns
        turns += 1
        if turns == 1:
            while not wakeups:
                await asyncio.sleep(0)
            wakeups[0].set()
        else:
            twice.set()
        return 0

    if loop == "worker":
        monkeypatch.setattr(main_mod.WorkerPool, "tick", _turn)
        async with _worker(monkeypatch, None, redis, None):
            await asyncio.wait_for(twice.wait(), timeout=1)
        return
    monkeypatch.setattr(consumer_mod, "delivery_tick", _turn)
    running = asyncio.create_task(delivery_loop(None, main_mod.get_settings(), redis))
    try:
        await asyncio.wait_for(twice.wait(), timeout=1)
    finally:
        running.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await running


@pytest.mark.asyncio
async def test_what_a_page_shows_for_good_is_sent_after_one_slow_answer(redis, monkeypatch):
    """One slow answer of a healthy Redis silences the progress for a while,
    not the end of a run, which nobody tells again."""
    monkeypatch.setattr(outage_mod, "_QUIET_S", 60.0)
    bus = _redis_bus(redis)
    redis.go_away(silent=True)
    await bus.publish_event(user_id="u", task_id="t", event="phase", data={})
    redis.away = False
    await bus.publish_event(user_id="u", task_id="t", event="phase", data={})
    assert redis.published == []
    await bus.publish_event(
        user_id="u", task_id="t", event="task_status",
        data={"status": "completed", "recording_id": None},
    )
    assert len(redis.published) == 1
    # It was answered: the progress is told again too.
    await bus.publish_event(user_id="u", task_id="t", event="phase", data={})
    assert len(redis.published) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("silent", [False, True])
async def test_a_stored_task_is_not_reported_as_refused(redis, silent):
    redis.go_away(silent=silent)
    await asyncio.wait_for(_redis_bus(redis).notify_queued(), timeout=2)


@pytest.mark.asyncio
async def test_a_redis_that_refuses_to_write_does_not_end_the_loop(
    authed_app, redis, tmp_path, monkeypatch, caplog,
):
    _factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)

    async def _misconf(*keys):
        raise ResponseError("MISCONF")

    monkeypatch.setattr(redis, "delete", _misconf)
    pool._active[run_id].cancel()
    await asyncio.wait([pool._active[run_id]], timeout=2)
    await pool.reap()
    assert pool.active_count == 0
    assert "could not withdraw the cancel" in caplog.text


def _refusing_to_write(redis, monkeypatch, *, only: str = "") -> list[str]:
    """Redis answers, but refuses to set the keys that contain `only`. Returns
    the keys it refused."""
    asked: list[str] = []
    accept = redis.set

    async def _set_refused(key, value, ex=None) -> None:
        if only in key:
            asked.append(key)
            raise ResponseError("MISCONF Redis is configured to save RDB snapshots")
        await accept(key, value, ex=ex)

    monkeypatch.setattr(redis, "set", _set_refused)
    return asked


@pytest.mark.asyncio
async def test_a_pause_refused_after_the_outage_is_honoured_once_redis_writes(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Redis came back without its data and refuses to write: the error ended
    the loop, whose teardown interrupts every run."""
    monkeypatch.setattr(main_mod, "_PAUSE_GRACE_S", 0.05)
    monkeypatch.setattr(main_mod, "_REFUSED_PAUSE_S", 0.05, raising=False)
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    inside, stopped = asyncio.Event(), asyncio.Event()

    async def _step() -> None:
        inside.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    _steps_that_tell_their_settings(
        monkeypatch, tmp_path / "art", {"transcribe_segments": _step},
    )
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    async with _worker(monkeypatch, factory, redis, proc) as worker:
        await asyncio.wait_for(inside.wait(), timeout=10)
        resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run_id)]})
        assert resp.json()["results"] == {str(run_id): "paused"}
        met, look = asyncio.Event(), redis.exists

        async def _look(*keys) -> int:
            if redis.away:
                met.set()
            return await look(*keys)

        monkeypatch.setattr(redis, "exists", _look)
        redis.go_away()
        # The pool itself, not only the subscription, which asks more often.
        await asyncio.wait_for(met.wait(), timeout=10)
        redis.store.clear()
        with monkeypatch.context() as refusing:
            asked = _refusing_to_write(redis, refusing, only=":pause")
            redis.away = False

            async def _tried_again() -> bool:
                return len(asked) >= 2 or worker.done()

            await _until(_tried_again, tries=500)
            assert not worker.done() and not stopped.is_set()
        await asyncio.wait_for(stopped.wait(), timeout=10)

        async def _let_go() -> bool:
            return _flags(redis, run_id) == set()

        await _until(_let_go)
        assert not worker.done()
        assert (await _run(factory, run_id)).status == TaskStatus.paused


@pytest.mark.asyncio
async def test_a_refused_pause_does_not_keep_the_other_runs_from_theirs(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    monkeypatch.setattr(main_mod, "_PAUSE_GRACE_S", 0.0)
    _app, factory = authed_app
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))

    async def _endless(_task_id) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(proc, "process_task", _endless)
    pool = _pool(factory, proc, redis)
    pool._max_active = 2
    for name in ("a", "b"):
        await _queued_first_run(factory, tmp_path / name)
    await pool.tick()
    refused, other = pool._active
    for run_id in (refused, other):
        await _set(factory, run_id, status="paused")
    pool._requests_unknown = True
    _refusing_to_write(redis, monkeypatch, only=str(refused))

    async def _let_go() -> bool:
        return other not in pool._active

    await _ticks_until(pool, _let_go)
    assert list(pool._active) == [refused] and not pool._active[refused].done()
    assert (await _run(factory, other)).status == TaskStatus.paused
    # The refused run's row is not left locked: a resume does not wait for it.
    resp = await asyncio.wait_for(
        client.post("/api/tasks/resume", json={"task_ids": [str(refused)]}), timeout=5,
    )
    assert resp.json()["results"] == {str(refused): "queued"}
    await pool.cancel_all()


@pytest.mark.asyncio
async def test_a_deleted_run_is_interrupted_though_redis_refuses_its_cancel(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    monkeypatch.setattr(main_mod, "_DELETED_LOOK_S", 0.0)
    factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)
    redis.go_away()
    with contextlib.suppress(RedisConnectionError):
        await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    pool._requests_unknown = True
    asked = _refusing_to_write(redis, monkeypatch)
    redis.away = False
    await _ticks_until(pool, _status_is(factory, run_id, "gone"))
    assert asked and pool.active_count == 0


@pytest.mark.asyncio
async def test_a_refused_request_is_not_repeated_on_every_tick_and_logged_once(
    authed_app, client, redis, tmp_path, monkeypatch, caplog,
):
    factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)
    await _set(factory, run_id, status="paused")
    clock = {"now": 1000.0}
    monkeypatch.setattr(main_mod.time, "monotonic", lambda: clock["now"])
    pool._requests_unknown = True
    with monkeypatch.context() as refusing:
        asked = _refusing_to_write(redis, refusing)
        for _ in range(3):
            await pool.watch_cancels()
        assert len(asked) == 1
        clock["now"] += main_mod._REFUSED_PAUSE_S
        await pool.watch_cancels()
        assert len(asked) == 2
    assert caplog.text.count("Redis refuses the pause or cancel") == 1
    clock["now"] += main_mod._REFUSED_PAUSE_S
    await pool.watch_cancels()
    assert _flags(redis, run_id) == {"pause"} and not pool._requests_unknown
    await pool.cancel_all()


@pytest.mark.asyncio
async def test_an_edit_does_not_undo_a_pause_whose_flag_redis_lost(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Redis came back without its data: the row still says paused."""
    factory, rec_id, run_id, inside, go_on, _finished, proc = await _at_the_end_of(
        "transcribe_segments", authed_app, redis, tmp_path, monkeypatch)
    turn = asyncio.create_task(proc.process_task(run_id))
    await asyncio.wait_for(inside.wait(), timeout=10)
    held = await _lock(client, run_id)
    resp = await _edit(
        client, rec_id, token=held["token"], options={**BASE_OPTIONS, "language": "de"},
        start_stage="transcription",
    )
    assert resp.status_code == 202, resp.text
    await _set(factory, run_id, status="paused")
    go_on.set()
    await asyncio.wait_for(turn, timeout=10)
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.paused
    assert run.pending_edit is None and run.options["language"] == "de"


@pytest.mark.asyncio
async def test_a_deleted_run_is_interrupted_though_redis_lost_its_pause(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Nothing says that a worker still holds the paused run, so it is deleted
    at once. Its step must not go on and write over the restored version."""
    factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)
    resp = await client.post("/api/tasks/pause", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "paused"}
    await redis.delete(_redis_bus(redis)._pause_key(run_id))
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "deleted"}
    assert pool.active_count == 1

    async def _let_go() -> bool:
        return pool.active_count == 0

    await _ticks_until(pool, _let_go)
