"""The worker leaves a heartbeat in Redis (vts-sf93.11): the class alone, then
the real `worker_loop` over an in-memory Redis."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError

import vts.services.worker_heartbeat as heartbeat_mod
import vts.worker.main as main_mod
from tests.test_edit_apply import _until
from tests.test_worker_redis_outage import (  # noqa: F401 - fixtures
    _quick,
    _Redis,
    _refused,
    _worker,
)
from vts import __version__
from vts.services.worker_heartbeat import WorkerHeartbeat, heartbeat_key


class _Recorder:
    def __init__(self) -> None:
        self.sets: list[tuple[str, str]] = []
        self.options: list[dict] = []
        self.error: Exception | None = None
        self.old: str | bytes | None = None

    async def get(self, key):
        assert key == heartbeat_key("vts:")
        if self.error is not None:
            raise self.error
        return self.old

    async def set(self, key, value, **options) -> None:
        self.sets.append((key, value))
        self.options.append(options)
        if self.error is not None:
            raise self.error


def _heartbeat() -> tuple[WorkerHeartbeat, _Recorder, SimpleNamespace]:
    recorder, clock = _Recorder(), SimpleNamespace(now=0.0)
    return WorkerHeartbeat(recorder, "vts:", clock=lambda: clock.now), recorder, clock


@pytest.mark.asyncio
async def test_what_a_beat_says():
    heartbeat, recorder, _clock = _heartbeat()
    await heartbeat.beat("running", 2)
    [(key, raw)] = recorder.sets
    value = json.loads(raw)
    assert key == heartbeat_key("vts:") == "vts:worker:heartbeat"
    assert set(value) == {"at", "started_at", "phase", "version", "active"}
    assert (value["phase"], value["active"], value["version"]) == ("running", 2, __version__)
    for name in ("at", "started_at"):
        assert datetime.fromisoformat(value[name]).utcoffset() == timedelta(0)
    assert recorder.options == [{}], "the key does not expire"


@pytest.mark.asyncio
async def test_beats_at_most_every_ten_seconds():
    heartbeat, recorder, clock = _heartbeat()
    for clock.now in (0.0, 9.9, 10.0):
        await heartbeat.beat("running", 0)
    assert len(recorder.sets) == 2


@pytest.mark.asyncio
async def test_a_new_phase_is_written_at_once():
    heartbeat, recorder, clock = _heartbeat()
    await heartbeat.beat("starting", 0)
    clock.now = 1.0
    await heartbeat.beat("running", 0)
    assert [json.loads(raw)["phase"] for _key, raw in recorder.sets] == ["starting", "running"]


@pytest.mark.asyncio
async def test_started_at_stays_the_same():
    heartbeat, recorder, clock = _heartbeat()
    await heartbeat.beat("running", 0)
    await asyncio.sleep(0.002)
    clock.now = 10.0
    await heartbeat.beat("running", 0)
    first, second = (json.loads(raw) for _key, raw in recorder.sets)
    assert first["started_at"] == second["started_at"]
    assert first["at"] < second["at"]


@pytest.mark.asyncio
async def test_an_error_of_redis_is_not_raised(caplog):
    heartbeat, recorder, clock = _heartbeat()
    errors = [RedisConnectionError("refused"), ResponseError("OOM"), ResponseError("OOM"), None]
    for turn, recorder.error in enumerate(errors):
        clock.now = 10.0 * turn
        await heartbeat.beat("running", 0)
    assert len(recorder.sets) == len(errors)
    said = [r for r in caplog.records if r.name == heartbeat_mod.__name__]
    assert [r.levelno for r in said] == [logging.WARNING], "once, and not for the outage"
    assert said[0].getMessage().endswith("ResponseError")
    assert "OOM" not in said[0].getMessage()


def _old(*, at_s=5.0, started_s=600.0, **changes) -> str:
    """What the worker before this one left behind, so many seconds ago."""
    now = datetime.now(timezone.utc)
    return json.dumps({
        "at": (now - timedelta(seconds=at_s)).isoformat(),
        "started_at": (now - timedelta(seconds=started_s)).isoformat(),
        "phase": "starting", "version": "1.2.3", "active": 0, **changes,
    })


async def _started_at_after(old, *, error=None) -> str:
    heartbeat, recorder, _clock = _heartbeat()
    recorder.old, recorder.error = old, error
    await heartbeat.take_over()
    recorder.error = None
    await heartbeat.beat("starting", 0)
    return json.loads(recorder.sets[-1][1])["started_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("at_s", [0.0, 55.0])
async def test_a_start_after_one_that_died_goes_on_with_its_time(at_s):
    old = _old(at_s=at_s)
    for raw in (old, old.encode()):
        assert await _started_at_after(raw) == json.loads(old)["started_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("old", [
    None, "x", b"\xff", "[]", "{}", "[" * 100_000,
    {"phase": "running"},
    {"started_at": None},
    {"started_at": 5},
    {"at": "yesterday"},
    {"at_s": 65.0},
    {"at_s": -300.0},
    {"started_s": -300.0},
], ids=range(13))
async def test_any_other_start_has_a_time_of_its_own(old):
    if isinstance(old, dict):
        old = _old(**old)
    before = datetime.now(timezone.utc)
    started = datetime.fromisoformat(await _started_at_after(old))
    assert timedelta(seconds=-1) < started - before < timedelta(seconds=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RedisConnectionError("refused"), ResponseError("NOPERM")])
async def test_an_error_while_the_old_heartbeat_is_read_is_not_raised(error, caplog):
    old = _old()
    assert await _started_at_after(old, error=error) != json.loads(old)["started_at"]
    assert [r for r in caplog.records if r.name == heartbeat_mod.__name__] == []


@pytest.mark.asyncio
async def test_a_silent_redis_does_not_hold_the_start():
    """`_quick` makes the limit of `ask` short."""
    heartbeat, recorder, _clock = _heartbeat()

    async def _silent(key):
        await asyncio.Event().wait()

    recorder.get = _silent
    await asyncio.wait_for(heartbeat.take_over(), timeout=2)


# --- the loop -----------------------------------------------------------------


class _BeatRedis(_Redis):
    """Also keeps every heartbeat that was written."""

    def __init__(self) -> None:
        super().__init__()
        self.beats: list[dict] = []

    async def set(self, key, value, ex=None) -> None:
        await super().set(key, value, ex=ex)
        if key == heartbeat_key(main_mod.get_settings().redis_prefix):
            self.beats.append(json.loads(value))

    def phases(self) -> list[str]:
        return [beat["phase"] for beat in self.beats]


@pytest.fixture
def beating(authed_app, monkeypatch):
    """A worker that beats and looks for work many times a second."""
    app, factory = authed_app
    app.state.redis = fake = _BeatRedis()
    monkeypatch.setattr(heartbeat_mod, "HEARTBEAT_EVERY_S", 0.05)
    monkeypatch.setattr(main_mod, "_IDLE_WAIT_S", 0.01)
    return fake, lambda: _worker(monkeypatch, factory, fake, SimpleNamespace())


async def _beats(fake: _BeatRedis, phase: str, times: int = 3) -> None:
    """Wait for that many more heartbeats of the phase."""
    wanted = fake.phases().count(phase) + times

    async def _written() -> bool:
        return fake.phases().count(phase) >= wanted

    await _until(_written)


def _recovery(monkeypatch, recover) -> None:
    """Call it inside `_worker`, which stubs the recovery; the loop's task has
    not run yet then."""
    monkeypatch.setattr(main_mod, "recover_pending_tasks", recover)


@pytest.mark.asyncio
async def test_the_loop_beats_starting_during_recovery(beating, monkeypatch):
    fake, worker = beating
    recovered = asyncio.Event()

    async def _recover(*args, **kwargs) -> None:
        await recovered.wait()

    async with worker():
        _recovery(monkeypatch, _recover)
        await _beats(fake, "starting")
        assert set(fake.phases()) == {"starting"}
        recovered.set()
        await _beats(fake, "running")
    phases = fake.phases()
    assert set(phases[phases.index("running"):]) == {"running"}


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["raises", "cancelled"])
async def test_a_start_that_does_not_succeed_leaves_no_heartbeat_behind(
    beating, monkeypatch, end,
):
    fake, worker = beating
    fail = asyncio.Event()

    async def _recover(*args, **kwargs) -> None:
        await fail.wait()
        raise RuntimeError("no database")

    # `_worker` awaits the ended task once more and so raises its error again,
    # in place of a failed assertion: those are made afterwards.
    with contextlib.suppress(RuntimeError):
        async with worker() as task:
            _recovery(monkeypatch, _recover)
            await _beats(fake, "starting")
            if end == "raises":
                fail.set()
            else:
                task.cancel()
            await asyncio.wait({task}, timeout=5)
            ended, written = task.done(), len(fake.beats)
            await asyncio.sleep(0.2)
    assert ended
    assert task.cancelled() == (end == "cancelled")
    assert len(fake.beats) == written


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["recovery", "first turn"])
async def test_starts_in_a_row_that_die_count_from_the_first(beating, monkeypatch, where):
    fake, worker = beating

    async def _die(*args, **kwargs):
        raise RuntimeError("broken")

    async def _recover(*args, **kwargs) -> None:
        await _beats(fake, "starting", times=1)
        await _die()

    if where == "first turn":
        monkeypatch.setattr(main_mod.WorkerPool, "tick", _die)
    written, died = [], []
    for _ in range(2):
        with contextlib.suppress(RuntimeError):
            async with worker() as task:
                if where == "recovery":
                    _recovery(monkeypatch, _recover)
                await asyncio.wait({task}, timeout=5)
                died.append(task.done())
        written.append(len(fake.beats))
    assert died == [True, True]
    assert 0 < written[0] < written[1], "each start left a heartbeat"
    assert set(fake.phases()) == {"starting"}
    assert len({beat["started_at"] for beat in fake.beats}) == 1


@pytest.mark.asyncio
async def test_a_start_after_a_worker_that_ran_has_a_time_of_its_own(beating):
    fake, worker = beating
    for _ in range(2):
        async with worker():
            await _beats(fake, "running", times=1)
    assert len({beat["started_at"] for beat in fake.beats}) == 2


@pytest.mark.asyncio
async def test_a_loop_stuck_in_its_first_turn_goes_silent(beating, monkeypatch):
    fake, worker = beating
    stuck = asyncio.Event()

    async def _tick(self) -> bool:
        stuck.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(main_mod.WorkerPool, "tick", _tick)
    async with worker():
        await asyncio.wait_for(stuck.wait(), timeout=5)
        written = fake.phases()
        assert set(written) == {"starting"}
        await asyncio.sleep(0.5)
        assert fake.phases() == written


@pytest.mark.asyncio
async def test_a_stuck_loop_goes_silent(beating, monkeypatch):
    fake, worker = beating
    stuck = asyncio.Event()
    turns = 0

    async def _tick(self) -> bool:
        nonlocal turns
        turns += 1
        if turns > 1:
            stuck.set()
            await asyncio.Event().wait()
        return False

    monkeypatch.setattr(main_mod.WorkerPool, "tick", _tick)
    async with worker():
        await asyncio.wait_for(stuck.wait(), timeout=5)
        written = len(fake.beats)
        assert written >= 1
        await asyncio.sleep(0.5)
        assert len(fake.beats) == written


@pytest.mark.asyncio
@pytest.mark.parametrize("silent", [False, True])
async def test_the_heartbeat_comes_back_after_an_outage(beating, silent):
    fake, worker = beating
    async with worker() as task:
        await _beats(fake, "running")
        fake.go_away(silent=silent)
        await _refused(fake)
        written = len(fake.beats)
        await asyncio.sleep(0.2)
        assert len(fake.beats) == written
        fake.away = False
        await _beats(fake, "running")
        assert not task.done()
