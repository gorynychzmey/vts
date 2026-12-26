from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import logging
import signal
import time
import uuid
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vts.core.config import get_settings
from vts.core.failures import classify_failure_code
from vts.core.logging import configure_logging
from vts.db.models import Task, TaskStatus, utcnow
from vts.api._helpers.recordings import (
    announce_deleted,
    finish_archives,
    finish_requested_delete,
    finish_requested_deletes,
    remove_files_of_deleted_run,
)
from vts.services.reprocess import (
    PAUSE_WITHDRAWN_KEY,
    WORKER_HELD_STATUSES,
    is_being_deleted,
    on_rerun_failed,
    recover_failed_reruns,
    recover_interrupted_starts,
    settle_parked_reruns,
    settle_paused_pending_edits,
    settle_pending_edit,
)
from vts.db.repo import Repo
from vts.db.session import SessionLocal
from vts.delivery.consumer import delivery_loop
from vts.pipeline.processor import TaskProcessor
from vts.services.redis_bus import AnnouncedRun, RedisBus, announce_status
from vts.services.redis_client import make_redis
from vts.services.redis_outage import OUTAGE_ERRORS, ask, limited, redis_outage, wake_on_message
from vts.services.step_weights_recompute import recompute_all_users
from vts.services.upload_session import delete_abandoned_sessions, find_abandoned_sessions
from vts.services.versions_retention import sweep_versions
from vts.services.worker_heartbeat import WorkerHeartbeat
from vts.worker.lanes import LaneManager


# How long an idle worker waits for a message before it looks by itself.
_IDLE_WAIT_S = 5.0

# How long a pause request waits for the step to stop itself before the pool
# interrupts it with atask.cancel().
#
# Only the step can free the hardware: yt-dlp and the diarization sidecar are
# child processes, and atask.cancel() unwinds the awaiting coroutine without
# touching them. Both steps poll the pause flag from their progress callback
# and kill the child themselves, but download throttles that Redis lookup to
# _CANCEL_POLL_INTERVAL_S = 1.0s and acts on the answer one tick later, so it
# needs up to ~2s. Cancelling immediately therefore won all but a sliver of
# the races and the child survived the pause. Three seconds covers the two
# second worst case plus the kill and unwind, and is still far below the tick
# budget of anything a user would notice.
#
# Cancel is deliberately NOT graced: a canceled task is discarded, so there is
# no cooperative shutdown worth waiting for.
_PAUSE_GRACE_S = 3.0

# How often the pool looks for runs whose row names a worker although no
# worker has them (`WorkerPool.settle_unheld`). As long as the loop's idle wait.
_UNHELD_SWEEP_S = 5.0

# How often the pool looks whether its active runs were deleted
# (`WorkerPool.interrupt_deleted`): normally the cancel has told it at once.
_DELETED_LOOK_S = 5.0

# How long the pool waits before it repeats requests that Redis refused to take
# (`WorkerPool._repeat_requests`): each attempt locks the rows of its runs.
_REFUSED_PAUSE_S = 5.0

# A rerun whose requested delete failed is set failed from these statuses
# only: held by a worker, stopped by the delete's own cancel (vts-6ybt), or
# paused. Left paused with its pause flag up, every sweep would try again, and
# the user's next delete would only be left to the worker once more (vts-rqc5).
_FAILABLE_UNDELETED = frozenset(
    (*WORKER_HELD_STATUSES, TaskStatus.canceled, TaskStatus.paused)
)

# How long each start-up recovery sweep may take before the worker gives up
# on it, logs, and starts anyway: a sweep that hangs (a lock never granted)
# must not keep the queue from being served. As the API's. It does not bound a
# file operation on a disk that does not answer: files being put back are
# waited for, since no run may start while they are. What only frees space is
# no such sweep (`_finish_archives`).
_START_UP_SWEEP_TIMEOUT_S = 600.0


async def recover_pending_tasks(
    log: logging.Logger, *, bus: Any = None, settings: Any = None,
) -> list[uuid.UUID]:
    # Reruns deleted while a worker held them are finished first, before the
    # runs a dead worker left `running` are queued again: a marked run must
    # never be picked up (vts-6ybt). requeue_running_tasks skips marked runs
    # too, should this fail.
    try:
        async with SessionLocal() as session:
            deleted = await asyncio.wait_for(
                finish_requested_deletes(session), timeout=_START_UP_SWEEP_TIMEOUT_S,
            )
        if deleted:
            log.info("deleted reruns whose delete was pending: %s", len(deleted))
    except Exception:  # noqa: BLE001 - recovery must never break startup
        log.warning("finishing pending rerun deletes failed", exc_info=True)
    async with SessionLocal() as session:
        repo = Repo(session)
        recovered_running = await repo.requeue_running_tasks()
        await session.commit()
    if recovered_running:
        log.info("recovered running tasks: %s", len(recovered_running))
    # Reprocess starts that died after moving the recording's files into
    # their version are undone.
    try:
        async with SessionLocal() as session:
            undone = await asyncio.wait_for(
                recover_interrupted_starts(session), timeout=_START_UP_SWEEP_TIMEOUT_S,
            )
        if undone:
            log.info("undid interrupted reprocess starts: %s", undone)
    except Exception:  # noqa: BLE001 - recovery must never break startup
        log.warning("undoing interrupted reprocess starts failed", exc_info=True)
    # Reruns that failed while the worker died before restoring the
    # recording's previous version get the restore now.
    try:
        async with SessionLocal() as session:
            restored = await asyncio.wait_for(
                recover_failed_reruns(session), timeout=_START_UP_SWEEP_TIMEOUT_S,
            )
        if restored:
            log.info("restored the previous version for failed reruns: %s", len(restored))
    except Exception:  # noqa: BLE001 - recovery must never break startup
        log.warning("restoring failed reruns failed", exc_info=True)
    # Failed reruns whose Retry died after it had replaced the recording's
    # files: the recording shows its previous version's again (vts-isid).
    try:
        async with SessionLocal() as session:
            await asyncio.wait_for(
                settle_parked_reruns(session), timeout=_START_UP_SWEEP_TIMEOUT_S,
            )
    except Exception:  # noqa: BLE001 - recovery must never break startup
        log.warning("putting back the files of parked reruns failed", exc_info=True)
    # Edits a dialog's Start left pending on runs that ended paused while no
    # worker settled them (a worker that died after a forced pause): applied
    # under the pause (vts-6ybt).
    if bus is not None:
        try:
            async with SessionLocal() as session:
                settled = await asyncio.wait_for(
                    settle_paused_pending_edits(session, bus, settings=settings),
                    timeout=_START_UP_SWEEP_TIMEOUT_S,
                )
            if settled:
                log.info("applied pending edits on paused runs: %s", len(settled))
        except Exception:  # noqa: BLE001 - recovery must never break startup
            log.warning("settling pending edits failed", exc_info=True)
    return recovered_running


async def _finish_archives() -> None:
    """Free the media an archive did not get to delete (`finish_archives`),
    once, beside the queue: no run needs it, and a disk that does not answer
    must not keep the worker from its runs."""
    log = logging.getLogger("vts.worker")
    try:
        async with SessionLocal() as session:
            freed = await finish_archives(session)
        if freed:
            log.info("freed the media of archived recordings: %s", freed)
    except Exception:  # noqa: BLE001 - logged, the next start tries again
        log.warning("freeing the media of archived recordings failed", exc_info=True)


async def reconcile_diarization_jobs(processor: TaskProcessor, log: logging.Logger) -> None:
    """Cancel every diarization job the sidecar is still holding at startup.

    This runs right after recover_pending_tasks, which has just moved every
    in-flight task back to `queued`. That leaves no task in a state that owns a
    running job, so every job the sidecar still lists is orphaned: its result is
    headed for a task that will be re-run from scratch (or one deleted while the
    worker was down). The caller runs this before subscribing to the work
    queue, so no re-attaching run has POSTed a fresh job yet — the job cancelled
    here is always the pre-restart one.

    The idle TTL would eventually reap these, but that burns up to a full TTL of
    CPU. Best-effort: an optimisation over the TTL, never a boot blocker, so any
    failure is logged and swallowed here rather than relying on the callee.
    """
    try:
        job_ids = await processor.diarization.list_jobs()
        for job_id in job_ids:
            await processor.diarization.cancel(job_id)
    except Exception:  # noqa: BLE001 - reconciliation must never break startup
        log.warning("diarization reconciliation failed", exc_info=True)
        return
    if job_ids:
        log.info("cancelled %d orphaned diarization job(s) on startup", len(job_ids))


async def _step_weights_tick(*, min_samples: int) -> None:
    await recompute_all_users(SessionLocal, min_samples=min_samples)


async def _step_weights_loop() -> None:
    settings = get_settings()
    log = logging.getLogger("vts.worker")
    # Small startup jitter so a fresh deploy doesn't recompute before the
    # queue has drained; then recompute on the configured interval.
    await asyncio.sleep(5)
    while True:
        try:
            await _step_weights_tick(min_samples=settings.progress_weights_min_samples)
        except Exception:
            log.exception("step-weights loop iteration failed")
        await asyncio.sleep(settings.progress_weights_recompute_interval_seconds)


async def _upload_gc_tick(*, artifacts_root, ttl_seconds: int) -> list[uuid.UUID]:
    """Delete uploads abandoned before finalize (vts-ee3).

    Scanning and unlinking are blocking, so they run in a thread; the Task-row
    check is one query for the whole sweep rather than one per directory.
    """
    candidates = await asyncio.to_thread(
        find_abandoned_sessions, artifacts_root, ttl_seconds=ttl_seconds
    )
    if not candidates:
        return []
    async with SessionLocal() as session:
        live = await Repo(session).task_ids_in(list(candidates))
    return await asyncio.to_thread(
        delete_abandoned_sessions, candidates, has_task=live.__contains__
    )


async def _upload_gc_loop() -> None:
    settings = get_settings()
    log = logging.getLogger("vts.worker")
    await asyncio.sleep(5)
    while True:
        try:
            removed = await _upload_gc_tick(
                artifacts_root=settings.artifacts_root,
                ttl_seconds=settings.upload_session_ttl_seconds,
            )
            if removed:
                log.info("upload-gc: removed %s abandoned session(s)", len(removed))
        except Exception:
            log.exception("upload-gc loop iteration failed")
        await asyncio.sleep(settings.upload_gc_interval_seconds)


async def _session_gc_loop() -> None:
    """Reclaim expired browser sessions (vts-akf8).

    Redis expired these itself; a row does not, so without this sweep the table
    keeps every session ever issued. Purely space reclamation — an expired
    session stops resolving the moment it expires, because session_store.lookup
    filters on expires_at rather than trusting this to have run.
    """
    from vts.services import session_store

    settings = get_settings()
    log = logging.getLogger("vts.worker")
    await asyncio.sleep(5)
    while True:
        try:
            async with SessionLocal() as session:
                removed = await session_store.purge_expired(session)
                await session.commit()
            if removed:
                log.info("session-gc: removed %s expired session(s)", removed)
        except Exception:
            log.exception("session-gc loop iteration failed")
        await asyncio.sleep(settings.session_gc_interval_seconds)


async def _versions_gc_loop() -> None:
    """Remove result versions older than `versions_retention_days`, and the
    working audio of the others (vts-wzoc). Which ones may go: `vts.services.versions_retention`."""
    settings = get_settings()
    log = logging.getLogger("vts.worker")
    await asyncio.sleep(5)
    while True:
        try:
            done = await sweep_versions(
                SessionLocal, retention_days=settings.versions_retention_days, now=utcnow(),
            )
            log.info(
                "versions-gc: removed %s version(s) (kept for %s days, 0 = forever) "
                "and the audio of %s more, freed %s bytes; "
                "skipped %s recording(s) with an unfinished run and %s in use; "
                "%s version(s) of unknown age, %s failure(s)",
                done.removed, settings.versions_retention_days, done.audio_dropped, done.freed_bytes,
                done.unfinished, done.locked, done.unreadable, done.failed,
            )
        except Exception:
            log.exception("versions-gc loop iteration failed")
        await asyncio.sleep(settings.versions_gc_interval_seconds)


async def _publish_lane_snapshot(redis: Redis, prefix: str, snapshot: dict[str, list[str]]) -> None:
    # Best-effort cache (10s TTL): a transient Redis failure here must never
    # propagate into LaneManager's slot bookkeeping, so swallow and log.
    try:
        await ask(redis.setex(f"{prefix}queue:lanes", 10, json.dumps(snapshot)))
    except Exception:
        logging.getLogger("vts.worker").warning(
            "failed to publish lane snapshot", exc_info=True
        )


class WorkerPool:
    """Runs several tasks concurrently, up to ``max_active``.

    Owns a dict of in-flight asyncio Tasks keyed by task id and drives their
    lifecycle in three cooperating phases the loop calls each tick:

    * ``admit``   — dequeue queued tasks up to remaining capacity and spawn
      ``processor.process_task`` coroutines. Deletes a run whose delete was
      requested instead of starting it.
    * ``watch_cancels`` — cancel the asyncio Task of any active task whose id
      has a cancel request, once. A pause request first gets a grace window
      (``_PAUSE_GRACE_S``) in which the step may stop itself. The same for a
      run whose row says it was deleted (``interrupt_deleted``).
    * ``reap`` — collect finished coroutines, log the outcome, and clear the
      cancel flag and internal bookkeeping.

    The pool is the one place that knows which runs a worker holds, and the
    API decides by what the rows say (vts-6ybt): it edits or deletes a run at
    once unless its status is running or waiting, or it is paused with its
    pause flag up. So the pool also keeps the rows true: a run it has reaped
    does not go on reading `running` (``_settle_let_go``), nor does one it
    never had (``settle_unheld``), and a run it has does not read `queued`
    (``hold_active``).

    While Redis is away the runs it has go on, and no other is taken: whether
    one was asked to stop is not known then (vts-8p5y).
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        bus: Any,
        processor: Any,
        max_active: int,
    ) -> None:
        self._session_factory = session_factory
        self._bus = bus
        self._processor = processor
        self._max_active = max(int(max_active), 1)
        self._active: dict[uuid.UUID, asyncio.Task] = {}
        # Each active run's recording and directory, for when both rows are
        # deleted meanwhile.
        self._outputs: dict[uuid.UUID, tuple[uuid.UUID | None, str]] = {}
        self._cancel_sent: set[uuid.UUID] = set()
        # task_id -> monotonic deadline after which a pending pause stops
        # being cooperative and is enforced with atask.cancel().
        self._pause_deadline: dict[uuid.UUID, float] = {}
        # Redis did not answer for an active run: what was asked of the runs
        # is asked again once it does (`_repeat_requests`).
        self._requests_unknown = False
        # Set while Redis answers but refuses these requests: when to try again.
        self._refused_until: float | None = None
        self._next_unheld_sweep = 0.0
        self._next_deleted_look = 0.0
        # Active runs whose cancel flag was found to be left over (`admit`).
        self._stale_cancels: set[uuid.UUID] = set()
        self._log = logging.getLogger("vts.worker")

    @property
    def active_count(self) -> int:
        return len(self._active)

    async def _asked_of(self, task_id: uuid.UUID) -> tuple[bool, bool] | None:
        """Whether a cancel and a pause of the run are requested. None while
        Redis is away: not known. A cancel makes a pause moot."""
        canceled = await ask(self._bus.is_cancel_requested(task_id))
        if canceled and task_id not in self._stale_cancels:
            return True, False
        if canceled is False:
            self._stale_cancels.discard(task_id)
        paused = None if canceled is None else await ask(self._bus.is_pause_requested(task_id))
        return None if paused is None else (False, paused)

    async def admit(self) -> bool:
        """Dequeue up to remaining capacity and spawn coroutines.

        Returns True if at least one task was admitted (spawned)."""
        admitted = False
        # Runs taken with an old pause in this call, and those taken twice:
        # Redis does not drop the flag, and the next turn tries again.
        unpaused: set[uuid.UUID] = set()
        put_off: set[uuid.UUID] = set()
        while len(self._active) < self._max_active:
            async with self._session_factory() as session:
                repo = Repo(session)
                # Not one whose coroutine is still here: an edit applied at a
                # step boundary queues the run from inside it (vts-6ybt). It is
                # admitted again once reaped.
                task_id = await repo.dequeue_task(exclude=self._active.keys() | put_off)
                output = task_id and (await session.execute(
                    select(
                        Task.recording_id, Task.artifact_dir,
                        Task.options[PAUSE_WITHDRAWN_KEY].as_string().label("pause_withdrawn"),
                    ).where(Task.id == task_id)
                )).one_or_none()
                if task_id is not None:
                    asked = await self._asked_of(task_id)
                    if asked is None:
                        # Not known whether it may start. Before the commit,
                        # so it stays queued rather than read `running`.
                        await session.rollback()
                        break
                    canceled, paused = asked
                    # An old pause still up, or not looked for beside a
                    # cancel, has to go before the run may start (vts-3we4).
                    marked = bool(output and output.pause_withdrawn)
                    old_pause = marked and (canceled or paused)
                    if marked and not old_pause:
                        await repo.merge_task_options(task_id, {}, drop=(PAUSE_WITHDRAWN_KEY,))
                await session.commit()

            if task_id is None:
                break

            # Before the cancel check: a run whose delete was requested also
            # carries a cancel request, and must be deleted, not just
            # cancelled (vts-6ybt).
            if await self._delete_if_requested(task_id):
                await self._drop_cancel_request(task_id)
                continue

            if canceled:
                # Only a delete asks for a cancel, and its run is gone or marked
                # by then: this one is left over, from a delete that was refused.
                # Should another delete's go with it, `interrupt_deleted` sees to
                # the run. Remembered, as Redis may refuse to drop it: the run
                # would be interrupted for it and started again, over and over.
                self._log.info("dropping a cancel of %s that no delete stands behind", task_id)
                self._stale_cancels.add(task_id)
                await self._drop_cancel_request(task_id)
                paused = bool(await ask(self._bus.is_pause_requested(task_id)))

            if paused or old_pause:
                # Admitting a task whose pause is still pending starts a step
                # that the very next watch_cancels tick interrupts. Nothing
                # clears the flag on that path, so the task is re-queued and the
                # whole cycle repeats on every restart until the flag expires.
                #
                # Decided again under the run's lock, which a resume takes too:
                # one that came since this look has withdrawn the flag, and the
                # run is queued, to be admitted by the next turn of this loop.
                self._log.info("task %s has a pause pending before its start", task_id)
                await self._settle_let_go(task_id)
                if old_pause:
                    (put_off if task_id in unpaused else unpaused).add(task_id)
                continue

            # A cancel asked for since the look above stays: `watch_cancels`
            # sees to it.
            if output:
                self._outputs[task_id] = (output.recording_id, output.artifact_dir)
            self._active[task_id] = asyncio.create_task(
                self._processor.process_task(task_id)
            )
            admitted = True
            self._log.info("processing task %s", task_id)

        return admitted

    async def tick(self) -> bool:
        """One turn of the worker loop: admit, interrupt, reap, then settle
        what the rows say. A reap that freed a slot, or a sweep that queued a
        run, admits again at once: a run queued by its own coroutine (an edit
        applied at a step boundary, vts-6ybt) is taken in this turn, not after
        the loop's idle wait. Returns whether anything was admitted."""
        admitted = await self.admit()
        await self.watch_cancels()
        await self.interrupt_deleted()
        before = self.active_count
        await self.reap()
        await self.hold_active()
        swept = await self.settle_unheld()
        if self.active_count < before or swept:
            admitted = await self.admit() or admitted
        return admitted

    async def watch_cancels(self) -> None:
        """Interrupt any active task whose cancel or pause was requested.

        Pause used to be cooperative — the pipeline consulted `check_paused`
        between steps — which left a task generating a single large window
        deaf to the request for as long as that window took. Measured on
        production 2026-08-19: a task reported `paused` while the model kept
        the GPU for over an hour. A pause that does not free the GPU is not a
        pause, so it interrupts the same way a cancel does.

        The difference is what survives: a cancel discards the task, while a
        pause keeps every step already finished (steps guard themselves with
        `already_done`), losing only the window in flight.

        Interrupting is not the same as stopping, though. The long steps run
        their real work in a child process (yt-dlp, the diarization sidecar),
        and `atask.cancel()` unwinds only the coroutine awaiting it — the child
        keeps running, and keeps the hardware. Only the step itself can kill
        it, which it does by polling the pause flag from its progress callback.
        So a pause gets a grace window first: the deadline is recorded on the
        tick that notices the request, and the forced cancel fires on a later
        tick only if the task has not finished on its own by then. The window
        is a deadline rather than a sleep because this method runs inside the
        worker loop; blocking here would stall every other task.

        A cancel keeps interrupting immediately: the task is being discarded,
        so there is no cooperative shutdown worth waiting for.

        While Redis is away nothing is known, and nobody is interrupted. The
        step could not see the pause either, so its grace starts anew.
        """
        now = time.monotonic()
        for task_id, atask in list(self._active.items()):
            if task_id in self._cancel_sent:
                continue
            asked = await self._asked_of(task_id)
            if asked is None:
                self._requests_unknown = True
                self._pause_deadline = dict.fromkeys(
                    self._pause_deadline, time.monotonic() + _PAUSE_GRACE_S,
                )
                return
            canceled, paused = asked
            if canceled:
                self._log.info("cancel requested for running task %s", task_id)
                atask.cancel()
                self._cancel_sent.add(task_id)
                continue
            if not paused:
                # The flag is gone — the pause was withdrawn mid-window. Drop
                # the deadline so a later pause gets a full window of its own
                # rather than inheriting an already-expired one and being
                # enforced on the tick that sees it.
                self._pause_deadline.pop(task_id, None)
                continue
            deadline = self._pause_deadline.get(task_id)
            if deadline is None:
                self._log.info(
                    "pause requested for running task %s; giving it %.1fs to stop itself",
                    task_id,
                    _PAUSE_GRACE_S,
                )
                self._pause_deadline[task_id] = now + _PAUSE_GRACE_S
                continue
            if now < deadline:
                continue
            self._log.info(
                "pause grace expired for task %s; interrupting it", task_id
            )
            atask.cancel()
            self._cancel_sent.add(task_id)
        if self._requests_unknown and (
            self._refused_until is None or time.monotonic() >= self._refused_until
        ):
            await self._repeat_requests()

    async def interrupt_deleted(self) -> None:
        """Every `_DELETED_LOOK_S`: interrupt the active runs that are deleted,
        or marked for it, by what their rows say. The cancel that tells the
        pool may not have reached Redis: its answer to the API alone was late,
        or it is away."""
        now = time.monotonic()
        if now < self._next_deleted_look:
            return
        self._next_deleted_look = now + _DELETED_LOOK_S
        held = [
            task_id for task_id, atask in self._active.items()
            if not atask.done() and task_id not in self._cancel_sent
        ]
        if not held:
            return
        async with self._session_factory() as session:
            wanted = set(await session.scalars(
                select(Task.id).where(
                    Task.id.in_(held), Task.options["delete_requested"].as_string().is_(None),
                )
            ))
        for task_id in held:
            if task_id not in wanted:
                self._log.info("running task %s was deleted; interrupting it", task_id)
                self._active[task_id].cancel()
                self._cancel_sent.add(task_id)

    async def _repeat_requests(self) -> None:
        """Redis is back: request again what the rows say was asked of the
        active runs. A delete is committed although its cancel could not be
        requested, and a Redis that was restarted may have lost its flags.

        One that answers but refuses to write (its disk is full, it is a
        replica) must not end the loop and its other runs. The request is
        repeated until it is taken: nothing else tells a step at work of a
        pause."""
        refused = False
        async with self._session_factory() as session:
            for task_id, atask in list(self._active.items()):
                if atask.done() or task_id in self._cancel_sent:
                    continue
                # Under the run's lock, as a resume withdraws them: one in
                # between would leave a pause on a run that goes on.
                run = await Repo(session).lock_task(task_id)
                try:
                    if run is None or is_being_deleted(run):
                        await self._bus.request_cancel(task_id)
                    elif run.status == TaskStatus.paused:
                        await self._bus.request_pause(task_id)
                except OUTAGE_ERRORS as exc:
                    redis_outage.failed(exc)
                    return
                except ResponseError as exc:
                    # Said once, until all are taken.
                    if self._refused_until is None and not refused:
                        self._log.warning(
                            "Redis refuses the pause or cancel of %s; trying again every %g s: %s",
                            task_id, _REFUSED_PAUSE_S, exc,
                        )
                    refused = True
                await session.commit()
        self._requests_unknown = refused
        self._refused_until = time.monotonic() + _REFUSED_PAUSE_S if refused else None

    async def _drop_cancel_request(self, task_id: uuid.UUID) -> None:
        """Withdraw a cancel that is done with. Left up, it expires; so a Redis
        that refuses to write must not end the loop and its other runs."""
        try:
            await ask(self._bus.clear_cancel_request(task_id))
        except Exception:  # noqa: BLE001 - logged
            self._log.warning("could not withdraw the cancel of %s", task_id, exc_info=True)

    async def reap(self) -> None:
        """Collect finished coroutines, log outcomes, clear bookkeeping."""
        for task_id, atask in list(self._active.items()):
            if not atask.done():
                continue
            crash: Exception | None = None
            try:
                await atask
            except asyncio.CancelledError:
                self._log.info("task %s canceled", task_id)
            except Exception as exc:
                crash = exc
                self._log.exception("task %s crashed with unhandled exception", task_id)
            finally:
                # Left up while Redis is away, it expires; a resume and an edit
                # withdraw it too.
                await self._drop_cancel_request(task_id)
                self._active.pop(task_id, None)
                self._cancel_sent.discard(task_id)
                self._stale_cancels.discard(task_id)
                self._pause_deadline.pop(task_id, None)
                # Before the delete: a delete drops the edit and says so, a
                # forced pause applies it under the pause.
                await self._settle_pending_edit(task_id)
                if not await self._delete_if_requested(task_id):
                    await self._settle_let_go(task_id, crash=crash)
                await self._remove_files_if_deleted(task_id)

    async def _remove_files_if_deleted(self, task_id: uuid.UUID) -> None:
        """Remove what the reaped run wrote after its recording was deleted
        (`remove_files_of_deleted_run`). A failure is logged."""
        output = self._outputs.pop(task_id, None)
        if output is None:
            return
        try:
            async with self._session_factory() as session:
                removed = await remove_files_of_deleted_run(session, task_id, *output)
            if removed:
                self._log.info("removed files written by the deleted run %s", task_id)
        except Exception:
            self._log.exception("removing the files of the deleted run %s failed", task_id)

    async def _settle_let_go(
        self, task_id: uuid.UUID, *, crash: Exception | None = None,
    ) -> bool:
        """Make the row of a run no coroutine of this pool holds say so.
        Returns whether the run was queued. A failure is logged; the next
        sweep tries again.

        Still `running` or `waiting`, the run ended without an outcome of its
        own: its coroutine crashed (failed, with the error), a pause was
        withdrawn after the step had stopped for it, or it was never this
        pool's (a resume took a stale pause flag for a worker's) — queued, to
        be taken again. With the pause flag up it is paused as asked, unless
        the run says that this pause was withdrawn (PAUSE_WITHDRAWN_KEY): then
        only the flag goes. A flag on any other run has nobody left to honour
        it and is withdrawn. Under the run's lock, as a resume, a delete and
        an edit are.

        While Redis is away a paused run cannot be told from one to go on
        with: only a crash of the run's own is written then, and the rest is
        left to the sweep. So is a coroutine that ended for want of Redis.

        A shutdown does not come here (`cancel_all`): its runs stay `running`
        for the start-up requeue.
        """
        if isinstance(crash, OUTAGE_ERRORS):
            crash = None
        try:
            async with self._session_factory() as session:
                repo = Repo(session)
                run = await repo.lock_task(task_id)
                if run is None or is_being_deleted(run):
                    await session.commit()
                    return False
                flagged = await ask(self._bus.is_pause_requested(task_id))
                if flagged is None and crash is None:
                    await session.commit()
                    return False
                if run.status not in WORKER_HELD_STATUSES:
                    if flagged:
                        await ask(self._bus.clear_pause_request(task_id))
                    await session.commit()
                    return False
                announced, extra = AnnouncedRun.of(run), {}
                if crash is not None:
                    status = TaskStatus.failed
                    extra = {"error": str(crash), "failure_code": classify_failure_code(str(crash))}
                elif flagged and not (run.options or {}).get(PAUSE_WITHDRAWN_KEY):
                    status = TaskStatus.paused
                else:
                    status = TaskStatus.queued
                await repo.set_task_status(run, status, error_message=extra.get("error"))
                if flagged:
                    await ask(self._bus.clear_pause_request(task_id))
                await session.commit()
                self._log.info("run %s had no worker any more; it is %s", task_id, status.value)
                if status is TaskStatus.failed:
                    await self._restore_after_crash(session, run)
        except Exception:
            self._log.exception("settling the status of %s failed", task_id)
            return False
        await announce_status(
            self._bus, announced, status.value, action="settling a run", **extra,
        )
        return status is TaskStatus.queued

    async def _restore_after_crash(self, session: AsyncSession, run: Task) -> None:
        """A failed rerun shows its recording's previous version again. A
        failure is left to the worker's next start (recover_failed_reruns)."""
        try:
            await on_rerun_failed(
                session, run, settings=getattr(self._processor, "settings", None),
            )
        except Exception:
            self._log.exception("restoring the previous version after a crash failed")
            await session.rollback()

    async def hold_active(self) -> None:
        """Put a run this pool is on that reads `queued` back to `running`.

        The API queues a paused run once its pause flag is gone, which means
        the worker let go. Not when the flag was lost (Redis restarted): the
        step goes on, and as a queued run it would be edited or deleted under
        it. A run its own coroutine has just queued (an edit applied at a
        boundary) may be caught here in the moment before that coroutine ends;
        the reap queues it again then.
        """
        held = [task_id for task_id, atask in self._active.items() if not atask.done()]
        if not held:
            return
        async with self._session_factory() as session:
            repo = Repo(session)
            found = (await session.scalars(
                select(Task.id).where(Task.id.in_(held), Task.status == TaskStatus.queued)
                .order_by(Task.id)
            )).all()
            await session.commit()
            for task_id in found:
                run = await repo.lock_task(task_id)
                if (
                    run is None or run.status != TaskStatus.queued
                    or self._active[task_id].done()
                ):
                    await session.commit()
                    continue
                announced = AnnouncedRun.of(run)
                await repo.set_task_status(run, TaskStatus.running)
                await session.commit()
                self._log.info("run %s read queued while it is worked on", task_id)
                await announce_status(
                    self._bus, announced, TaskStatus.running.value, action="holding a run",
                )

    async def settle_unheld(self) -> bool:
        """Every `_UNHELD_SWEEP_S`: settle the runs that read as a worker's
        although this pool has none of them (`_settle_let_go`): running,
        waiting, or paused with the pause flag up. Only the pool makes a run
        active, and this runs in its loop, so what is not active now stays so
        meanwhile. One worker process serves the queue (`requeue_running_tasks`
        relies on that too). Returns whether a run was queued.
        """
        now = time.monotonic()
        if now < self._next_unheld_sweep:
            return False
        self._next_unheld_sweep = now + _UNHELD_SWEEP_S
        async with self._session_factory() as session:
            rows = (await session.execute(
                select(Task.id, Task.status)
                .where(
                    Task.status.in_((*WORKER_HELD_STATUSES, TaskStatus.paused)),
                    Task.id.notin_(list(self._active)),
                )
                .order_by(Task.created_at, Task.id)
            )).all()
        queued = False
        for task_id, status in rows:
            # One run must not take the worker loop down: log, skip, and the
            # next sweep settles it.
            try:
                # A paused run without the flag is simply paused; one whose
                # flag is not known, while Redis is away, waits.
                if status == TaskStatus.paused and not await ask(
                    self._bus.is_pause_requested(task_id)
                ):
                    continue
                if await self._delete_if_requested(task_id):
                    continue
                queued = await self._settle_let_go(task_id) or queued
            except Exception:
                self._log.exception("settling the unheld run %s failed; skipped until the next sweep", task_id)
        return queued

    async def _settle_pending_edit(self, task_id: uuid.UUID) -> None:
        """Settle the edit a dialog's Start left pending on a run the pool
        just let go of (`reprocess.settle_pending_edit`): dropped for a run
        being deleted, applied under a pause, left for the requeue of a run
        still `running` (a cancel at shutdown). A failure is logged."""
        settings = getattr(self._processor, "settings", None)
        try:
            async with self._session_factory() as session:
                # Unlocked and cheap: nearly every run has no edit pending.
                pending = await session.scalar(
                    select(Task.id).where(Task.id == task_id, Task.pending_edit.isnot(None))
                )
                if pending is None:
                    return
                outcome = await settle_pending_edit(
                    session, self._bus, task_id, settings=settings,
                )
            if outcome:
                self._log.info("pending edit of %s %s after the reap", task_id, outcome)
        except Exception:
            self._log.exception("settling the pending edit of %s failed", task_id)

    async def _delete_if_requested(self, task_id: uuid.UUID) -> bool:
        """Delete a rerun whose delete was requested while a worker held it.

        Called once the run is reaped, and on admission: the run is nobody's
        then, so restoring its recording's previous version races no step
        (vts-6ybt). Returns whether a delete was requested. A failure is
        logged; the start-up sweep finishes the delete.
        """
        try:
            async with self._session_factory() as session:
                # Unlocked and cheap: nearly every run has no mark.
                marked = await session.scalar(
                    select(Task.options["delete_requested"].as_string())
                    .where(Task.id == task_id)
                )
                if marked is None:
                    return False
                deleted = await finish_requested_delete(session, task_id)
            if deleted is not None:
                await announce_deleted(self._bus, [deleted])
                self._log.info("deleted rerun %s after its cancel", task_id)
        except Exception:
            self._log.exception("deleting rerun %s after its cancel failed", task_id)
            await self._fail_undeleted(task_id)
        return True

    async def _fail_undeleted(self, task_id: uuid.UUID) -> None:
        """A requested delete failed: the run must not hang as `running` (or
        start, on admission). It is set `failed` with its mark kept, so it is
        in Processing for the user to delete again, and the start-up sweep
        retries the delete. It is announced after the commit, so an open page
        stops saying the run is being deleted.

        Only a run the worker held or stopped is failed: one that completed
        before the cancel landed keeps its status (failing it would turn its
        recording incomplete), and so does one whose delete was withdrawn
        meanwhile. The row is locked, so the check and the write see the same
        status."""
        failed: AnnouncedRun | None = None
        try:
            async with self._session_factory() as session:
                repo = Repo(session)
                locked = await repo.lock_task(task_id)
                if (
                    locked is not None and is_being_deleted(locked)
                    and TaskStatus(locked.status) in _FAILABLE_UNDELETED
                ):
                    await repo.set_task_status_by_id(task_id, TaskStatus.failed)
                    failed = AnnouncedRun.of(locked)
                await session.commit()
        except Exception:
            self._log.exception("could not mark undeleted rerun %s failed", task_id)
            return
        if failed is not None:
            await announce_status(
                self._bus, failed, TaskStatus.failed.value, action="a failed delete",
            )

    async def cancel_all(self) -> None:
        """Cancel every active task and await it (teardown)."""
        for atask in list(self._active.values()):
            if not atask.done():
                atask.cancel()
        for atask in list(self._active.values()):
            with suppress(BaseException):
                await atask
        for task_id in list(self._outputs):
            await self._remove_files_if_deleted(task_id)
        self._active.clear()
        self._cancel_sent.clear()
        self._pause_deadline.clear()


async def worker_loop() -> None:
    settings = get_settings()
    redis = make_redis(settings.redis_url)
    bus = RedisBus(redis, settings)
    lanes = LaneManager(
        settings,
        on_change=lambda snap: _publish_lane_snapshot(redis, settings.redis_prefix, snap),
    )
    processor = TaskProcessor(
        session_factory=SessionLocal, redis=redis, settings=settings, lanes=lanes
    )
    log = logging.getLogger("vts.worker")
    notify_channel = f"{settings.redis_prefix}queue:notify"

    heartbeat = WorkerHeartbeat(redis, settings.redis_prefix)
    starting_task: asyncio.Task[None] | None = None
    pump_task: asyncio.Task[None] | None = None
    weights_task: asyncio.Task[None] | None = None
    upload_gc_task: asyncio.Task[None] | None = None
    session_gc_task: asyncio.Task[None] | None = None
    versions_gc_task: asyncio.Task[None] | None = None
    archives_task: asyncio.Task[None] | None = None
    delivery_task: asyncio.Task[None] | None = None
    pool = WorkerPool(
        session_factory=SessionLocal,
        bus=bus,
        processor=processor,
        max_active=settings.worker_max_active_tasks,
    )

    try:
        await heartbeat.take_over()
        # The recovery may take many minutes. Afterwards the loop beats itself,
        # so that a stuck one goes silent.
        starting_task = asyncio.create_task(heartbeat.starting())
        await recover_pending_tasks(log, bus=bus, settings=settings)
        # Before subscribing to the work queue: the requeued tasks have not been
        # picked up yet, so any job the sidecar still holds is the pre-restart
        # one and safe to cancel. Doing this after subscription could race a
        # re-attaching run that has already POSTed a fresh job under the same id.
        await reconcile_diarization_jobs(processor, log)

        # Without Redis the worker does not start: the recovery above needs it
        # too, and the restart repeats it. Once started, it outlives an outage.
        pubsub = redis.pubsub()
        await limited(pubsub.subscribe(notify_channel))
        wakeup = asyncio.Event()
        pump_task = asyncio.create_task(
            wake_on_message(redis, notify_channel, wakeup, pubsub=pubsub)
        )

        if settings.progress_weights_enabled:
            weights_task = asyncio.create_task(_step_weights_loop())

        if settings.upload_gc_enabled:
            upload_gc_task = asyncio.create_task(_upload_gc_loop())

        if settings.session_gc_enabled:
            session_gc_task = asyncio.create_task(_session_gc_loop())

        # Also with a retention of 0: the versions' working audio goes anyway.
        versions_gc_task = asyncio.create_task(_versions_gc_loop())

        archives_task = asyncio.create_task(_finish_archives())

        delivery_task = asyncio.create_task(
            delivery_loop(SessionLocal, settings, redis)
        )

        starting_task.cancel()
        # Not `await starting_task` with its CancelledError suppressed: that
        # would swallow a shutdown that arrives here.
        await asyncio.wait({starting_task})
        # The last one for the first turn, unless the task has just written it.
        await heartbeat.beat("starting", 0)

        while True:
            # Before the turn: what wakes the loop during it is not lost.
            wakeup.clear()
            admitted = await pool.tick()
            # After the turn: a worker that dies in its first one never ran.
            await heartbeat.beat("running", pool.active_count)
            if not admitted and pool.active_count == 0:
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(wakeup.wait(), timeout=_IDLE_WAIT_S)
            else:
                await asyncio.sleep(0.2)
    finally:
        await pool.cancel_all()
        if starting_task is not None:
            starting_task.cancel()
            with suppress(asyncio.CancelledError):
                await starting_task
        if pump_task is not None:
            pump_task.cancel()
            with suppress(BaseException):
                await pump_task
        if weights_task is not None:
            weights_task.cancel()
            with suppress(asyncio.CancelledError):
                await weights_task
        if upload_gc_task is not None:
            upload_gc_task.cancel()
            with suppress(asyncio.CancelledError):
                await upload_gc_task
        if session_gc_task is not None:
            session_gc_task.cancel()
            with suppress(asyncio.CancelledError):
                await session_gc_task
        # These two may be in the middle of deleting files, and end only when
        # that has: the row locks they hold must outlive it. A disk that does
        # not answer must not keep the rest from being closed, so they are
        # waited for last.
        file_tasks = [task for task in (versions_gc_task, archives_task) if task is not None]
        for file_task in file_tasks:
            file_task.cancel()
        if delivery_task is not None:
            delivery_task.cancel()
            with suppress(asyncio.CancelledError):
                await delivery_task
        await redis.aclose()
        for file_task in file_tasks:
            with suppress(asyncio.CancelledError):
                await file_task


async def _run_worker() -> None:
    """Run worker_loop until it finishes or a termination signal arrives.

    The worker is PID 1 in its container, and the kernel applies no default
    action to signals for PID 1 — without an explicit handler SIGTERM is simply
    dropped. That is why stopping the container used to wait out the whole
    timeout and end in SIGKILL, losing the teardown entirely (vts-9er).

    Cancelling the task is all that is needed: worker_loop's own `finally`
    already cancels the pool and every background loop and closes redis.
    """
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(worker_loop())
    log = logging.getLogger("vts.worker")
    installed: list[int] = []

    def _request_stop(signame: str) -> None:
        if not task.done():
            log.info("received %s, shutting down", signame)
            task.cancel()

    for signame in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, signame, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, _request_stop, signame)
        except NotImplementedError:
            # Not available on every platform; the container is Linux, so this
            # only guards exotic dev environments.
            continue
        installed.append(sig)

    try:
        await task
    except asyncio.CancelledError:
        # Expected: our own cancellation, not a failure.
        log.info("worker stopped")
    finally:
        # Production exits right after this, but the test suite keeps the loop
        # alive — a handler left behind would fire during an unrelated test.
        for sig in installed:
            loop.remove_signal_handler(sig)


def main() -> None:
    configure_logging()
    asyncio.run(_run_worker())


if __name__ == "__main__":
    main()
