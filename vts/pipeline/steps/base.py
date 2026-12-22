from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

T = TypeVar("T")

if TYPE_CHECKING:
    from vts.pipeline.context import PipelineContext


def log_payload(logger: logging.Logger, prefix: str, payload: Any, max_chars: int = 4000) -> None:
    try:
        raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=True)
    except Exception:
        raw = str(payload)
    truncated = raw if len(raw) <= max_chars else raw[:max_chars] + "...<truncated>"
    logger.info("%s: %s", prefix, truncated)


async def run_in_thread(
    func: Callable[..., T], /, *args: Any, on_cancel: Callable[[], None] | None = None,
    **kwargs: Any,
) -> T:
    """`asyncio.to_thread`, except that a cancelled caller returns only once
    the thread has (vts-6ybt).

    The worker pool interrupts a run with `atask.cancel()`, and `to_thread`
    abandons only the await: the thread, and any child process it started,
    go on writing into the recording's directory after the run is reaped,
    when a requested delete may already have put the previous version back.
    On cancellation `on_cancel` is called (it asks the thread to stop at its
    next chance), the thread is waited for, and the cancellation goes on.
    """
    future = asyncio.ensure_future(asyncio.to_thread(func, *args, **kwargs))
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        if on_cancel is not None:
            on_cancel()
        while not future.done():
            try:
                await asyncio.wait({future})
            except asyncio.CancelledError:
                continue
        if not future.cancelled():
            # Retrieved, so a failure the cancel made moot is not reported as
            # "never retrieved".
            future.exception()
        raise


async def run_stoppable(func: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """`run_in_thread` for a function that takes a `stop` event (those that
    run ffmpeg): cancelling the caller sets it, which kills the child in hand,
    so the caller returns within moments (vts-efd0)."""
    stop = threading.Event()
    return await run_in_thread(func, *args, stop=stop, on_cancel=stop.set, **kwargs)


@dataclass
class StepState:
    task_id: uuid.UUID
    user_id: str
    dirs: dict[str, Path]
    logger: logging.Logger
    task_options: dict[str, Any]
    # The recording this run belongs to: the ASR segments are its, not the
    # run's (vts-6ybt). Resolved once per task, before the first step.
    recording_id: uuid.UUID | None = None


class Step(ABC):
    name: str
    lane: str | None = None

    @abstractmethod
    async def run(self, ctx: "PipelineContext", st: StepState) -> None: ...

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        return False
