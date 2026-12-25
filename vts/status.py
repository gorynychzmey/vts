"""`python -m vts.status`: which part of the installation does not work
(vts-sf93.11).

Prints one JSON object. It never holds the text of an error, which can quote a
password, nor anything of the recordings.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Coroutine
from datetime import datetime, timezone
from typing import Any

# For all checks together. Each has its own limit, system_status.CHECK_TIMEOUT_S;
# this one holds when that one does not.
COMMAND_TIMEOUT_S = 15.0
# For the process, whatever it does: that limit is a timer of the event loop and
# covers neither the imports nor code that blocks the loop.
PROCESS_TIMEOUT_S = COMMAND_TIMEOUT_S + 2

# Whoever ends the process takes it before writing and never gives it back: the
# output is whole or there is none. Reentrant, for an error of the output itself.
_ending = threading.RLock()


def _end_late() -> None:
    _ending.acquire()
    try:
        # Not print: the main thread may hang while it holds sys.stderr.
        os.write(2, b"vts.status: TimeoutError\n")
    finally:
        os._exit(1)


if __name__ == "__main__":
    # Here and not in main(), for it to cover the imports below.
    _timer = threading.Timer(PROCESS_TIMEOUT_S, _end_late)
    _timer.daemon = True
    _timer.start()

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from vts import __version__
from vts.core.config import Settings, get_settings
from vts.services import system_status
from vts.services.redis_client import make_redis


async def _check_database(url: str) -> dict:
    began = time.monotonic()
    result: dict[str, Any] = {"state": "ok"}
    try:
        async with create_async_engine(url).connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - every failure is a result
        result = {"state": "down", "error": type(exc).__name__}
    return {**result, "ms": round((time.monotonic() - began) * 1000)}


async def _check_redis_and_worker(settings: Settings, now: datetime) -> tuple[dict, dict]:
    try:
        redis = make_redis(settings.redis_url)
    except Exception as exc:  # noqa: BLE001 - an address that cannot be read
        return {"state": "down", "ms": 0, "error": type(exc).__name__}, {"state": "unknown"}
    return await system_status.check_redis_and_worker(redis, settings.redis_prefix, now=now)


async def _read_runs(url: str, now: datetime) -> dict:
    async with AsyncSession(create_async_engine(url)) as session:
        # The process does not wait for a late query, and the server would go
        # on with it: frequent calls must not pile up on a slow database.
        limit_ms = round(system_status.CHECK_TIMEOUT_S * 1000)
        await session.execute(text(f"SET LOCAL statement_timeout = {limit_ms}"))
        return await system_status.read_runs(session, now=now)


async def _check_runs(url: str, now: datetime) -> tuple[dict | None, str | None]:
    """The runs, or the class of the error that kept them from being read."""
    try:
        return await _read_runs(url, now), None
    # Cancelled as well: without a word it would read as late, that is slow.
    except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001
        return None, type(exc).__name__


async def _limited(check: Coroutine[Any, Any, Any], late: Any) -> Any:
    """The result of `check`, or `late` when it takes longer than a check may.
    Does not wait for the cancelled check: its cleanup can hang as well."""
    task = asyncio.create_task(check)
    done, _ = await asyncio.wait({task}, timeout=system_status.CHECK_TIMEOUT_S)
    if done:
        return task.result()
    # Whatever it still raises is known already: it was late.
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    task.cancel()
    return late


async def collect(settings: Settings) -> dict:
    """The object the command prints. Leaves its connections open, idle: it is
    made for a process that ends afterwards, and closing them can hang."""
    now = datetime.now(timezone.utc)
    limit_ms = round(system_status.CHECK_TIMEOUT_S * 1000)
    down = {"state": "down", "ms": limit_ms, "error": "TimeoutError"}
    unknown = {"state": "unknown"}
    tasks = {
        "database": asyncio.create_task(
            _limited(_check_database(settings.database_url), down)
        ),
        "redis_and_worker": asyncio.create_task(
            _limited(_check_redis_and_worker(settings, now), (down, unknown))
        ),
        "runs": asyncio.create_task(
            _limited(_check_runs(settings.database_url, now), (None, "TimeoutError"))
        ),
    }
    probes = system_status.backend_probes(settings)
    for name, (url, headers) in probes.items():
        tasks[name] = asyncio.create_task(_limited(
            system_status.check_http(url, headers=headers),
            {"state": "slow", "ms": limit_ms},
        ))
    await asyncio.wait(tasks.values(), timeout=COMMAND_TIMEOUT_S)

    def outcome(name: str, otherwise: Any) -> Any:
        task = tasks[name]
        if not task.done():
            task.cancel()
            return otherwise
        # First: exception() of a cancelled task raises.
        return otherwise if task.cancelled() or task.exception() else task.result()

    database = outcome("database", unknown)
    redis, worker = outcome("redis_and_worker", (unknown, unknown))
    runs, runs_error = outcome("runs", (None, "TimeoutError"))
    if database["state"] != "ok":
        # The state of the database says it.
        runs, runs_error = None, None
    if runs is None:
        runs = {"queue": None, "runs": None, "failures": None}
    return {
        "schema": 1,
        "version": __version__,
        "at": now.isoformat(),
        "checks": {
            "database": database,
            "redis": redis,
            "worker": worker,
            **{name: outcome(name, unknown) for name in probes},
        },
        **runs,
        "runs_error": runs_error,
    }


class _WithoutText(logging.Formatter):
    """Where an error came from and its class. Neither the message nor the
    traceback: both can quote a password."""

    def format(self, record: logging.LogRecord) -> str:
        words = [record.levelname, record.name]
        if record.exc_info and record.exc_info[0]:
            words.append(record.exc_info[0].__name__)
        return " ".join(words)


def _quiet_libraries() -> None:
    """Only errors, on stderr and without their text."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(logging.ERROR)
    handler.setFormatter(_WithoutText())
    logging.basicConfig(handlers=[handler], force=True)
    logging.captureWarnings(True)
    # What fails while an object is thrown away; Python prints its traceback.
    sys.unraisablehook = lambda _: None


def main() -> None:
    _quiet_libraries()
    try:
        # Not asyncio.run: it waits for the threads of lookups that hang.
        report = asyncio.new_event_loop().run_until_complete(collect(get_settings()))
        output = json.dumps(report)
        _ending.acquire()
        print(output, flush=True)
    except BaseException as exc:  # noqa: BLE001 - a traceback can quote a password
        _ending.acquire()
        print(f"vts.status: {type(exc).__name__}", file=sys.stderr, flush=True)
        os._exit(1)
    # Those threads would keep the process alive.
    os._exit(0)


if __name__ == "__main__":
    main()
