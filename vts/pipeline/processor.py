from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import time
import uuid
import zoneinfo
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Callable
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vts.core.config import Settings
from vts.core.failures import classify_failure_code
from vts.db.models import Recording, StepStatus, TaskStatus
from vts.db.repo import Repo
from vts.services import task_status as _ts
from vts.pipeline.steps.base import StepState, run_in_thread
from vts.pipeline.steps.registry import resolve_step
from vts.pipeline.steps.diarization import DiarizationCancelled
from vts.pipeline.steps.media import DownloadCancelled
from vts.pipeline.types import build_dag_steps
from vts.worker.lanes import LaneManager
from vts.services.indexing import reindex_task
from vts.services.task_progress import selected_prompt_refs
from vts.services.redis_bus import AnnouncedRun, RedisBus, announce_status, task_status_data
from vts.services.redis_outage import ask
from vts.services.recording_state import was_started_from_a_version
from vts.services.recording_versions import VERSIONS_DIR
from vts.services.versions_retention import drop_versions_audio
from vts.services.reprocess import (
    PendingEdit,
    apply_pending_edit,
    on_rerun_completed,
    on_rerun_failed,
    settle_edit_files,
    settle_state_after_failed_hook,
)
from vts.services.reprocess_stages import stage_of_step
from vts.services.storage import cow_copy_dir, ensure_task_dirs, task_log_path
from vts.services.summarizer import LLMClient
from vts.services.transcription import WhisperBackend, create_whisper_backend
from vts.services.diarization import DiarizationBackend, create_diarization_backend
from vts.metrics import MetricsEmitter, aggregate_task_metrics


# How long the pause/cancel status write may hold the cancellation handler
# before it gives up. The write is two or three round trips to Postgres and
# Redis, so this is generous under any healthy condition; the budget exists so
# that a hung backend cannot make the handler unkillable.
#
# It is a wall-clock budget, not a count of absorbed cancels: the ordinary path
# delivers exactly ONE cancellation (watch_cancels guards itself with
# _cancel_sent), so a counter never ticks and a hung inner would park the
# handler on `await shield(inner)` forever. worker_loop's teardown awaits every
# active task without a timeout, so that hang becomes a shutdown that only
# SIGKILL ends — the regression vts-9er already paid for once.
_CANCEL_ABSORB_BUDGET_S = 5.0


def _donor_history(donor_dir: Path) -> frozenset[str]:
    """What a donor clone leaves behind: the donor's versions and the logs
    of its reruns (`logs/<run id>.log`; the first run logs to `task.log`)."""
    logs = donor_dir / "logs"
    rerun_logs = (
        {f"logs/{path.name}" for path in logs.glob("*.log") if path.name != "task.log"}
        if logs.is_dir() else set()
    )
    return frozenset({VERSIONS_DIR, *rerun_logs})


# Where a donor's files wait inside the task's directory until the clone is
# certain. The same file system, so moving them in is a rename.
_CLONE_ASIDE = ".donor-clone"


def _move_into(source: Path, target: Path) -> None:
    """Move everything in `source` into `target`, over files already there."""
    if not source.is_dir():
        return
    target.mkdir(parents=True, exist_ok=True)
    for child in list(source.iterdir()):
        dest = target / child.name
        if child.is_dir() and not child.is_symlink() and dest.is_dir():
            _move_into(child, dest)
        else:
            child.replace(dest)


def utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


class TaskPaused(Exception):
    """Raised when the processor detects a pause request mid-step."""


class TaskAwaitingInput(Exception):
    """Raised by a step that needs a human decision before the pipeline can continue.

    Unlike TaskPaused (a pause request from outside), this is the step itself
    declaring it cannot proceed without input — e.g. MatchSpeakersStep when a
    detected speaker doesn't auto-resolve against the registry.
    """

    def __init__(self, step: str) -> None:
        self.step = step
        super().__init__(step)


class _TaskGone(Exception):
    """The task row vanished mid-flight (deleted/canceled by the API).

    Distinct from a pipeline failure: the user already discarded the task, so
    the processor must exit quietly without publishing a `failed` event/push.
    """


def _log_rtf(logger: logging.Logger, aggregates: dict) -> None:
    """Write the RTF lines a person reads in the task log.

    Both transcription numbers go in because they answer different questions
    and can differ several-fold: `work` measures the model (comparable across
    tasks and backends), `wall` is what the user waited for. Printing one alone
    invites the wrong conclusion — on production the same task read 0.058 and
    0.028 depending on which was chosen.

    Silent when a stage did not run: a task without diarization must not get a
    line claiming an RTF of nothing.
    """
    audio = aggregates.get("transcribe_audio_s")
    work = aggregates.get("transcribe_rtf_work")
    wall = aggregates.get("transcribe_rtf_wall")
    if audio and work is not None and wall is not None:
        # Not guarded for None: work_over_wall is None only when the step's
        # wall time is 0, and then `wall` is None too and this branch is not
        # reached. The guard that used to be here could only ever print 0.00.
        ratio = aggregates["transcribe_work_over_wall"]
        logger.info(
            "transcription RTF %.3f (wall %.3f, work/wall %.2f) over %.0fs of audio "
            "— %.1fx faster than real time",
            work, wall, ratio, audio,
            (1.0 / wall) if wall > 0 else 0.0,
        )
    di_audio = aggregates.get("diarize_audio_s")
    di_rtf = aggregates.get("diarize_rtf")
    if di_audio and di_rtf is not None:
        logger.info(
            "diarization RTF %.3f over %.0fs of audio — %.1fx faster than real time",
            di_rtf, di_audio, (1.0 / di_rtf) if di_rtf > 0 else 0.0,
        )


def _row_id(task: Any) -> uuid.UUID:
    """The run's id without loading anything: after a rollback the row is
    expired, and reading `task.id` would load it outside the async context."""
    from sqlalchemy import inspect

    return inspect(task).identity[0]


class TaskProcessor:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        redis: Redis,
        settings: Settings,
        lanes: LaneManager | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.redis = redis
        self.settings = settings
        self.bus = RedisBus(redis, settings)
        self.lanes = lanes or LaneManager(settings)
        self.whisper: WhisperBackend = create_whisper_backend(settings.whisper_url, settings.whisper_backend)
        self.diarization: DiarizationBackend = create_diarization_backend(
            settings.diarization_url, settings.diarization_backend
        )
        self._task_metrics: dict[str, MetricsEmitter] = {}
        self._task_n_ctx: dict[str, int] = {}
        self._llm = LLMClient(url=settings.llm_url, api_key=settings.llm_api_key)
        from vts.pipeline.context import PipelineContext
        self._ctx = PipelineContext(self)

    async def process_task(self, task_id: uuid.UUID) -> None:
        """Run one task to a terminal state.

        The body is a step loop wrapped in a table of outcomes; the `except`
        clauses are the interesting part, not incidental error handling:

        | raised                | task ends as   | event + push |
        |-----------------------|----------------|--------------|
        | (nothing)             | `completed`, its deliveries queued | yes |
        | `TaskPaused`          | `paused`       | yes |
        | `TaskAwaitingInput`   | `awaiting_input` | yes |
        | `_TaskGone`           | row is gone    | **no** |
        | `DiarizationCancelled`| row is gone    | **no** |
        | `DownloadCancelled`   | row is gone    | **no** |
        | any other `Exception` | `failed`       | yes, with the failure code |

        The three silent outcomes are one case seen from three places: the
        user discarded the task, so announcing a failure would be noise about
        something they already know (vts-d64). The two `*Cancelled` variants
        exist because download and diarization run long enough to be worth
        interrupting rather than waiting out.

        Deliveries are queued in the transaction that completes the task: a
        completed run is never taken up again, so one queued afterwards is lost
        to whatever stops the worker in between (vts-1dhr). In a savepoint, so
        a failure to queue is logged and the task still completes.

        Before any of this, `_try_donor_clone` may satisfy the task outright
        from someone else's identical result.
        """
        completed_recording: uuid.UUID | None = None
        async with self.session_factory() as session:
            repo = Repo(session)
            task = await repo.get_task_by_id(task_id)
            if task is None:
                return
            if _ts.is_skippable_on_start(task.status):
                return
            task_options = self._task_options(task.options)

            task = await self._try_donor_clone(session, repo, task, task_id)
            if task is None:
                return

            # The steps write the recording's segments, so the run needs one.
            # Every task gets it at creation; a legacy task older than that
            # link is given it here rather than writing rows nothing reads.
            if task.recording_id is None:
                await repo.upsert_recording_for_task(task)
            await repo.set_task_status(task, TaskStatus.running)
            await session.commit()
            await self.bus.publish_event(
                user_id=str(task.user_id),
                task_id=str(task.id),
                event="task_status",
                data=task_status_data(task.status.value, task.recording_id),
            )

            task_root = Path(task.artifact_dir)
            dirs = ensure_task_dirs(task_root)
            logger = self._task_logger(
                task_id=task.id,
                log_path=task_log_path(dirs["logs"], task.id, task_options),
            )

            run_id = str(uuid.uuid4())
            jsonl_path = (
                self.settings.metrics_jsonl_path
                if self.settings.metrics_enabled
                else None
            )
            emitter = MetricsEmitter(
                task_id=str(task.id),
                run_id=run_id,
                jsonl_path=jsonl_path,
                enabled=self.settings.metrics_enabled,
            )
            self._task_metrics[str(task.id)] = emitter
            _task_wall_t0 = time.monotonic()
            deliveries = 0

            try:
                # The run's own files first, should an edit have left others.
                # A run that cannot have them back fails here.
                locked = await repo.lock_task(task.id)
                if locked is None:
                    raise _TaskGone()
                await settle_edit_files(session, locked)
                await session.commit()
                for step_name in build_dag_steps(task_options):
                    # The reprocess dialog's turn, between steps (vts-6ybt):
                    # its pending edit, or a pause for its lock.
                    if await self._edit_boundary(session, repo, task, logger, idle_commit=True):
                        return
                    await self._ctx.check_paused(task.id)
                    await self._ctx.refresh_task(session, task)
                    if task.status == TaskStatus.canceled:
                        return
                    if task.status == TaskStatus.paused:
                        # The row says it as well, should Redis not be able to.
                        raise TaskPaused()
                    await self._run_step(
                        session,
                        repo,
                        task.id,
                        str(task.user_id),
                        step_name,
                        dirs,
                        logger,
                        task_options,
                        recording_id=task.recording_id,
                    )
                    await self._ctx.refresh_task(session, task)
                    await asyncio.sleep(self.settings.services_database_write_throttle_ms / 1000.0)
                # The lasting record of this run (vts-8w1r). Written here, while
                # the media is still on disk and task.options still carries the
                # detected language, because both are gone once the task is
                # archived — that is why duration and language are columns.
                #
                # A failure here must not fail a task that has already produced
                # its transcript: the recording is derived, and the next run (or
                # the backfill) can create it.
                # The run's row first, then the recording's: the order every
                # rerun hook and delete takes, so they wait for each other
                # rather than deadlock (vts-6ybt).
                await repo.lock_task(task.id)
                # The boundary after the last step, on the row the completion
                # holds: an edit stored while the last step ran is applied,
                # not completed over (vts-6ybt).
                if await self._edit_boundary(session, repo, task, logger, idle_commit=False):
                    return
                try:
                    await repo.upsert_recording_for_task(task)
                except Exception:
                    logger.exception("failed to record task %s in the library", task.id)
                # A finished rerun changed the results: the recording is New
                # again (vts-6ybt). In the same commit as the status.
                await on_rerun_completed(session, task)
                await repo.set_task_status(task, TaskStatus.completed)
                deliveries = await self._enqueue_deliveries(session, repo, task, logger)
                await session.commit()
                completed_recording = task.recording_id
                await self._after_completion(
                    session, task, logger, emitter,
                    started_at=_task_wall_t0, deliveries=deliveries,
                )
            except TaskPaused:
                logger.info("task paused: %s", task_id)
                # A pause with an edit pending came after the dialog's Start
                # (Start is refused while a pause is pending): it wins, and
                # the edit is applied under it.
                if await self._settle_pending_edit_on_exit(
                    session, repo, task, logger, requeue=False,
                ) is None or not await self._let_go_paused(session, repo, task_id, logger):
                    logger.info("task %s deleted mid-flight; exiting quietly", task_id)
                    await self._drop_pause_request(task_id, logger)
            except TaskAwaitingInput as e:
                logger.info("task awaiting input: %s (step=%s)", task.id, e.step)
                # An edit pending as the label wait begins is applied first.
                # Starting at or before the waiting step, it runs that step
                # again, so the run is queued and the wait never begins: no
                # label the user gives is thrown away. Starting later, the
                # user labels voices under the new settings.
                restarted = await self._edit_restarts_the_wait(
                    session, repo, task, logger, e.step,
                )
                if restarted is None:
                    logger.info("task %s deleted mid-flight; exiting quietly", task_id)
                    return
                if restarted:
                    # The run goes on from the edit, so a pause is not moot.
                    if task.status == TaskStatus.paused:
                        await self._let_go_paused(session, repo, task_id, logger)
                    return
                await self._ctx.refresh_task(session, task)
                if task.status != TaskStatus.awaiting_input:
                    await repo.set_awaiting_input(task, e.step)
                    await session.commit()
                # A pause asked for during the step is moot: the run waits for
                # the user anyway. Left up, it would refuse the dialog's Start.
                await self._drop_pause_request(task_id, logger)
                await announce_status(
                    self.bus, AnnouncedRun.of(task), TaskStatus.awaiting_input.value,
                    action="waiting for input", awaiting_step=e.step,
                )
            except _TaskGone:
                # Row deleted/canceled mid-flight by the API. The user already
                # discarded the task, so exit quietly — no failed event/push
                # (vts-d64). The session's aborted transaction is rolled back by
                # the `async with self.session_factory()` context on exit.
                logger.info("task %s deleted mid-flight; exiting quietly", task_id)
                await self._drop_pause_request(task_id, logger)
            except DiarizationCancelled:
                # Same as _TaskGone, but noticed from inside the step: only
                # diarization runs long enough to be worth interrupting rather
                # than waiting out. The user discarded it, so exit quietly.
                logger.info("task %s cancelled during diarization; exiting quietly", task_id)
                await self._drop_pause_request(task_id, logger)
            except DownloadCancelled:
                # As above, from the other long step. The download child has
                # already been killed by the progress callback that raised this.
                logger.info("task %s cancelled during download; exiting quietly", task_id)
                await self._drop_pause_request(task_id, logger)
            except asyncio.CancelledError:
                # The worker pool interrupted us (WorkerPool.watch_cancels).
                # A pause interrupts the same way a cancel does, so the flag
                # is what distinguishes them: without this branch the task
                # would keep its `running` status forever, since
                # CancelledError derives from BaseException and reaches
                # neither the TaskPaused handler above nor the catch-all
                # below.
                #
                # Everything here is best-effort bookkeeping, and the re-raise
                # is not: this handler runs while a CancelledError is already
                # in flight, so letting any of it escape would REPLACE that
                # cancellation with a different exception. The handlers above
                # have already run, so nothing would catch the replacement and
                # the row would keep `running` forever — a status that is in
                # neither RESUMABLE_STATUSES nor SKIPPABLE_ON_START_STATUSES,
                # i.e. dead until the worker restarts. The realistic trigger is
                # a user who pauses a task and immediately deletes it:
                # refresh_task then raises _TaskGone by contract. So the body
                # is swallowed-and-logged, and `raise` runs unconditionally.
                try:
                    await self._handle_cancellation(
                        session, repo, task, task_id, logger
                    )
                except Exception:  # noqa: BLE001 - must not displace the cancellation
                    logger.exception(
                        "cancellation bookkeeping failed for task %s", task_id
                    )
                raise
            except Exception as exc:
                logger.exception("pipeline failed: %s", exc)
                raw_error = str(exc)
                failure_code = classify_failure_code(raw_error)
                # An edit pending as the run fails is applied, and the run
                # stays failed with the new settings: Retry runs them.
                if await self._settle_pending_edit_on_exit(
                    session, repo, task, logger, requeue=False,
                ) is None:
                    logger.info("task %s deleted mid-flight; exiting quietly", task_id)
                    return
                # The error may be the answer to the completing commit getting
                # lost on the way: the run is completed then, its deliveries
                # are queued, and Retry would send them twice (vts-2la1).
                locked = await repo.lock_task(task_id)
                if locked is None:
                    await session.rollback()
                    logger.info("task %s deleted mid-flight; exiting quietly", task_id)
                    await self._drop_pause_request(task_id, logger)
                    return
                task = locked
                if task.status == TaskStatus.completed:
                    await session.commit()
                    logger.warning("task %s had completed all the same", task_id)
                    recording_id = task.recording_id
                    await self._after_completion(
                        session, task, logger, emitter,
                        started_at=_task_wall_t0, deliveries=deliveries,
                    )
                    await drop_versions_audio(self.session_factory, recording_id)
                    return
                await repo.set_task_status(task, TaskStatus.failed, error_message=raw_error)
                await session.commit()
                # A pause asked for during the failed step is moot; left up,
                # it would refuse the dialog's Start (vts-6ybt).
                await self._drop_pause_request(task_id, logger)
                # A failed rerun parks its results in a version and shows the
                # recording's previous version again (vts-6ybt), before anyone
                # is told: a page that reloads on the event must read the
                # restored content. A failure here leaves the restore to the
                # worker's next start (recover_failed_reruns).
                try:
                    await on_rerun_failed(session, task, settings=self.settings)
                except Exception:
                    logger.exception(
                        "restoring the previous version after rerun %s failed", task_id
                    )
                    # The rollback expires the task, which the event below reads.
                    await session.rollback()
                    await session.refresh(task)
                    try:
                        await settle_state_after_failed_hook(session, task.id)
                    except Exception:
                        logger.exception("settling the state of %s's recording", task_id)
                        await session.rollback()
                    await session.refresh(task)
                # Best-effort: without Redis the push below still tells the user.
                await announce_status(
                    self.bus, AnnouncedRun.of(task), TaskStatus.failed.value,
                    action="failing", error=raw_error, failure_code=failure_code,
                )
                await self._ctx.send_push_safe(
                    session,
                    task.user_id,
                    {
                        "task_id": str(task.id),
                        "status": TaskStatus.failed.value,
                        "title": task.source_title or task.source_url,
                        "error": raw_error,
                        "failure_code": failure_code,
                    },
                )
                _task_wall_ms = round((time.monotonic() - _task_wall_t0) * 1000)
                emitter.emit({
                    "stage": "task.final",
                    "status": "error",
                    "t_wall_ms": _task_wall_ms,
                })
            finally:
                # Use the local task_id, not task.id: after a mid-flight delete
                # the ORM object is expired and attribute access would trigger a
                # lazy DB load off the event loop (MissingGreenlet) — vts-d64.
                self._task_metrics.pop(str(task_id), None)
                self._task_n_ctx.pop(str(task_id), None)
                # Release the per-task log file: the logger itself lives on in
                # logging's manager, so the fd would leak for the life of the
                # worker otherwise (vts-e5l).
                self._close_task_logger(task_id)
        # Outside everything above: the run is completed, announced and its
        # deliveries queued, whatever becomes of this (vts-wzoc).
        if completed_recording is not None:
            await drop_versions_audio(self.session_factory, completed_recording)

    async def _edit_boundary(
        self,
        session: AsyncSession,
        repo: Repo,
        task: Any,
        logger: logging.Logger,
        *,
        idle_commit: bool,
    ) -> bool:
        """The reprocess dialog's turn at a step boundary (vts-6ybt). Returns
        whether the run left this worker, so the caller returns.

        Decided on the run's row read afresh under its lock, so a dialog
        acting at the same moment waits for the decision:

        - a `pending_edit` (the dialog's Start while a step ran) is applied
          (`apply_edit`), which queues the run: the worker picks it up again
          with the new settings. A user's command after the Start wins: with
          the pause flag up the edit is applied and the run stays paused
          (Start is refused while a pause is pending, so this one came
          after);
          a delete marks the run, and the edit is refused. A refused edit is
          dropped, logged and announced (`edit_refused`), and the run goes on
          as it was;
        - otherwise, a live edit lock on a running run pauses it for the
          dialog (`paused_for_edit`), which closing it unchanged undoes. A
          pause the user requested at the same time wins: the run pauses as
          the user's, and the dialog's close leaves it paused.

        While Redis is away the row alone decides, and nothing waits for it: a
        pause writes `paused` under the same lock as it raises its flag.

        `idle_commit` ends the transaction when nothing happens, so the row
        lock is not held into the next step (a lane wait would deadlock with
        `mark_waiting`); the completion passes False and keeps it.
        """
        from vts.services import edit_lock

        locked = await repo.lock_task(task.id)
        if locked is None:
            raise _TaskGone()
        status = TaskStatus(locked.status)
        if locked.pending_edit and status in (
            TaskStatus.queued, TaskStatus.running, TaskStatus.waiting, TaskStatus.paused,
        ):
            # The row is enough: Redis may be away, or have lost the flag.
            user_pause = status is TaskStatus.paused or bool(
                await ask(self.bus.is_pause_requested(task.id))
            )
            if not await self._apply_pending_edit(
                session, task, logger, requeue=not user_pause,
            ):
                if not idle_commit:
                    # The completion goes on under the run's lock.
                    await repo.lock_task(task.id)
                return False
            if user_pause and not await self._let_go_paused(session, repo, task.id, logger):
                raise _TaskGone()
            return True
        until = locked.edit_lock_until
        if (
            status in (TaskStatus.running, TaskStatus.waiting)
            and until is not None
            and until > edit_lock.current_time()
        ):
            # Read before the commit, which may expire the row.
            run_id, announced = locked.id, AnnouncedRun.of(locked)
            # Not known: the user's pause would have made the row `paused`.
            user_pause = bool(await ask(self.bus.is_pause_requested(run_id)))
            locked.paused_for_edit = not user_pause
            await repo.set_task_status(locked, TaskStatus.paused)
            await session.commit()
            if user_pause:
                await self._drop_pause_request(run_id, logger)
            logger.info("paused between steps for the reprocess dialog")
            await announce_status(
                self.bus, announced, TaskStatus.paused.value, action="pausing for an edit",
            )
            return True
        if idle_commit:
            await session.commit()
        return False

    async def _edit_restarts_the_wait(
        self,
        session: AsyncSession,
        repo: Repo,
        task: Any,
        logger: logging.Logger,
        waiting_step: str,
    ) -> bool | None:
        """Apply an edit pending as the label wait begins. Returns True when
        the run goes on from it instead (its start at or before the waiting
        step's stage): queued, or left `paused` when the user paused it
        (vts-vvjo). None when the run is gone. Decided on the edit and the
        status read under the same lock the apply holds."""
        decided: list[bool] = []

        def _requeue(edit: PendingEdit) -> bool:
            decided.append(edit.start_stage <= stage_of_step(waiting_step))
            return decided[-1] and task.status != TaskStatus.paused

        applied = await self._settle_pending_edit_on_exit(
            session, repo, task, logger, requeue=_requeue,
        )
        if applied is None:
            return None
        return bool(applied and decided and decided[-1])

    async def _apply_pending_edit(
        self,
        session: AsyncSession,
        task: Any,
        logger: logging.Logger,
        *,
        requeue: bool | Callable[[PendingEdit], bool],
    ) -> bool:
        """`reprocess.apply_pending_edit` for the run this worker holds.
        Returns whether the edit was applied; raises _TaskGone when the run
        is gone, and what kept the edit from being applied."""
        outcome = await apply_pending_edit(
            session, self.bus, _row_id(task), settings=self.settings, requeue=requeue,
        )
        if outcome == "gone":
            raise _TaskGone()
        if outcome == "applied":
            logger.info("applied the reprocess dialog's edit")
        return outcome == "applied"

    async def _after_completion(
        self, session: AsyncSession, task: Task, logger: logging.Logger,
        emitter: MetricsEmitter, *, started_at: float, deliveries: int,
    ) -> None:
        """What follows the commit that completed the run. No error leaves
        here: the caller would write `failed` over a completed run whose
        deliveries are queued, and Retry would send them twice (vts-1dhr)."""
        task_id = task.id
        # A pause asked for during the last step is moot. Left up, it would
        # interrupt what follows.
        await self._drop_pause_request(task_id, logger)
        try:
            await announce_status(
                self.bus, AnnouncedRun.of(task), TaskStatus.completed.value, action="completing",
            )
            if deliveries:
                await self._announce_deliveries(task, logger)
            await self._ctx.send_push_safe(
                session,
                task.user_id,
                {
                    "task_id": str(task_id),
                    "status": TaskStatus.completed.value,
                    "title": task.source_title or task.source_url,
                },
            )
            aggs = aggregate_task_metrics(emitter.all_events())
            emitter.emit({
                "stage": "task.final",
                "status": "ok",
                "t_wall_ms": round((time.monotonic() - started_at) * 1000),
                "aggregates": aggs,
            })
            # RTF into the TASK log, not just the metrics stream: the task
            # log is what a person reads when asking "why did this take so
            # long", and the JSONL lives on the host where they cannot.
            # Whole-task numbers only — per-segment detail stays in metrics.
            _log_rtf(logger, aggs)
        except Exception:
            logger.exception("after the completion of task %s (it stays completed)", task_id)

    async def _enqueue_deliveries(
        self, session: AsyncSession, repo: Repo, task: Task, logger: logging.Logger,
    ) -> int:
        """Queue the deliveries of a run that completes with the caller's
        commit. Returns how many; a failure is logged and undoes only this."""
        from vts.delivery.queue import enqueue_deliveries

        task_id = task.id
        # What the completion wrote so far must not go with the savepoint.
        await session.flush()
        try:
            async with session.begin_nested():
                return await enqueue_deliveries(
                    repo, task, max_attempts=self.settings.delivery_max_attempts, now=utcnow(),
                )
        except Exception:
            logger.exception("delivery enqueue failed for task %s (task still completes)", task_id)
            # The rollback expired the row; the caller reads it again.
            await session.refresh(task)
            return 0

    async def _announce_deliveries(self, task: Task, logger: logging.Logger) -> None:
        """Tell the page and wake the consumer, which polls without this too."""
        from vts.delivery.announce import announce_delivery

        try:
            await announce_delivery(self.bus, AnnouncedRun.of(task))
            await ask(self.redis.publish(f"{self.settings.redis_prefix}delivery:notify", "1"))
        except Exception:
            logger.exception("announcing the deliveries of task %s failed", task.id)

    async def _drop_pause_request(self, task_id: uuid.UUID, logger: logging.Logger) -> None:
        """Withdraw a pause that means nothing any more. For a run whose
        outcome is committed: an unreachable Redis is logged, and what follows
        (the restore after a failure, the announcement) goes on. The flag
        expires by itself, and a resume withdraws it again."""
        try:
            await ask(self.bus.clear_pause_request(task_id))
        except Exception:  # noqa: BLE001 - logged
            logger.warning("could not withdraw the pause of %s", task_id, exc_info=True)

    async def _let_go_paused(
        self, session: AsyncSession, repo: Repo, task_id: uuid.UUID, logger: logging.Logger,
    ) -> bool:
        """The worker lets go of the run because the user paused it: write
        `paused`, withdraw the flag, commit and announce. Returns False when
        the run is gone.

        One step under the run's lock, which a resume takes too, so a resume
        comes either before it or after it. Before: the resume found the flag
        up, withdrew it and wrote `running` (it takes the flag for a worker
        still on the run). This finds that and leaves the status alone; the
        pool queues the run once it has reaped it. After: the resume finds the
        flag down and queues the run itself (vts-6ybt).

        While Redis is away a flag left up is withdrawn by the pool's sweep,
        which also settles a run that does not read `paused`.

        A completed run stays completed: the pause came for a run that had
        nothing left to stop (vts-1dhr). It is announced again, because the
        interruption may have come before the first announcement."""
        locked = await repo.lock_task(task_id)
        if locked is None:
            await session.rollback()
            return False
        if locked.status == TaskStatus.completed:
            announced = AnnouncedRun.of(locked)
            await ask(self.bus.clear_pause_request(task_id))
            await session.commit()
            await announce_status(
                self.bus, announced, TaskStatus.completed.value, action="completing",
            )
            return True
        if locked.status != TaskStatus.paused and not await ask(
            self.bus.is_pause_requested(task_id)
        ):
            await session.commit()
            logger.info("the pause of %s was withdrawn, or is not known", task_id)
            return True
        announced = AnnouncedRun.of(locked)
        locked.paused_for_edit = False
        if locked.status != TaskStatus.paused:
            await repo.set_task_status(locked, TaskStatus.paused)
        await ask(self.bus.clear_pause_request(task_id))
        await session.commit()
        await announce_status(self.bus, announced, TaskStatus.paused.value, action="pausing")
        return True

    async def _settle_pending_edit_on_exit(
        self,
        session: AsyncSession,
        repo: Repo,
        task: Any,
        logger: logging.Logger,
        *,
        requeue: bool | Callable[[PendingEdit], bool],
    ) -> bool | None:
        """The worker lets go of the run (a pause from inside a step, the
        label wait, a failure): a pending edit is applied now rather than
        left for a later pickup. Best-effort: a failure here drops the edit
        and is logged, so it never replaces the outcome being recorded.
        Returns whether the edit was applied, None when the run is gone. The
        row lock is released either way."""
        try:
            await session.rollback()
            return await self._apply_pending_edit(session, task, logger, requeue=requeue)
        except _TaskGone:
            await session.rollback()
            return None
        except Exception:
            logger.exception("applying the reprocess dialog's edit as the run stopped")
            try:
                await session.rollback()
                # The caller goes on recording the outcome on this row.
                await session.refresh(task)
            except Exception:  # noqa: BLE001 - logged above
                pass
            return False

    async def _handle_cancellation(
        self,
        session,
        repo: Repo,
        task: Task,
        task_id: uuid.UUID,
        logger: logging.Logger,
    ) -> None:
        """Record the outcome of an interrupted task: paused, or plain canceled.

        Split out of the `except asyncio.CancelledError` handler so the whole
        body sits behind one `asyncio.shield`. Without the shield a SECOND
        cancellation lands on the first `await` here and the status write is
        lost, leaving the row `running` forever. That second cancel is not
        theoretical: `WorkerPool.watch_cancels` guards itself with
        `_cancel_sent`, but `cancel_all()` in the worker's teardown does not,
        so any SIGTERM (i.e. every deploy) fires cancel at every active task
        regardless of how many it has already had.

        `asyncio.shield` alone is not enough. It protects the inner task, but
        still raises CancelledError in the AWAITER — and since this handler is
        the last thing process_task runs, returning there abandons the inner
        task mid-write and the coroutine is garbage-collected before it
        commits. So the shield is retried in a loop: each repeat cancellation
        is absorbed and the same inner task re-awaited until it is genuinely
        done. The caller re-raises the original cancellation regardless, so
        this changes durability, not control flow.

        Bounded by TIME rather than by a count of absorbed cancels. The number
        of cancels is the wrong meter: the normal path sends exactly one, so a
        counter would never advance while `await shield(inner)` waited on an
        inner call that never returns — and the calls in there are network
        calls to Postgres and Redis, which is exactly what hangs when a backend
        goes away. A hang here propagates: `worker_loop` tears down through
        `cancel_all()`, which awaits every active task with no timeout of its
        own, so an unbounded handler turns SIGTERM into a wait for SIGKILL.
        Both the wait and the retries therefore share one deadline, after which
        the write is abandoned and the caller re-raises the cancellation.
        """
        inner = asyncio.ensure_future(
            self._record_cancellation(session, repo, task, task_id, logger)
        )
        deadline = time.monotonic() + _CANCEL_ABSORB_BUDGET_S
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(asyncio.shield(inner), timeout=remaining)
                return
            except asyncio.TimeoutError:
                break
            except asyncio.CancelledError:
                if inner.done():
                    # The cancellation was aimed at us, not at the write, and
                    # the write already landed. Let the caller re-raise.
                    return
                continue
        # Out of patience: stop absorbing, but do not leave the task dangling.
        inner.cancel()
        logger.warning(
            "gave up shielding the cancellation write for task %s", task_id
        )

    async def _record_cancellation(
        self,
        session,
        repo: Repo,
        task: Task,
        task_id: uuid.UUID,
        logger: logging.Logger,
    ) -> None:
        # An edit pending here is left alone: the pool settles it once it has
        # reaped the run (`reprocess.settle_pending_edit`), and a shutdown
        # (every deploy cancels every run) must not lose it (vts-6ybt).
        # Not known while Redis is away: the pool settles the run once it is.
        if not await ask(self.bus.is_pause_requested(task_id)):
            logger.info("task canceled: %s", task_id)
            return
        logger.info("task interrupted for pause: %s", task_id)
        # What the interrupted step had not committed goes with it.
        await session.rollback()
        if not await self._let_go_paused(session, repo, task_id, logger):
            await ask(self.bus.clear_pause_request(task_id))

    async def _try_donor_clone(
        self, session, repo: Repo, task: Task, task_id: uuid.UUID
    ) -> Task | None:
        """Satisfy the task from an existing identical result, if one exists.

        A fast path, never a failure mode: if anything here goes wrong the task
        falls through to the normal pipeline. Returns the task to keep
        processing, or None when the caller should stop — either because the
        clone succeeded (task is already `completed`) or because the row
        vanished while we rolled back.

        The returned task matters: after a failed clone the session is rolled
        back and the ORM object is re-loaded, so the caller must continue with
        the instance handed back rather than the one it passed in.
        """
        if task is None:
            return None
        clone_logger = logging.getLogger(f"vts.clone.{task.id}")
        donor = None
        # A later run of a recording continues it from a stage; another user's
        # result is not a version of it. A reprocess run is one even when the
        # recording's earlier runs were deleted.
        reprocess = was_started_from_a_version(task.options)
        # A run with an edit pending runs under other settings than the
        # donor's result was made with: its first boundary applies the edit.
        if self.settings.features_donor_clone and not reprocess and not task.pending_edit:
            try:
                if await repo.has_other_run(task):
                    return task
                donor = await repo.find_completed_donor(
                    source_url=task.source_url,
                    options=task.options,
                    exclude_user_id=task.user_id,
                )
            except Exception as exc:
                clone_logger.warning(
                    "donor lookup failed, falling back to normal pipeline: %s", exc
                )
        if donor is None:
            return task

        try:
            await self._clone_from_donor(session, repo, task, donor)
            await session.commit()
        except Exception as exc:
            clone_logger.warning("donor clone failed (donor=%s): %s", donor.id, exc)
            # The clone writes through this session, so a mid-way failure
            # leaves it dirty; roll back before the pipeline runs on top of a
            # half-applied clone, then re-load the task the rollback expired.
            await session.rollback()
            locked = await repo.lock_task(task_id)
            if locked is None or locked.status != TaskStatus.completed:
                return locked
            # Only the answer to the commit was lost (vts-2la1).
            await session.commit()
            task = locked
        try:
            await self.bus.publish_event(
                user_id=str(task.user_id),
                task_id=str(task.id),
                event="task_status",
                data=task_status_data(TaskStatus.completed.value, task.recording_id),
            )
        except Exception:  # noqa: BLE001 - the task is done all the same
            clone_logger.warning("could not announce the cloned task", exc_info=True)
        return None

    async def _run_step(
        self,
        session: AsyncSession,
        repo: Repo,
        task_id: uuid.UUID,
        user_id: str,
        step_name: str,
        dirs: dict[str, Path],
        logger: logging.Logger,
        task_options: dict[str, Any],
        *,
        recording_id: uuid.UUID | None = None,
    ) -> None:
        step = await repo.upsert_step(task_id, step_name)
        if not self._is_step_enabled(step_name, task_options):
            if step.status != StepStatus.skipped:
                await repo.set_step_status(step, StepStatus.skipped, message="Disabled by task options")
                await session.commit()
            await self.bus.publish_event(
                user_id=user_id,
                task_id=str(task_id),
                event="step",
                data={"name": step_name, "status": StepStatus.skipped.value},
            )
            return

        # Registry dispatch. Every step resolves to a Step object (media /
        # transcription / summarization registries + FinalizePromptStep). A
        # KeyError from resolve_step now signals a real bug (an unknown step name
        # reached the DAG) and is intentionally left to propagate.
        st = StepState(
            task_id=task_id,
            user_id=user_id,
            dirs=dirs,
            logger=logger,
            task_options=task_options,
            recording_id=recording_id,
        )
        step_obj = resolve_step(step_name)

        if step.status == StepStatus.completed and await step_obj.already_done(
            self._ctx, st
        ):
            return
        lane = step_obj.lane

        # Download and ffmpeg steps run under a shared concurrency lane so the
        # same phase of different tasks does not saturate the network / CPU. The
        # step stays `pending` while queued (task-level `waiting` covers the UI);
        # it only turns `running` once the lane slot is granted.
        if lane is not None:
            lane_cm = self.lanes.slot(
                lane,
                task_id,
                on_wait=lambda: self._ctx.mark_waiting(task_id, user_id, lane),
                on_grant=lambda: self._ctx.mark_running(task_id, user_id),
            )
        else:
            lane_cm = contextlib.nullcontext()

        async with lane_cm:
            await repo.set_step_status(step, StepStatus.running)
            await session.commit()
            await self.bus.publish_event(
                user_id=user_id,
                task_id=str(task_id),
                event="step",
                data={"name": step_name, "status": StepStatus.running.value},
            )
            _step_t0 = time.monotonic()
            try:
                await step_obj.run(self._ctx, st)
                _step_wall_ms = round((time.monotonic() - _step_t0) * 1000)
                await repo.set_step_status(step, StepStatus.completed)
                await session.commit()
                await self.bus.publish_event(
                    user_id=user_id,
                    task_id=str(task_id),
                    event="step",
                    data={"name": step_name, "status": StepStatus.completed.value},
                )
                _em = self._ctx.get_emitter(task_id)
                if _em:
                    _em.emit({"stage": step_name, "status": "ok", "t_wall_ms": _step_wall_ms})
            except TaskAwaitingInput:
                # Asymmetry fix (vts-80i): unlike TaskPaused (raised BETWEEN
                # steps, in check_paused), TaskAwaitingInput is raised FROM
                # INSIDE a step's run() — the step itself declaring it did its
                # job and now needs a human decision. It must NOT be treated
                # like a step failure: the step (e.g. MatchSpeakersStep)
                # already wrote its output (speaker_matches.json) and made a
                # valid pause decision, so mark it completed, exactly like the
                # success path above. This is what lets `already_done` (gated
                # on step.status == completed) short-circuit the step on
                # resume — otherwise a resumed task with any speaker left
                # intentionally anonymous would re-run match_speakers,
                # re-decide to pause, and loop into awaiting_input forever.
                _step_wall_ms = round((time.monotonic() - _step_t0) * 1000)
                await repo.set_step_status(step, StepStatus.completed)
                await session.commit()
                await self.bus.publish_event(
                    user_id=user_id,
                    task_id=str(task_id),
                    event="step",
                    data={"name": step_name, "status": StepStatus.completed.value},
                )
                _em = self._ctx.get_emitter(task_id)
                if _em:
                    _em.emit({"stage": step_name, "status": "ok", "t_wall_ms": _step_wall_ms})
                raise
            except TaskPaused:
                # Pause raised from INSIDE a step (download and diarization
                # poll for it, because both hold state in another process that
                # the worker pool's atask.cancel() cannot reach). Unlike
                # TaskAwaitingInput above, the step did NOT finish: it stopped
                # mid-work and produced no output. So it goes back to
                # `pending`, not `completed` and not `failed` — `failed` would
                # both misreport a user action as an error and record a
                # message the UI would show. `pending` is what a resumed task
                # needs to re-run it from the top.
                _step_wall_ms = round((time.monotonic() - _step_t0) * 1000)
                await repo.set_step_status(step, StepStatus.pending)
                await session.commit()
                await self.bus.publish_event(
                    user_id=user_id,
                    task_id=str(task_id),
                    event="step",
                    data={"name": step_name, "status": StepStatus.pending.value},
                )
                _em = self._ctx.get_emitter(task_id)
                if _em:
                    _em.emit({"stage": step_name, "status": "paused", "t_wall_ms": _step_wall_ms})
                raise
            except Exception as exc:
                _step_wall_ms = round((time.monotonic() - _step_t0) * 1000)
                await repo.set_step_status(step, StepStatus.failed, message=str(exc))
                await session.commit()
                await self.bus.publish_event(
                    user_id=user_id,
                    task_id=str(task_id),
                    event="step",
                    data={"name": step_name, "status": StepStatus.failed.value, "error": str(exc)},
                )
                _em = self._ctx.get_emitter(task_id)
                if _em:
                    _em.emit({"stage": step_name, "status": "error", "t_wall_ms": _step_wall_ms})
                raise

    def _task_options(self, raw_options: dict[str, Any] | None) -> dict[str, Any]:
        return dict(raw_options or {})

    async def _clone_from_donor(
        self,
        session: AsyncSession,
        repo: Repo,
        task: Any,
        donor: Any,
    ) -> None:
        """Clone a completed donor task into the current task (CoW file copy + DB metadata)."""
        logger = logging.getLogger(f"vts.clone.{task.id}")

        donor_dir = Path(donor.artifact_dir)
        task_dir = Path(task.artifact_dir)
        # The donor's content lives on its recording. Without one (or without
        # text on it) there is nothing to clone: raising sends the task down
        # the normal pipeline (vts-lzad).
        donor_recording = await repo.recording_for_task(donor.id)
        if donor_recording is None or not donor_recording.transcript_path:
            raise RuntimeError(f"donor {donor.id} has no recording with a transcript")
        # The recording holds the results of its current run only. Another
        # run of it may have replaced them with results made under other
        # options than the donor's, which are the ones that matched, or be
        # replacing them now (vts-6ybt). Checked on the recording's row held
        # in share mode until this clone commits: a start or a restore of
        # the donor's recording waits for the copy rather than moving files
        # under it.
        donor_recording = await session.scalar(
            select(Recording).where(Recording.id == donor_recording.id)
            .with_for_update(read=True).execution_options(populate_existing=True)
        )
        if donor_recording.source_task_id != donor.id:
            raise RuntimeError(f"donor {donor.id} is not its recording's current run")
        if await repo.unfinished_run_for_recording(
            donor_recording.user_id, donor_recording.id,
        ) is not None:
            raise RuntimeError(f"donor {donor.id}'s recording has a run under way")
        # Checked before anything is copied: a raise after the CoW copy would
        # leave the donor's files in this task's directory for the fallback
        # pipeline to run over (vts-6ybt).
        if donor.recording_id is None or task.recording_id is None:
            raise RuntimeError("donor clone needs both runs linked to a recording")

        logger.info(
            "cloning from donor task %s (user %s) -> task %s (user %s)",
            donor.id,
            donor.user_id,
            task.id,
            task.user_id,
        )

        # CoW-copy the donor's artifacts: not its versions (earlier results of
        # the donor's recording) nor the logs of its reruns, which are the
        # donor user's history, not this result. Into a directory aside first,
        # so a clone given up below leaves the task's own files alone.
        aside = task_dir / _CLONE_ASIDE
        try:
            await run_in_thread(shutil.rmtree, aside, True)
            if donor_dir.exists():
                await run_in_thread(cow_copy_dir, donor_dir, aside, skip=_donor_history(donor_dir))
            # The reprocess dialog's Start may have been accepted while the
            # copy ran: its settings are not the donor's. Read under the run's
            # lock, held until the clone commits as completed, so a later
            # Start waits and finds the run finished (vts-6ybt). Before any
            # write to the run's recording: the run's row comes first.
            locked = await repo.lock_task(task.id)
            if locked is None or locked.pending_edit:
                raise RuntimeError(f"run {task.id} was edited or deleted meanwhile")
            await run_in_thread(_move_into, aside, task_dir)
        finally:
            await run_in_thread(shutil.rmtree, aside, True)

        # Fix up paths that are stored as absolute strings pointing to donor dir
        def _remap(path_str: str | None) -> str | None:
            if path_str is None:
                return None
            try:
                rel = Path(path_str).relative_to(donor_dir)
                return str(task_dir / rel)
            except ValueError:
                return path_str

        # Keep a user-assigned name (rename while queued); only fill a blank one.
        task.source_title = task.source_title or donor.source_title

        redacted = task_dir / "outputs" / "redacted_transcript.txt"
        await repo.set_task_content(
            task,
            transcript_path=_remap(donor_recording.transcript_path),
            summary_path=_remap(donor_recording.summary_path),
            redacted_path=str(redacted) if redacted.exists() else None,
        )

        # Prompt results: only what this task asked for, and only files that
        # actually arrived. The donor's own selection may be wider (vts-lzad).
        requested = {
            (ref["source"], ref["id"]) for ref in selected_prompt_refs(task.options or {})
        }
        kept: list[dict] = []
        for entry in donor_recording.prompt_results or []:
            if (entry.get("source"), entry.get("id")) not in requested:
                continue
            new_path = _remap(entry.get("path"))
            if new_path is None or not Path(new_path).exists():
                continue
            kept.append({**entry, "path": new_path})
        await repo.set_task_prompt_results(task, kept)

        # Copy steps (mark all as skipped / cloned)
        from vts.db.models import Step, StepStatus

        for donor_step in donor.steps:
            step = Step(
                task_id=task.id,
                name=donor_step.name,
                status=StepStatus.skipped,
                attempt=0,
                message="cloned from donor",
            )
            session.add(step)

        # Copy ASR segments: the donor recording's, onto this run's recording.
        await repo.clone_asr_segments(donor.recording_id, task.recording_id, task_id=task.id)

        # The recording's derived fields (title, duration from the cloned
        # segments, language). reindex_task would do
        # this too, but it returns early when embeddings are off (vts-lzad).
        await repo.upsert_recording_for_task(task)

        # Mark task as completed. Through the repo rather than by hand: this
        # used to set the same three fields inline and so missed the
        # awaiting_step cleanup that set_task_status does (vts-47w6).
        await repo.set_task_status(task, TaskStatus.completed)
        # Searchable like any finished recording; never raises.
        await reindex_task(session, task, self.settings)

    def _task_flag(self, options: dict[str, Any], key: str, *, default: bool) -> bool:
        value = options.get(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    def _is_step_enabled(self, step_name: str, task_options: dict[str, Any]) -> bool:
        transcript_enabled = self._task_flag(task_options, "transcript", default=True)
        if not transcript_enabled:
            return step_name == "download"
        # Finalize steps (summarize_final + finalize:*) only ever appear in the DAG
        # because build_dag_steps emitted them for a selected prompt, so they are
        # always enabled here.
        if step_name == "summarize_final" or step_name.startswith("finalize:"):
            return True
        # The summary head (map-reduce that prepares the shared `merged` input) runs
        # whenever ANY prompt is selected, and is skipped only when none are. The
        # selection is the source of truth — not the legacy `summary` flag.
        if step_name in {
            "prepare_llama_model",
            "prepare_summary_chunks",
            "summarize_windows",
            "pack_window_notes",
        }:
            return bool(selected_prompt_refs(task_options))
        return True

    def _task_logger(self, task_id: uuid.UUID, log_path: Path) -> logging.Logger:
        logger = logging.getLogger(f"task.{task_id}")
        logger.setLevel(logging.INFO)
        logger.propagate = True
        if not any(isinstance(handler, logging.FileHandler) and handler.baseFilename == str(log_path) for handler in logger.handlers):
            handler = logging.FileHandler(log_path, encoding="utf-8")
            fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
            if self.settings.timezone:
                tz = zoneinfo.ZoneInfo(self.settings.timezone)
                fmt.converter = lambda secs: datetime.fromtimestamp(secs, tz=tz).timetuple()
            handler.setFormatter(fmt)
            logger.addHandler(handler)
        return logger

    def _close_task_logger(self, task_id: uuid.UUID) -> None:
        """Detach and close the task's FileHandler.

        logging's manager keeps every named logger for the life of the process,
        so without this a long-lived worker accumulated one open fd per task
        until restart — and a deleted task's log kept its disk blocks, being
        unlinked but still open (vts-e5l).

        Safe to call for a task whose logger was never created, since
        process_task's finally block also runs when setup failed early.
        """
        logger = logging.Logger.manager.loggerDict.get(f"task.{task_id}")
        if not isinstance(logger, logging.Logger):
            return
        for handler in list(logger.handlers):
            if isinstance(handler, logging.FileHandler):
                logger.removeHandler(handler)
                handler.close()

    async def delete_task_artifacts(self, artifact_dir: str) -> None:
        await asyncio.to_thread(shutil.rmtree, artifact_dir, True)
