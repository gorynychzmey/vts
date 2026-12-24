"""Child processes a run can take back (vts-efd0).

The pipeline runs ffmpeg and yt-dlp from worker threads. Cancelling the
coroutine that waits for such a thread stops neither the thread nor the child,
so whoever starts a child passes a `stop` event of its own: set, it ends that
child and no other. The thread that started a child is the only one that waits
for it and signals it. That keeps the signals safe: until the child is waited
for, its pid cannot belong to another process.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from contextlib import suppress

# How often a thread waiting for a child looks at `stop`.
STOP_POLL_S = 0.1
# How long a child told to stop has before SIGKILL, and then to be gone.
_KILL_GRACE_S = 2.0

logger = logging.getLogger(__name__)


class ProcessStopped(Exception):
    """The child was stopped through its `stop` event, or never started."""


def _signal_group(proc: subprocess.Popen[str], signum: int) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signum)


def _has_exited(proc: subprocess.Popen[str]) -> bool:
    """Whether the child has ended, without waiting for it: it stays a zombie
    and keeps its pid, and so its group's id."""
    try:
        return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    except ChildProcessError:
        return True


def kill_child(proc: subprocess.Popen[str]) -> None:
    """End a child started with `start_new_session=True` and whatever it
    started itself (yt-dlp's own ffmpeg): SIGTERM, then SIGKILL. Returns once
    it is gone. Only for the thread that started it; does nothing for a child
    that has been waited for."""
    if proc.returncode is not None:
        return
    _signal_group(proc, signal.SIGTERM)
    deadline = time.monotonic() + _KILL_GRACE_S
    while not _has_exited(proc) and time.monotonic() < deadline:
        time.sleep(0.01)
    # The child's own children too, which may outlive it.
    _signal_group(proc, signal.SIGKILL)
    try:
        proc.wait(timeout=_KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        # Stuck in uninterruptible I/O; blocking the thread would not help.
        logger.error("child process %s survived SIGKILL", proc.pid)


def run_child(
    command: list[str], *, stop: threading.Event | None = None,
) -> subprocess.CompletedProcess[str]:
    """`subprocess.run(command, capture_output=True, text=True)`, except that
    setting `stop` kills the child and raises ProcessStopped; set already, the
    child is not started. The child reads nothing: its stdin is empty."""
    if stop is not None and stop.is_set():
        raise ProcessStopped(command[0])
    proc = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        # ffmpeg prints a file's tags as they are, and old ones are not UTF-8.
        text=True, encoding="utf-8", errors="replace", start_new_session=True,
    )
    try:
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=None if stop is None else STOP_POLL_S)
                break
            except subprocess.TimeoutExpired:
                if stop is not None and stop.is_set():
                    raise ProcessStopped(command[0]) from None
    except BaseException:
        kill_child(proc)
        raise
    finally:
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)
