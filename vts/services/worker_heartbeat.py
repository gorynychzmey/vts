"""The sign of life the worker leaves in Redis (vts-sf93.11)."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from vts import __version__
from vts.services.redis_outage import ask

logger = logging.getLogger(__name__)

# At most one write per this time, however often the loop turns.
HEARTBEAT_EVERY_S = 10.0
# A heartbeat older than this: the worker is gone or stuck.
WORKER_SILENT_S = 60


def heartbeat_key(prefix: str) -> str:
    return f"{prefix}worker:heartbeat"


def utc_time(value: Any) -> datetime | None:
    """An ISO 8601 time in UTC (without a zone it is taken as UTC), or None."""
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkerHeartbeat:
    """One for the worker's life: `started_at` is when it was made, or when the
    first of a chain of failed starts was (`take_over`). The key does not
    expire, so a reader can tell since when the worker is silent."""

    def __init__(
        self, redis: Any, prefix: str, *, clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._redis = redis
        self._key = heartbeat_key(prefix)
        self._clock = clock
        self._started_at = _now()
        self._tried_at: float | None = None
        self._phase: str | None = None
        self._error_logged = False

    async def take_over(self) -> None:
        """If the worker before this one died while it was starting, go on with
        its `started_at`: a worker that keeps crashing must not begin its time
        for starting anew each time. Never raises."""
        try:
            old = json.loads(await ask(self._redis.get(self._key)) or "{}")
            at, started = utc_time(old.get("at")), utc_time(old.get("started_at"))
            now = datetime.now(timezone.utc)
            if (
                old.get("phase") == "starting"
                and at and started and started <= now
                and 0 <= (now - at).total_seconds() <= WORKER_SILENT_S
            ):
                self._started_at = started.isoformat()
        except Exception:  # noqa: BLE001 - whatever it is, it is no such start
            pass

    async def beat(self, phase: str, active: int) -> None:
        """Write the heartbeat if it is due or the phase is new. Never raises
        an error of Redis: a failed write is tried again when the next is due."""
        now = self._clock()
        if (
            phase == self._phase
            and self._tried_at is not None
            and now - self._tried_at < HEARTBEAT_EVERY_S
        ):
            return
        self._phase, self._tried_at = phase, now
        value = json.dumps({
            "at": _now(),
            "started_at": self._started_at,
            "phase": phase,
            "version": __version__,
            "active": active,
        })
        try:
            await ask(self._redis.set(self._key, value))
        except Exception as exc:  # noqa: BLE001 - the worker matters more
            if not self._error_logged:
                self._error_logged = True
                logger.warning("the worker's heartbeat was not written: %s", type(exc).__name__)

    async def starting(self) -> None:
        """Beat `starting` until cancelled."""
        while True:
            await self.beat("starting", 0)
            await asyncio.sleep(HEARTBEAT_EVERY_S)
