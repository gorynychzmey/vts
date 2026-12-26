"""Who holds a run: what the row says and what the worker pool does agree
(vts-6ybt).

Everything the API decides about an unfinished run (apply an edit now or leave
it to the worker, delete it now or ask the worker first) it decides from the
run's status and its pause flag. So a run a worker is on must never read
`queued`, and a run no worker is on must not go on reading `running`. The
cases here pause and resume a run through the real endpoints while a step of
it runs in the real WorkerPool.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text

import vts.worker.main as main_mod
from tests.test_edit_apply import (  # noqa: F401 - fixtures
    BASE_OPTIONS,
    WITH_NOTE,
    _edit,
    _flags,
    _lock,
    _no_embeddings,
    _pending_edit_is_sql_null,
    _pool,
    _processor,
    _redis_bus,
    _run,
    _seed,
    _set,
    _stage,
    _start,
    _status_events,
    _until,
    _wire_redis,
    _write,
    redis,
)
from tests.test_rerun_lifecycle import _files, _targets
from vts.db.models import DeliveryAttempt, Recording, StepStatus, Task, TaskStatus
from vts.pipeline.processor import TaskPaused, TaskProcessor

STEPS = ["detect_language", "transcribe_segments", "merge_transcript"]
OUTPUT = "outputs/transcript.txt"


def _steps_that_tell_their_settings(
    monkeypatch, root: Path, during: dict[str, Callable[[], Awaitable[None]]],
) -> list[str]:
    """The processor walks STEPS; the last one writes the language it was run
    with, so a result can be compared with what its run says. `during` hooks
    run once, inside their step. Returns the steps that ran to the end."""
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: list(STEPS))
    finished: list[str] = []

    async def _run_step(
        self, session, repo, task_id, user_id, step_name, dirs, logger, task_options, **kw,
    ):
        step = await repo.upsert_step(task_id, step_name)
        if step.status == StepStatus.completed:
            return
        await repo.set_step_status(step, StepStatus.running)
        await session.commit()
        try:
            hook = during.pop(step_name, None)
            if hook is not None:
                await hook()
        except TaskPaused:
            await repo.set_step_status(step, StepStatus.pending)
            await session.commit()
            raise
        if step_name == "merge_transcript":
            _write(root, OUTPUT, f"in {task_options['language']}")
        finished.append(step_name)
        await repo.set_step_status(step, StepStatus.completed)
        await session.commit()

    monkeypatch.setattr(TaskProcessor, "_run_step", _run_step)
    return finished


def _finishing(body: Callable[[], Awaitable[None]]) -> Callable[[], Awaitable[None]]:
    """`body` as a step that ends before it lets a cancel through."""
    async def _step() -> None:
        work, cancelled = asyncio.ensure_future(body()), False
        while not work.done():
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError()
    return _step


@contextlib.asynccontextmanager
async def _working(pool):
    """The worker's loop over `pool`, without its idle wait."""
    async def _loop() -> None:
        while True:
            await pool.tick()
            await asyncio.sleep(0.005)

    loop = asyncio.create_task(_loop())
    try:
        yield
    finally:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop
        await pool.cancel_all()


def _status_is(factory, run_id, *wanted: str):
    async def _check() -> bool:
        run = await _run(factory, run_id)
        return (run.status.value if run is not None else "gone") in wanted
    return _check


async def _post(client, action: str, run_id) -> str:
    resp = await client.post(f"/api/tasks/{action}", json={"task_ids": [str(run_id)]})
    assert resp.status_code == 200, resp.text
    return resp.json()["results"][str(run_id)]


async def _rerun(factory, root):
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    return rec_id, run.id


# --- pause and resume within one step -----------------------------------------


@pytest.mark.asyncio
async def test_a_run_resumed_within_its_step_stays_running_and_takes_an_edit_at_the_boundary(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _rerun(factory, root)
    seen: dict = {}

    async def _pause_resume_start() -> None:
        seen["pause"] = await _post(client, "pause", run_id)
        seen["resume"] = await _post(client, "resume", run_id)
        seen["status"] = (await _run(factory, run_id)).status.value
        seen["flags"] = _flags(redis, run_id)
        seen["event"] = _status_events(redis, run_id)[-1]["status"]
        held = await _lock(client, run_id)
        seen["mode"] = held["mode"]
        resp = await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
        )
        seen["edit"] = (resp.status_code, resp.json())

    finished = _steps_that_tell_their_settings(
        monkeypatch, root, {"transcribe_segments": _pause_resume_start},
    )
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    async with _working(pool):
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=1000)

    assert seen == {
        "pause": "paused", "resume": "queued", "status": "running", "flags": set(),
        "event": "running", "mode": "running",
        "edit": (202, {"applied": False, "pending": True}),
    }
    stored = await _run(factory, run_id)
    assert stored.status == TaskStatus.completed
    assert stored.options["language"] == "en"
    assert (root / OUTPUT).read_text() == "in en"
    assert await _pending_edit_is_sql_null(factory, run_id)
    # The step in hand was finished, then everything ran again as edited.
    assert finished == ["detect_language", "transcribe_segments", *STEPS]


@pytest.mark.asyncio
async def test_a_delete_after_a_resume_within_the_step_waits_for_the_worker(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _rerun(factory, root)
    seen: dict = {}

    async def _pause_resume_delete() -> None:
        await _post(client, "pause", run_id)
        await _post(client, "resume", run_id)
        before = _files(root)
        resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
        seen["delete"] = resp.json()["results"]
        seen["files_kept"] = _files(root) == before
        async with factory() as session:
            seen["source"] = (await session.get(Recording, rec_id)).source_task_id

    _steps_that_tell_their_settings(
        monkeypatch, root, {"transcribe_segments": _finishing(_pause_resume_delete)},
    )
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    async with _working(pool):
        await _until(_status_is(factory, run_id, "gone"), tries=1000)

    assert seen == {"delete": {str(run_id): "deleting"}, "files_kept": True, "source": run_id}


@pytest.mark.asyncio
async def test_a_resume_after_the_step_saw_the_pause_is_not_lost(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The step read the pause flag and stops; the resume commits before the
    worker writes that down. The run is neither left paused nor left running
    with nobody on it: it is taken again and finishes."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec_id, run_id = await _rerun(factory, root)

    async def _stop_too_late() -> None:
        await _post(client, "pause", run_id)
        assert await _redis_bus(redis).is_pause_requested(run_id)
        assert await _post(client, "resume", run_id) == "queued"
        raise TaskPaused()

    finished = _steps_that_tell_their_settings(
        monkeypatch, root, {"transcribe_segments": _stop_too_late},
    )
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    async with _working(pool):
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=1000)

    assert finished == STEPS
    assert (await _run(factory, run_id)).status == TaskStatus.completed
    # Announced paused once, by the pause itself.
    assert [e["status"] for e in _status_events(redis, run_id)].count("paused") == 1


@contextlib.asynccontextmanager
async def _paused_past_its_grace(
    factory, client, redis, tmp_path, monkeypatch, run_id,
    on_cancel: Callable[[], Awaitable[None]] | None = None,
):
    """A step that asked for the pause of its own run and ignores it, in a pool
    whose next ticks interrupt it. `on_cancel` runs once, inside the step, when
    that cancel arrives. Yields the pool and the steps that ran to the end.

    The worker's loop starts only when the pause is answered. The pause flag
    goes up before the pause commits, so with no grace to wait out a running
    loop could cancel the step within that request, before `on_cancel` counts.
    """
    monkeypatch.setattr(main_mod, "_PAUSE_GRACE_S", 0.0)
    hanging = asyncio.Event()

    async def _pause_and_hang() -> None:
        assert await _post(client, "pause", run_id) == "paused"
        hanging.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if on_cancel is not None:
                await on_cancel()
            raise

    finished = _steps_that_tell_their_settings(
        monkeypatch, tmp_path / "art", {"transcribe_segments": _pause_and_hang},
    )
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    assert await pool.admit() is True
    await asyncio.wait_for(hanging.wait(), timeout=10)
    async with _working(pool):
        yield pool, finished


@pytest.mark.asyncio
async def test_a_resume_while_the_pool_interrupts_for_the_pause_is_not_lost(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The grace has run out and the step is being cancelled when the user
    resumes: the flag is gone by the time the worker looks why it stopped."""
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    seen: dict = {}

    async def _resume() -> None:
        seen["resume"] = await _post(client, "resume", run_id)
        seen["status"] = (await _run(factory, run_id)).status.value
        seen["flags"] = _flags(redis, run_id)

    async with _paused_past_its_grace(
        factory, client, redis, tmp_path, monkeypatch, run_id, _resume,
    ) as (_held, finished):
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=1000)

    # The resume did arrive while the step was being cancelled.
    assert seen == {"resume": "queued", "status": "running", "flags": set()}
    assert (await _run(factory, run_id)).status == TaskStatus.completed
    # The interrupted step ran again, from its start; the one before it did not.
    assert finished == STEPS


@pytest.mark.asyncio
async def test_a_resume_between_the_pools_look_at_the_flag_and_its_cancel_is_not_lost(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The pool reads the flag up, the resume commits, the pool cancels a step
    nobody wants stopped any more."""
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    seen: dict = {}

    async def _cancelled() -> None:
        seen["cancelled"] = (await _run(factory, run_id)).status.value

    async with _paused_past_its_grace(
        factory, client, redis, tmp_path, monkeypatch, run_id, _cancelled,
    ) as (pool, finished):
        real = pool._bus.is_pause_requested

        async def _resume_after_the_look(task_id) -> bool:
            up = await real(task_id)
            # The grace is armed: this look is the one that cancels.
            if up and task_id in pool._pause_deadline and "resume" not in seen:
                seen["resume"] = await _post(client, "resume", run_id)
            return up

        monkeypatch.setattr(pool._bus, "is_pause_requested", _resume_after_the_look)
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=1000)

    assert seen == {"resume": "queued", "cancelled": "running"}
    assert (await _run(factory, run_id)).status == TaskStatus.completed
    assert finished == STEPS


@pytest.mark.asyncio
async def test_a_second_pause_while_the_pool_interrupts_wins_over_the_resume(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    seen: list[str] = []

    async def _resume_and_pause() -> None:
        seen.append(await _post(client, "resume", run_id))
        seen.append(await _post(client, "pause", run_id))

    async with _paused_past_its_grace(
        factory, client, redis, tmp_path, monkeypatch, run_id, _resume_and_pause,
    ) as (pool, finished):
        async def _let_go() -> bool:
            return pool.active_count == 0

        await _until(_let_go, tries=1000)
        assert seen == ["queued", "paused"]
        assert (await _run(factory, run_id)).status == TaskStatus.paused
        assert _flags(redis, run_id) == set()
        assert finished == ["detect_language"]

        # The last word is the user's: it goes on when resumed.
        assert await _post(client, "resume", run_id) == "queued"
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=1000)
    assert (await _run(factory, run_id)).status == TaskStatus.completed
    assert finished == STEPS


@pytest.mark.asyncio
@pytest.mark.parametrize("found_up", [False, True])
@pytest.mark.parametrize("resumed", [False, True])
async def test_a_pause_as_the_run_is_admitted_holds_unless_it_was_resumed(
    authed_app, client, redis, tmp_path, monkeypatch, resumed, found_up,
):
    """The pool reads the requests in the transaction that takes the run off
    the queue, so a pause or a resume of it comes right after that at the
    earliest: before the run starts. Neither is written over, whether or not
    the pool had found a (stale) pause flag already."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec_id, run_id = await _rerun(factory, root)
    finished = _steps_that_tell_their_settings(monkeypatch, root, {})
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    if found_up:
        await pool._bus.request_pause(run_id)
    real = pool._delete_if_requested
    seen: list[str] = []

    async def _right_after(task_id) -> bool:
        if not seen:
            seen.append(await _post(client, "pause", run_id))
            if resumed:
                seen.append(await _post(client, "resume", run_id))
        return await real(task_id)

    monkeypatch.setattr(pool, "_delete_if_requested", _right_after)
    assert await pool.admit() is (resumed or not found_up)
    async with _working(pool):
        async def _settled() -> bool:
            run = await _run(factory, run_id)
            return run.status.value in ("paused", "completed", "failed") and not pool.active_count

        await _until(_settled, tries=1000)
    assert seen == ["paused", "queued"][:1 + resumed]
    assert _flags(redis, run_id) == set()
    status = (await _run(factory, run_id)).status
    assert (status, finished) == (
        (TaskStatus.completed, STEPS) if resumed else (TaskStatus.paused, [])
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("resumed_first", [False, True])
async def test_a_delete_while_the_pool_interrupts_for_the_pause_goes_through(
    authed_app, client, redis, tmp_path, monkeypatch, resumed_first,
):
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    seen: dict = {}

    async def _delete() -> None:
        if resumed_first:
            await _post(client, "resume", run_id)
        resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
        seen.update(resp.json()["results"])

    async with _paused_past_its_grace(
        factory, client, redis, tmp_path, monkeypatch, run_id, _delete,
    ) as (_held, finished):
        await _until(_status_is(factory, run_id, "gone"), tries=1000)

    assert seen == {str(run_id): "deleting"}
    assert finished == ["detect_language"]


@pytest.mark.asyncio
async def test_a_resume_after_the_pause_was_honoured_queues_the_run(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec_id, run_id = await _rerun(factory, root)

    async def _pause() -> None:
        await _post(client, "pause", run_id)

    _steps_that_tell_their_settings(monkeypatch, root, {"transcribe_segments": _pause})
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    async with _working(pool):
        async def _let_go() -> bool:
            return pool.active_count == 0 and (await _run(factory, run_id)).status == TaskStatus.paused

        await _until(_let_go, tries=1000)
    assert _flags(redis, run_id) == set()

    assert await _post(client, "resume", run_id) == "queued"

    assert (await _run(factory, run_id)).status == TaskStatus.queued
    assert _status_events(redis, run_id)[-1]["status"] == "queued"


# --- the pool settles what the row says ---------------------------------------


@pytest.mark.asyncio
async def test_an_active_run_found_queued_goes_back_to_running(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The pause flag was lost (Redis restarted) while the step went on, so
    the resume could not know a worker still has the run."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _rerun(factory, root)
    seen: dict = {}

    async def _lose_the_flag() -> None:
        await _post(client, "pause", run_id)
        redis.store.clear()
        await _post(client, "resume", run_id)
        await _until(_status_is(factory, run_id, "running"), tries=1000)
        held = await _lock(client, run_id)
        resp = await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
        )
        seen["edit"] = resp.status_code

    _steps_that_tell_their_settings(
        monkeypatch, root, {"transcribe_segments": _lose_the_flag},
    )
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    async with _working(pool):
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=1500)

    assert seen == {"edit": 202}
    assert (await _run(factory, run_id)).options["language"] == "en"
    assert (root / OUTPUT).read_text() == "in en"


@pytest.mark.asyncio
async def test_a_run_resumed_on_an_orphaned_pause_flag_is_worked_on(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """A failed resume raised the pause flag again after the worker had let
    go. The next resume takes it for a worker's and writes `running`; the
    pool, which has no such run, queues it."""
    monkeypatch.setattr(main_mod, "_UNHELD_SWEEP_S", 0.0)
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec_id, run_id = await _rerun(factory, root)
    await _set(factory, run_id, status="paused")
    await _redis_bus(redis).request_pause(run_id)
    assert await _post(client, "resume", run_id) == "queued"
    assert (await _run(factory, run_id)).status == TaskStatus.running

    _steps_that_tell_their_settings(monkeypatch, root, {})
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    async with _working(pool):
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=1000)

    assert (await _run(factory, run_id)).status == TaskStatus.completed


@pytest.mark.asyncio
async def test_an_orphaned_pause_flag_is_withdrawn_and_the_run_stays_paused(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    monkeypatch.setattr(main_mod, "_UNHELD_SWEEP_S", 0.0)
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _rerun(factory, root)
    await _set(factory, run_id, status="paused")
    await _redis_bus(redis).request_pause(run_id)
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)

    assert await pool.tick() is False

    assert _flags(redis, run_id) == set()
    assert (await _run(factory, run_id)).status == TaskStatus.paused
    # A Start is applied at once rather than refused as `pausing`.
    held = await _lock(client, run_id)
    resp = await _edit(
        client, rec_id, token=held["token"],
        options={**BASE_OPTIONS, "prompts": WITH_NOTE}, start_stage="prompts",
    )
    assert (resp.status_code, resp.json()) == (200, {"applied": True})


@pytest.mark.asyncio
async def test_a_failing_delete_of_a_paused_run_is_tried_once_and_left_to_the_user(
    authed_app, client, redis, tmp_path, monkeypatch, caplog,
):
    """Nobody holds the paused run, but its pause flag is still up, so its
    delete is left to the worker. It fails: every sweep tried and logged it
    again, until the flag expired. The run is failed, as after any other
    failed delete, and the user's next delete goes through at once."""
    monkeypatch.setattr(main_mod, "_UNHELD_SWEEP_S", 0.0)
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    await _set(factory, run_id, status="paused")
    await _redis_bus(redis).request_pause(run_id)

    async def _delete() -> str:
        resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
        return resp.json()["results"][str(run_id)]

    assert await _delete() == "deleting"
    tries = []

    async def _broken(session, task_id, **kwargs):
        tries.append(task_id)
        raise OSError("disk full")

    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    with monkeypatch.context() as broken:
        broken.setattr(main_mod, "finish_requested_delete", _broken)
        for _ in range(4):
            await pool.tick()

    assert tries == [run_id]
    assert len([r for r in caplog.records if r.exc_info and "deleting rerun" in r.message]) == 1
    stored = await _run(factory, run_id)
    assert stored.status == TaskStatus.failed and stored.options["delete_requested"]
    assert [e["status"] for e in _status_events(redis, run_id)] == ["failed"]
    assert await _delete() == "deleted"
    assert await _run(factory, run_id) is None


@pytest.mark.asyncio
async def test_a_run_whose_delete_was_withdrawn_is_not_failed_for_it(
    authed_app, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    options = (await _run(factory, run_id)).options
    await _set(factory, run_id, status="paused", options={**options, "delete_requested": True})

    async def _withdrawn_meanwhile(session, task_id, **kwargs):
        await _set(factory, run_id, options=options)
        raise OSError("disk full")

    monkeypatch.setattr(main_mod, "finish_requested_delete", _withdrawn_meanwhile)
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    assert await pool._delete_if_requested(run_id) is True
    assert (await _run(factory, run_id)).status == TaskStatus.paused


@pytest.mark.asyncio
async def test_a_redis_outage_skips_the_sweep_and_the_loop_goes_on(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    monkeypatch.setattr(main_mod, "_UNHELD_SWEEP_S", 0.0)
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    await _set(factory, run_id, status="paused")
    await _redis_bus(redis).request_pause(run_id)
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    real = pool._bus.is_pause_requested

    async def _down(task_id):
        raise ConnectionError("redis is away")

    monkeypatch.setattr(pool._bus, "is_pause_requested", _down)
    # The sweep logs and skips: the tick answers, the flag stays.
    assert await pool.tick() is False
    assert _flags(redis, run_id) == {"pause"}

    # Redis is back: the next sweep settles the run as before.
    monkeypatch.setattr(pool._bus, "is_pause_requested", real)
    assert await pool.tick() is False
    assert _flags(redis, run_id) == set()
    assert (await _run(factory, run_id)).status == TaskStatus.paused


@pytest.mark.asyncio
async def test_the_sweep_leaves_the_pools_own_runs_alone(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    monkeypatch.setattr(main_mod, "_UNHELD_SWEEP_S", 0.0)
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec_id, run_id = await _rerun(factory, root)
    inside, go_on = asyncio.Event(), asyncio.Event()

    async def _wait() -> None:
        inside.set()
        await go_on.wait()

    finished = _steps_that_tell_their_settings(monkeypatch, root, {"transcribe_segments": _wait})
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    assert await pool.tick() is True
    await asyncio.wait_for(inside.wait(), timeout=10)
    for _ in range(3):
        assert await pool.tick() is False
    assert (await _run(factory, run_id)).status == TaskStatus.running
    go_on.set()
    async with _working(pool):
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=1000)
    assert finished == STEPS


@pytest.mark.asyncio
async def test_a_run_whose_coroutine_crashed_is_failed_not_left_running(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _rerun(factory, root)
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))

    async def _crash(_task_id) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(proc, "process_task", _crash)
    pool = _pool(factory, proc, redis)
    async with _working(pool):
        async def _told() -> bool:
            return bool(_status_events(redis, run_id))

        await _until(_told, tries=1000)

    stored = await _run(factory, run_id)
    assert stored.error_message == "no space left on device"
    last = _status_events(redis, run_id)[-1]
    assert (last["status"], last["error"]) == ("failed", "no space left on device")
    # As after any failed rerun, the recording shows its previous version.
    assert stored.options.get("base_restored") is True


# --- the voice dialog's "save and continue" -----------------------------------


@pytest.mark.asyncio
async def test_continuing_a_run_that_is_not_waiting_saves_the_names_only(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """A stale voice dialog in a second tab continues a run that runs again."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _rerun(factory, root)
    _write(root, "outputs/speaker_matches.json", json.dumps({"speakers": {}}))
    seen: dict = {}

    async def _continue_and_start() -> None:
        resp = await client.post(f"/api/tasks/{run_id}/speakers", json={
            "resolutions": [{
                "speaker_label": "SPEAKER_00", "action": "leave_anonymous",
                "add_fragment": False, "outcome": "left_anonymous",
            }],
            "continue_task": True,
        })
        seen["continue"] = (resp.status_code, resp.json())
        seen["status"] = (await _run(factory, run_id)).status.value
        held = await _lock(client, run_id)
        resp = await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
        )
        seen["edit"] = resp.status_code

    _steps_that_tell_their_settings(
        monkeypatch, root, {"transcribe_segments": _continue_and_start},
    )
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    async with _working(pool):
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=1000)

    assert seen == {
        "continue": (200, {"results": {"SPEAKER_00": "resolved"}}),
        "status": "running", "edit": 202,
    }
    assert (root / OUTPUT).read_text() == "in en"
    async with factory() as session:
        queued = (await session.scalars(select(Task.status).where(Task.id == run_id))).all()
    assert queued == [TaskStatus.completed]


# --- a pause or a stop that comes as the run completes (vts-1dhr) -------------


async def _rerun_with_a_delivery(factory, root):
    [target] = (await _targets(factory, ["a"])).values()
    _first, rec_id = await _seed(factory, root)
    run = await _start(
        factory, rec_id, start_stage=_stage("transcription"),
        options={**BASE_OPTIONS, "delivery": [{"deliver_to": str(target)}]},
    )
    return run.id


async def _deliveries(factory, run_id) -> int:
    async with factory() as session:
        return len((await session.scalars(
            select(DeliveryAttempt).where(DeliveryAttempt.task_id == run_id)
        )).all())


def _hanging_push(monkeypatch, proc) -> asyncio.Event:
    """The push after the completion never returns: the moment in between."""
    reached = asyncio.Event()

    async def _push(session, user_id, payload) -> None:
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(proc._ctx, "send_push_safe", _push)
    return reached


@pytest.mark.asyncio
async def test_a_pause_during_the_last_step_does_not_undo_the_completion(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The last step ended within the grace; what is left is announcing it."""
    _app, factory = authed_app
    monkeypatch.setattr(main_mod, "_PAUSE_GRACE_S", 0.0)
    run_id = await _rerun_with_a_delivery(factory, tmp_path / "art")

    async def _pause() -> None:
        assert await _post(client, "pause", run_id) == "paused"

    _steps_that_tell_their_settings(
        monkeypatch, tmp_path / "art", {"merge_transcript": _pause},
    )
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    reached = _hanging_push(monkeypatch, proc)
    pool = _pool(factory, proc, redis)
    assert await pool.admit() is True
    await asyncio.wait_for(reached.wait(), timeout=10)
    for _ in range(3):
        await pool.watch_cancels()
        await asyncio.sleep(0.05)

    # The pause had nothing left to stop: the run was not interrupted for it.
    assert pool.active_count == 1 and pool._cancel_sent == set()
    assert _flags(redis, run_id) == set()
    await pool.cancel_all()
    assert (await _run(factory, run_id)).status == TaskStatus.completed
    assert await _deliveries(factory, run_id) == 1


@pytest.mark.asyncio
async def test_a_pause_flag_raised_after_the_completion_leaves_the_run_completed(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Whatever raises it there, a completed run has nothing left to pause."""
    _app, factory = authed_app
    monkeypatch.setattr(main_mod, "_PAUSE_GRACE_S", 0.0)
    run_id = await _rerun_with_a_delivery(factory, tmp_path / "art")
    _steps_that_tell_their_settings(monkeypatch, tmp_path / "art", {})
    bus = _redis_bus(redis)
    proc = _processor(factory, tmp_path, monkeypatch, bus)
    reached = _hanging_push(monkeypatch, proc)
    pool = _pool(factory, proc, redis)
    assert await pool.admit() is True
    await asyncio.wait_for(reached.wait(), timeout=10)
    await bus.request_pause(run_id)

    async def _reaped() -> bool:
        await pool.watch_cancels()
        await pool.reap()
        return pool.active_count == 0

    await _until(_reaped)
    assert (await _run(factory, run_id)).status == TaskStatus.completed
    assert await _deliveries(factory, run_id) == 1
    assert _flags(redis, run_id) == set()
    assert "paused" not in [e["status"] for e in _status_events(redis, run_id)]


@pytest.mark.asyncio
async def test_a_worker_stopped_right_after_the_completion_keeps_the_deliveries(
    authed_app, redis, tmp_path, monkeypatch,
):
    """Every deploy stops the worker; a completed run is not taken up again, so
    a delivery not queued with the completion would never be sent."""
    _app, factory = authed_app
    run_id = await _rerun_with_a_delivery(factory, tmp_path / "art")
    _steps_that_tell_their_settings(monkeypatch, tmp_path / "art", {})
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    reached = _hanging_push(monkeypatch, proc)
    pool = _pool(factory, proc, redis)
    assert await pool.admit() is True
    await asyncio.wait_for(reached.wait(), timeout=10)
    await pool.cancel_all()

    assert (await _run(factory, run_id)).status == TaskStatus.completed
    assert await _deliveries(factory, run_id) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [True, False])
async def test_a_lost_answer_to_the_completing_commit(
    authed_app, redis, tmp_path, monkeypatch, committed,
):
    """The commit raises. When it went through all the same, the run stays
    completed: as failed it would offer a Retry that delivers twice (vts-2la1)."""
    _app, factory = authed_app
    run_id = await _rerun_with_a_delivery(factory, tmp_path / "art")
    _steps_that_tell_their_settings(monkeypatch, tmp_path / "art", {})
    proc = _processor(factory, tmp_path, monkeypatch, _redis_bus(redis))
    enqueue = proc._enqueue_deliveries

    async def _then_break_the_commit(session, *args):
        queued = await enqueue(session, *args)
        commit = session.commit

        async def _commit() -> None:
            session.commit = commit
            await (commit() if committed else session.rollback())
            raise ConnectionError("connection lost during commit")

        session.commit = _commit
        return queued

    monkeypatch.setattr(proc, "_enqueue_deliveries", _then_break_the_commit)
    pushed = []

    async def _push(_session, _user_id, payload) -> None:
        pushed.append(payload["status"])

    monkeypatch.setattr(proc._ctx, "send_push_safe", _push)
    dropped = AsyncMock()
    monkeypatch.setattr("vts.pipeline.processor.drop_versions_audio", dropped)
    await proc.process_task(run_id)

    assert dropped.await_count == (1 if committed else 0)
    ended = "completed" if committed else "failed"
    stored = await _run(factory, run_id)
    assert stored.status == TaskStatus(ended)
    assert await _deliveries(factory, run_id) == (1 if committed else 0)
    assert [e["status"] for e in _status_events(redis, run_id)][-1] == ended
    assert pushed == [ended]


@pytest.mark.asyncio
async def test_a_delivery_that_cannot_be_queued_does_not_undo_the_completion(
    authed_app, redis, tmp_path, monkeypatch,
):
    """The database refuses the delivery: only that is rolled back."""
    _app, factory = authed_app
    run_id = await _rerun_with_a_delivery(factory, tmp_path / "art")
    _steps_that_tell_their_settings(monkeypatch, tmp_path / "art", {})

    async def _refused(repo, task, **_kw) -> int:
        await repo.session.execute(text("SELECT 1 / 0"))
        return 1

    monkeypatch.setattr("vts.delivery.queue.enqueue_deliveries", _refused)
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run_id)

    assert (await _run(factory, run_id)).status == TaskStatus.completed
    assert await _deliveries(factory, run_id) == 0
    assert [e["status"] for e in _status_events(redis, run_id)][-1] == "completed"


@pytest.mark.asyncio
async def test_a_failure_to_read_what_was_sent_before_does_not_undo_the_completion(
    authed_app, redis, tmp_path, monkeypatch,
):
    """"Send again" is off, and the database refuses the look at the previous
    version. Nothing is sent, and the run is completed all the same."""
    _app, factory = authed_app
    root = tmp_path / "art"
    [target] = (await _targets(factory, ["a"])).values()
    _first, rec_id = await _seed(factory, root)
    run = await _start(
        factory, rec_id, start_stage=_stage("transcription"), resend=False,
        options={**BASE_OPTIONS, "delivery": [{"deliver_to": str(target)}]},
    )
    _steps_that_tell_their_settings(monkeypatch, root, {})

    async def _refused(repo, task):
        await repo.session.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr("vts.delivery.queue._already_delivered", _refused)
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run.id)

    assert (await _run(factory, run.id)).status == TaskStatus.completed
    assert await _deliveries(factory, run.id) == 0


@pytest.mark.asyncio
async def test_a_redis_outage_after_the_completion_leaves_the_run_completed(
    authed_app, redis, tmp_path, monkeypatch,
):
    """Written over as failed, the run would be retried, and its delivery,
    queued with the completion, sent twice."""
    _app, factory = authed_app
    run_id = await _rerun_with_a_delivery(factory, tmp_path / "art")
    _steps_that_tell_their_settings(monkeypatch, tmp_path / "art", {})
    bus = _redis_bus(redis)
    proc = _processor(factory, tmp_path, monkeypatch, bus)
    real = bus.publish_event

    async def _down(*_a, **_kw):
        raise ConnectionError("redis is gone")

    async def _publish(**kw) -> None:
        if kw["data"].get("status") == "completed":
            await _down()
        await real(**kw)

    monkeypatch.setattr(proc.bus, "publish_event", _publish)
    monkeypatch.setattr(proc.bus, "clear_pause_request", _down)
    await proc.process_task(run_id)

    assert (await _run(factory, run_id)).status == TaskStatus.completed
    assert await _deliveries(factory, run_id) == 1
