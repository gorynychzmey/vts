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


def heartbeat_key(prefix: str) -> str:
    return f"{prefix}worker:heartbeat"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkerHeartbeat:
    """One for the worker's life: `started_at` is when it was made. The key
    does not expire, so a reader can tell since when the worker is silent."""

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
                logger.warning("the worker's heartbeat was not written: %s", exc)

    async def starting(self) -> None:
        """Beat `starting` until cancelled."""
        while True:
            await self.beat("starting", 0)
            await asyncio.sleep(HEARTBEAT_EVERY_S)
