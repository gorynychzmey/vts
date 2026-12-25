"""What works and what does not in an installation (vts-sf93.11).

No result holds the text of an error, which can quote a password: only the
class of the exception or `HTTP <code>`."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from vts.db.models import Step, StepStatus, Task, TaskStatus
from vts.db.repo import Repo
from vts.services import task_status
from vts.services.worker_heartbeat import heartbeat_key

CHECK_TIMEOUT_S = 5.0
# A heartbeat older than this: the worker is gone or stuck.
WORKER_SILENT_S = 60
# For how long after its start a worker may still be recovering.
WORKER_STARTING_S = 1800
# The failures that are listed: not older than this, and no more than this.
FAILURES_SINCE = timedelta(days=7)
FAILURES_AT_MOST = 50


def _ms_since(began: float) -> int:
    return round((time.monotonic() - began) * 1000)


async def check_http(url: str, *, headers: dict[str, str] | None = None) -> dict:
    """One GET. The status line and headers are the answer; the body is not
    read. The client is set up as the real calls of the backends are, so that
    the check takes the same way, a proxy of the environment included."""
    began = time.monotonic()
    state, error = "ok", None
    try:
        # httpx limits each step by itself, so the outer limit holds for the
        # sum. A connection gets a shorter one, for httpx to tell it apart.
        limit = httpx.Timeout(CHECK_TIMEOUT_S, connect=CHECK_TIMEOUT_S * 0.8)
        async with asyncio.timeout(CHECK_TIMEOUT_S):
            async with httpx.AsyncClient(timeout=limit) as client:
                async with client.stream("GET", url, headers=headers) as response:
                    code = response.status_code
        # Another answer below 500 still shows a server at work. A refused key
        # does not: every real call would fail.
        if code >= 500 or code in (401, 403):
            state, error = "down", f"HTTP {code}"
    except httpx.ConnectTimeout as exc:
        state, error = "down", type(exc).__name__
    except (httpx.ReadTimeout, httpx.WriteTimeout, TimeoutError):
        state = "slow"
    except Exception as exc:  # noqa: BLE001 - every failure is a result
        state, error = "down", type(exc).__name__
    result: dict[str, Any] = {"state": state, "ms": _ms_since(began)}
    if error:
        result["error"] = error
    return result


def backend_probes(settings) -> dict[str, tuple[str, dict[str, str]]]:
    """For each backend a GET that costs nothing: its URL and headers."""
    key = settings.llm_api_key
    return {
        "asr": (settings.whisper_url.rstrip("/") + "/", {}),
        "diarization": (settings.diarization_url.rstrip("/") + "/health", {}),
        "llm": (
            settings.llm_url.rstrip("/") + "/models",
            {"Authorization": f"Bearer {key}"} if key else {},
        ),
    }


def _time(value: Any) -> datetime | None:
    """An ISO 8601 time in UTC (without a zone it is taken as UTC), or None."""
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _worker(value: bytes | str | None, *, now: datetime) -> dict:
    """The worker's state as its heartbeat tells it."""
    if value is None:
        beat: dict = {}
        state = "down"
        seen = started = None
    else:
        try:
            beat = json.loads(value)
        except ValueError:
            return {"state": "unknown"}
        if not isinstance(beat, dict):
            return {"state": "unknown"}
        seen, started = _time(beat.get("at")), _time(beat.get("started_at"))
        if seen is None:
            return {"state": "unknown"}
        if (now - seen).total_seconds() > WORKER_SILENT_S:
            state = "down"
        elif beat.get("phase") != "starting":
            state = "ok"
        elif started is None:
            state = "unknown"
        elif (now - started).total_seconds() > WORKER_STARTING_S:
            state = "down"
        else:
            state = "starting"
    return {
        "state": state,
        "last_seen": seen and seen.isoformat(),
        "started_at": started and started.isoformat(),
        "phase": beat.get("phase"),
        "version": beat.get("version"),
        "active": beat.get("active"),
    }


async def check_redis_and_worker(
    redis: Any, prefix: str, *, now: datetime,
) -> tuple[dict, dict]:
    """Both from one read of the heartbeat. Without an answer of Redis nothing
    is known about the worker."""
    began = time.monotonic()
    try:
        # Holds for the client's retries too.
        async with asyncio.timeout(CHECK_TIMEOUT_S):
            value = await redis.get(heartbeat_key(prefix))
    except Exception as exc:  # noqa: BLE001 - every failure is a result
        down = {"state": "down", "ms": _ms_since(began), "error": type(exc).__name__}
        return down, {"state": "unknown"}
    return {"state": "ok", "ms": _ms_since(began)}, _worker(value, now=now)


def _utc(value: datetime | None) -> str | None:
    return value and value.astimezone(timezone.utc).isoformat()


async def _queue(session: AsyncSession, *, now: datetime) -> dict:
    # A run the reprocess dialog holds is skipped by `Repo.dequeue_task`: it is
    # queued, but it does not wait. The dialog renews the lock without touching
    # updated_at.
    unlocked = or_(Task.edit_lock_until.is_(None), Task.edit_lock_until < now)
    rows = await session.execute(
        select(Task.status, func.count(), func.min(Task.updated_at).filter(unlocked))
        .where(Task.status.in_([TaskStatus.queued, *task_status.ACTIVE_STATUSES]))
        .group_by(Task.status)
    )
    queued, running, oldest = 0, 0, None
    for status, count, first in rows:
        if status == TaskStatus.queued:
            # Not created_at: a run that is queued again keeps it. Every change
            # to `queued` sets updated_at, and so does any later write to the
            # row, so the wait is never overstated.
            queued, oldest = count, first
        else:
            running += count
    return {"queued": queued, "running": running, "oldest_queued_at": _utc(oldest)}


async def _last_success(session: AsyncSession) -> datetime | None:
    # Failed runs and runs awaiting input can be archived too. An archived run
    # reached its end if the last step every run has is finished and no step was
    # left open or failed.
    last, left = aliased(Step), aliased(Step)
    finished_last_step = select(last.id).where(
        last.task_id == Task.id, last.name == "pack_window_notes",
        last.finished_at.is_not(None),
    ).exists()
    left_open = select(left.id).where(
        left.task_id == Task.id,
        left.status.in_([StepStatus.failed, StepStatus.running, StepStatus.pending]),
    ).exists()
    newest = select(func.max(Step.finished_at)).join(Task, Task.id == Step.task_id)
    # One subquery each: with an OR over both statuses the planner cannot turn
    # the two EXISTS into joins. A run cloned from another one has only skipped
    # steps without finished_at: it is no success here.
    return await session.scalar(select(func.greatest(
        newest.where(Task.status == TaskStatus.completed).scalar_subquery(),
        newest.where(
            Task.status == TaskStatus.archived, finished_last_step, ~left_open,
        ).scalar_subquery(),
    )))


async def _failed_runs(session: AsyncSession) -> list[tuple[datetime, uuid.UUID, uuid.UUID, str | None]]:
    """(time, run, recording, step) of every run that reads failed, newest
    first. A run without a recording stands for itself.

    A retried run that fails before the step that failed earlier is dated by the
    old step row. updated_at, used without a failed step, can move later."""
    step = (
        select(Step.name, Step.finished_at)
        .where(Step.task_id == Task.id, Step.status == StepStatus.failed)
        .order_by(Step.finished_at.desc().nulls_last(), Step.name)
        .limit(1)
        .lateral()
    )
    rows = await session.execute(
        select(
            func.coalesce(step.c.finished_at, Task.updated_at),
            Task.id,
            func.coalesce(Task.recording_id, Task.id),
            step.c.name,
        )
        .outerjoin(step, true())
        .where(Task.status == TaskStatus.failed)
    )
    return sorted((tuple(row) for row in rows), key=lambda row: row[:2], reverse=True)


async def _active_runs(session: AsyncSession) -> list[dict]:
    runs = (await session.execute(
        select(Task.id, Task.status, Task.summary_progress)
        .where(Task.status.in_(task_status.ACTIVE_STATUSES))
        .order_by(Task.created_at, Task.id)
    )).all()
    ids = [run.id for run in runs]
    steps: dict[uuid.UUID, list] = {task_id: [] for task_id in ids}
    for step in await session.execute(
        select(Step.task_id, Step.name, Step.status, Step.attempt, Step.started_at)
        .where(Step.task_id.in_(ids))
        .order_by(Step.name)
    ):
        steps[step.task_id].append(step)
    # The finished segments: every segment has its row before the first one is
    # transcribed, so the number of rows stands still.
    segments = await Repo(session).get_asr_progress_for_tasks(ids)

    answer = []
    for run in runs:
        current = next(
            (s for s in steps[run.id] if s.status == StepStatus.running), None,
        )
        state = json.dumps(
            [
                [[s.name, s.status.value, s.attempt] for s in steps[run.id]],
                segments.get(run.id, (0, 0))[0],
                run.summary_progress,
            ],
            sort_keys=True,
        )
        answer.append({
            "task": str(run.id),
            "status": run.status.value,
            "step": current and current.name,
            "step_started_at": current and _utc(current.started_at),
            "progress": hashlib.sha256(state.encode()).hexdigest()[:12],
        })
    return answer


async def read_runs(session: AsyncSession, *, now: datetime) -> dict:
    """The queue, the runs and the failures. Only ids, step names, times,
    counts and a hash: nothing that can hold content."""
    last_success = await _last_success(session)
    failed = await _failed_runs(session)
    since_success = {
        recording
        for at, _, recording, step in failed
        # A failed download is a wrong link, not a fault of the installation.
        if step != "download" and (last_success is None or at > last_success)
    }
    return {
        "queue": await _queue(session, now=now),
        "runs": {
            "last_success_at": _utc(last_success),
            "failed_since_success": len(since_success),
            "active": await _active_runs(session),
        },
        "failures": [
            {"task": str(task_id), "step": step, "at": _utc(at)}
            for at, task_id, _, step in failed
            if at >= now - FAILURES_SINCE
        ][:FAILURES_AT_MOST],
    }
