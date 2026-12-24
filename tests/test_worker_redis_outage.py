"""The worker outlives a Redis outage of any length (vts-8p5y).

An error of the pool's flag lookups used to end `worker_loop`, whose teardown
cancels every run in hand. The cases here run the real loop, pool, bus and
(mostly) processor over a Redis that goes away and comes back.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

import vts.pipeline.processor as processor_mod
import vts.services.redis_outage as outage_mod
import vts.worker.main as main_mod
from tests.test_edit_apply import (  # noqa: F401 - fixtures
    _flags,
    _no_embeddings,
    _pool,
    _processor,
    _redis_bus,
    _run,
    _set,
    _until,
    _wire_redis,
)
from tests.test_edit_lock import _CapturingRedis
from tests.test_worker_holds_run import STEPS, _rerun, _status_is, _steps_that_tell_their_settings
from vts.db.models import TaskStatus
from vts.delivery.consumer import delivery_loop
from vts.worker.lanes import LaneManager


class _PubSub:
    def __init__(self, redis: _Redis) -> None:
        self._redis = redis
        self._messages: asyncio.Queue = asyncio.Queue()
        self.channels: set[str] = set()

    async def subscribe(self, channel: str) -> None:
        if self._redis.subscribe_hangs:
            self._redis.hanging += 1
            await asyncio.Event().wait()
        self._redis.check()
        self.channels.add(channel)
        self._redis.subscriptions.append(self)

    async def unsubscribe(self, *_channels) -> None:
        self._redis.check()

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
    subscriptions break."""

    def __init__(self) -> None:
        super().__init__()
        self.away = False
        self.refused = 0
        self.subscribe_hangs = False
        self.hanging = 0
        self.subscriptions: list[_PubSub] = []

    def check(self) -> None:
        if self.away:
            self.refused += 1
            raise RedisConnectionError("connection refused")

    def go_away(self) -> None:
        self.away = True
        for sub in self.subscriptions:
            sub._messages.put_nowait(None)

    def pubsub(self) -> _PubSub:
        return _PubSub(self)

    async def aclose(self) -> None:
        return None

    async def publish(self, channel, message) -> int:
        self.check()
        for sub in self.subscriptions:
            if channel in sub.channels:
                sub._messages.put_nowait({"type": "message"})
        return await super().publish(channel, message)

    async def set(self, key, value, ex=None) -> None:
        self.check()
        await super().set(key, value, ex=ex)

    async def setex(self, key, ttl, value) -> None:
        self.check()
        await super().setex(key, ttl, value)

    async def delete(self, *keys) -> None:
        self.check()
        await super().delete(*keys)

    async def exists(self, *keys) -> int:
        self.check()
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
async def test_a_running_run_outlives_the_outage_and_completes(
    authed_app, client, redis, tmp_path, monkeypatch,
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
        redis.go_away()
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
@pytest.mark.parametrize("hangs", [False, True])
async def test_a_shutdown_during_the_outage_is_prompt(
    authed_app, client, redis, tmp_path, monkeypatch, hangs,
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
        redis.subscribe_hangs = hangs
        redis.go_away()
        await _refused(redis)
        if hangs:
            async def _hanging() -> bool:
                return redis.hanging > 0

            await _until(_hanging)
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
    factory, run_id, pool = await _pool_on_a_step(authed_app, redis, tmp_path, monkeypatch)
    redis.go_away()
    with contextlib.suppress(RedisConnectionError):
        await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert (await _run(factory, run_id)).options.get("delete_requested")
    for _ in range(3):
        await pool.tick()
    assert pool.active_count == 1

    redis.away = False
    await _ticks_until(pool, _status_is(factory, run_id, "gone"))
    assert pool.active_count == 0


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
    await asyncio.sleep(0.05)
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
