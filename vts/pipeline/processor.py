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
from vts.services.redis_bus import RedisBus, task_status_data
from vts.services.recording_versions import VERSIONS_DIR
from vts.services.reprocess import (
    on_rerun_completed,
    on_rerun_failed,
    settle_state_after_failed_hook,
)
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
        | (nothing)             | `completed`    | yes, then deliveries are queued |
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

        Queuing deliveries is deliberately best-effort — it runs after the task
        is already `completed`, and its failure is logged without changing that.

        Before any of this, `_try_donor_clone` may satisfy the task outright
        from someone else's identical result.
        """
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

            try:
                for step_name in build_dag_steps(task_options):
                    # The reprocess dialog's turn, between steps (vts-6ybt):
                    # its pending edit, or a pause for its lock.
                    if await self._edit_boundary(session, repo, task, logger, idle_commit=True):
                        return
                    await self._ctx.check_paused(task.id)
                    await self._ctx.refresh_task(session, task)
                    if task.status == TaskStatus.canceled:
                        return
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
                await session.commit()
                await self.bus.publish_event(
                    user_id=str(task.user_id),
                    task_id=str(task.id),
                    event="task_status",
                    data=task_status_data(task.status.value, task.recording_id),
                )
                await self._ctx.send_push_safe(
                    session,
                    task.user_id,
                    {
                        "task_id": str(task.id),
                        "status": TaskStatus.completed.value,
                        "title": task.source_title or task.source_url,
                    },
                )
                try:
                    from vts.delivery.queue import enqueue_deliveries
                    from vts.db.models import utcnow as _utcnow
                    n = await enqueue_deliveries(
                        repo, task,
                        max_attempts=self.settings.delivery_max_attempts,
                        now=_utcnow())
                    if n:
                        await session.commit()
                        await self.redis.publish(
                            f"{self.settings.redis_prefix}delivery:notify", "1")
                except Exception:
                    logger.exception("delivery enqueue failed for task %s (task stays completed)", task.id)
                _task_wall_ms = round((time.monotonic() - _task_wall_t0) * 1000)
                _aggs = aggregate_task_metrics(emitter.all_events())
                emitter.emit({
                    "stage": "task.final",
                    "status": "ok",
                    "t_wall_ms": _task_wall_ms,
                    "aggregates": _aggs,
                })
                # RTF into the TASK log, not just the metrics stream: the task
                # log is what a person reads when asking "why did this take so
                # long", and the JSONL lives on the host where they cannot.
                # Whole-task numbers only — per-segment detail stays in metrics.
                _log_rtf(logger, _aggs)
            except TaskPaused:
                logger.info("task paused: %s", task.id)
                # The pause came after the dialog's Start (which withdrew any
                # earlier one): it wins, and the edit is applied under it.
                await self._settle_pending_edit_on_exit(
                    session, repo, task, logger, requeue=False,
                )
                await self.bus.clear_pause_request(task.id)
                await self._ctx.refresh_task(session, task)
                if task.status != TaskStatus.paused:
                    await repo.set_task_status(task, TaskStatus.paused)
                    await session.commit()
                await self.bus.publish_event(
                    user_id=str(task.user_id),
                    task_id=str(task.id),
                    event="task_status",
                    data=task_status_data(TaskStatus.paused.value, task.recording_id),
                )
            except TaskAwaitingInput as e:
                logger.info("task awaiting input: %s (step=%s)", task.id, e.step)
                # An edit pending as the label wait begins is applied first.
                # Starting at or before the waiting step, it runs that step
                # again, so the run is queued and the wait never begins: no
                # label the user gives is thrown away. Starting later, the
                # user labels voices under the new settings.
                if await self._edit_restarts_the_wait(session, repo, task, logger, e.step):
                    return
                await self._ctx.refresh_task(session, task)
                if task.status != TaskStatus.awaiting_input:
                    await repo.set_awaiting_input(task, e.step)
                    await session.commit()
                await self.bus.publish_event(
                    user_id=str(task.user_id),
                    task_id=str(task.id),
                    event="task_status",
                    data=task_status_data(
                        TaskStatus.awaiting_input.value, task.recording_id, awaiting_step=e.step,
                    ),
                )
            except _TaskGone:
                # Row deleted/canceled mid-flight by the API. The user already
                # discarded the task, so exit quietly — no failed event/push
                # (vts-d64). The session's aborted transaction is rolled back by
                # the `async with self.session_factory()` context on exit.
                logger.info("task %s deleted mid-flight; exiting quietly", task_id)
                await self.bus.clear_pause_request(task_id)
            except DiarizationCancelled:
                # Same as _TaskGone, but noticed from inside the step: only
                # diarization runs long enough to be worth interrupting rather
                # than waiting out. The user discarded it, so exit quietly.
                logger.info("task %s cancelled during diarization; exiting quietly", task_id)
                await self.bus.clear_pause_request(task_id)
            except DownloadCancelled:
                # As above, from the other long step. The download child has
                # already been killed by the progress callback that raised this.
                logger.info("task %s cancelled during download; exiting quietly", task_id)
                await self.bus.clear_pause_request(task_id)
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
                await self._settle_pending_edit_on_exit(
                    session, repo, task, logger, requeue=False,
                )
                await repo.set_task_status(task, TaskStatus.failed, error_message=raw_error)
                await session.commit()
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
                await self.bus.publish_event(
                    user_id=str(task.user_id),
                    task_id=str(task.id),
                    event="task_status",
                    data=task_status_data(
                        TaskStatus.failed.value, task.recording_id,
                        error=raw_error, failure_code=failure_code,
                    ),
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
          the pause flag up the edit is applied and the run stays paused (the
          Start withdrew any earlier pause's flag, so this one came after);
          a delete marks the run, and the edit is refused. A refused edit is
          dropped, logged and announced (`edit_refused`), and the run goes on
          as it was;
        - otherwise, a live edit lock on a running run pauses it for the
          dialog (`paused_for_edit`), which closing it unchanged undoes. A
          pause the user requested at the same time wins: the run pauses as
          the user's, and the dialog's close leaves it paused.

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
            TaskStatus.running, TaskStatus.waiting, TaskStatus.paused,
        ):
            user_pause = await self.bus.is_pause_requested(task.id)
            if not await self._apply_pending_edit(
                session, repo, task, logger, requeue=not user_pause,
            ):
                if not idle_commit:
                    # The completion goes on under the run's lock.
                    await repo.lock_task(task.id)
                return False
            if user_pause:
                await self._pause_for_user(session, repo, task, logger)
            return True
        until = locked.edit_lock_until
        if (
            status in (TaskStatus.running, TaskStatus.waiting)
            and until is not None
            and until > edit_lock.current_time()
        ):
            # Read before the commit, which may expire the row.
            run_id, owner_id, recording_id = locked.id, locked.user_id, locked.recording_id
            user_pause = await self.bus.is_pause_requested(run_id)
            locked.paused_for_edit = not user_pause
            await repo.set_task_status(locked, TaskStatus.paused)
            await session.commit()
            if user_pause:
                await self.bus.clear_pause_request(run_id)
            logger.info("paused between steps for the reprocess dialog")
            await self.bus.publish_event(
                user_id=str(owner_id),
                task_id=str(run_id),
                event="task_status",
                data=task_status_data(TaskStatus.paused.value, recording_id),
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
    ) -> bool:
        """Apply an edit pending as the label wait begins. Returns True when
        it queued the run instead (its start at or before the waiting step's
        stage)."""
        from vts.services.reprocess_stages import Stage, stage_of_step

        run_id = _row_id(task)
        await session.rollback()
        locked = await repo.lock_task(run_id)
        if locked is None:
            raise _TaskGone()
        edit = locked.pending_edit
        if not edit:
            await session.commit()
            return False
        try:
            requeue = Stage(edit["start_stage"]) <= stage_of_step(waiting_step)
        except (KeyError, ValueError, TypeError):
            requeue = False
        applied = await self._settle_pending_edit_on_exit(
            session, repo, task, logger, requeue=requeue,
        )
        return applied and requeue

    async def _apply_pending_edit(
        self,
        session: AsyncSession,
        repo: Repo,
        task: Any,
        logger: logging.Logger,
        *,
        requeue: bool,
    ) -> bool:
        """Apply the run's `pending_edit` (read under its lock). Returns
        whether it was applied; False when there is none, or it was refused
        (then dropped, logged and announced). Commits either way. Any other
        failure drops it too, and is raised."""
        from vts.services.reprocess import ReprocessRefused, apply_edit
        from vts.services.reprocess_stages import Stage

        locked = await repo.lock_task(task.id)
        if locked is None:
            raise _TaskGone()
        edit = locked.pending_edit
        if not edit:
            return False
        try:
            await apply_edit(
                session, self.bus, locked,
                options=dict(edit["options"]),
                start_stage=Stage(edit["start_stage"]),
                resend=bool(edit.get("resend", True)),
                settings=self.settings,
                requeue=requeue,
            )
        except ReprocessRefused as exc:
            await self._drop_pending_edit(session, repo, task, logger, refused=exc.reason)
            return False
        except Exception:
            # Not left to be applied again by a Retry of the failed run.
            await self._drop_pending_edit(session, repo, task, logger, refused=None)
            raise
        logger.info("applied the reprocess dialog's edit (requeue=%s)", requeue)
        return True

    async def _drop_pending_edit(
        self,
        session: AsyncSession,
        repo: Repo,
        task: Any,
        logger: logging.Logger,
        *,
        refused: str | None,
    ) -> None:
        """Clear the run's `pending_edit`, and commit. A refused one is
        logged and announced: the dialog that sent it was told 202, and its
        page must learn the edit did not happen (best-effort)."""
        run_id = _row_id(task)
        await session.rollback()
        locked = await repo.lock_task(run_id)
        if locked is None:
            return
        locked.pending_edit = None
        run_id, owner_id, recording_id = locked.id, locked.user_id, locked.recording_id
        status = TaskStatus(locked.status)
        await session.commit()
        if refused is None:
            return
        logger.warning("dropping the reprocess dialog's edit, refused: %s", refused)
        try:
            await self.bus.publish_event(
                user_id=str(owner_id),
                task_id=str(run_id),
                event="task_status",
                data=task_status_data(status.value, recording_id, edit_refused=refused),
            )
        except Exception:  # noqa: BLE001 - the event is a courtesy
            logger.warning("could not announce the refused edit", exc_info=True)

    async def _pause_for_user(
        self, session: AsyncSession, repo: Repo, task: Any, logger: logging.Logger,
    ) -> None:
        """The user's pause, honoured at a boundary after the edit applied."""
        locked = await repo.lock_task(task.id)
        if locked is None:
            raise _TaskGone()
        run_id, owner_id, recording_id = locked.id, locked.user_id, locked.recording_id
        locked.paused_for_edit = False
        if locked.status != TaskStatus.paused:
            await repo.set_task_status(locked, TaskStatus.paused)
        await session.commit()
        await self.bus.clear_pause_request(run_id)
        logger.info("task paused: %s", run_id)
        await self.bus.publish_event(
            user_id=str(owner_id),
            task_id=str(run_id),
            event="task_status",
            data=task_status_data(TaskStatus.paused.value, recording_id),
        )

    async def _settle_pending_edit_on_exit(
        self,
        session: AsyncSession,
        repo: Repo,
        task: Any,
        logger: logging.Logger,
        *,
        requeue: bool,
    ) -> bool:
        """The worker lets go of the run (a pause from inside a step, the
        label wait, a failure): a pending edit is applied now rather than
        left for a later pickup. Best-effort: a failure here drops the edit
        and is logged, so it never replaces the outcome being recorded.
        Returns whether the edit was applied."""
        run_id = _row_id(task)
        try:
            await session.rollback()
            if await repo.lock_task(run_id) is None:
                raise _TaskGone()
            return await self._apply_pending_edit(
                session, repo, task, logger, requeue=requeue,
            )
        except _TaskGone:
            raise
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
        # An edit pending when the pool interrupts the run is dropped, not
        # applied: a cancel discards the run, and a forced pause came after
        # the dialog's Start, so it wins. Applying it here would clear files
        # under a cancellation (vts-6ybt).
        await self._drop_pending_edit_quietly(session, task_id, logger)
        if not await self.bus.is_pause_requested(task_id):
            logger.info("task canceled: %s", task_id)
            return
        logger.info("task interrupted for pause: %s", task_id)
        await self.bus.clear_pause_request(task_id)
        await self._ctx.refresh_task(session, task)
        if task.status != TaskStatus.paused:
            await repo.set_task_status(task, TaskStatus.paused)
            await session.commit()
        await self.bus.publish_event(
            user_id=str(task.user_id),
            task_id=str(task.id),
            event="task_status",
            data=task_status_data(TaskStatus.paused.value, task.recording_id),
        )

    async def _drop_pending_edit_quietly(
        self, session, task_id: uuid.UUID, logger: logging.Logger,
    ) -> None:
        from sqlalchemy import update

        from vts.db.models import Task

        try:
            await session.rollback()
            await session.execute(
                update(Task)
                .where(Task.id == task_id, Task.pending_edit.isnot(None))
                .values(pending_edit=None, updated_at=Task.updated_at)
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        except Exception:  # noqa: BLE001 - must not displace the cancellation
            logger.warning("could not drop the pending edit of %s", task_id, exc_info=True)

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
        reprocess = isinstance(task.options, dict) and bool(task.options.get("base_version"))
        if self.settings.features_donor_clone and not reprocess:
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
            await self.bus.publish_event(
                user_id=str(task.user_id),
                task_id=str(task.id),
                event="task_status",
                data=task_status_data(TaskStatus.completed.value, task.recording_id),
            )
            return None
        except Exception as exc:
            clone_logger.warning(
                "donor clone failed (donor=%s), falling back to normal pipeline: %s",
                donor.id,
                exc,
            )
            # The clone writes through this session, so a mid-way failure
            # leaves it dirty; roll back before the pipeline runs on top of a
            # half-applied clone, then re-load the task the rollback expired.
            await session.rollback()
            return await repo.get_task_by_id(task_id)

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

        # CoW-copy the donor's artifacts to the task dir: not its versions
        # (earlier results of the donor's recording) nor the logs of its
        # reruns, which are the donor user's history, not this result.
        if donor_dir.exists():
            await run_in_thread(cow_copy_dir, donor_dir, task_dir, skip=_donor_history(donor_dir))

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
