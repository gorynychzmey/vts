"""How long each step takes on this server (vts-jc0q).

Read from the steps of recent runs when somebody asks, and kept for a while in
the process: nothing is stored, so there is nothing to refresh or migrate.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from vts.db.repo import Repo
from vts.metrics.step_weights import StepTimings, aggregate_step_timings

# The newest runs of a step that count: a server gets slower or faster with its
# models and its load, and the older runs no longer say how long it takes.
RUNS_PER_STEP = 10
_TTL_SECONDS = 600.0


class StepTimingsCache:
    """One per API process."""

    def __init__(
        self, ttl_seconds: float = _TTL_SECONDS, clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._clock = clock
        self._timings: StepTimings | None = None
        self._read_at = 0.0
        self._reading = asyncio.Lock()

    async def get(self, repo: Repo, *, min_samples: int) -> StepTimings:
        # One reading for all who ask meanwhile.
        async with self._reading:
            now = self._clock()
            if self._timings is None or now - self._read_at >= self._ttl:
                samples = await repo.recent_step_samples(limit_per_step=RUNS_PER_STEP)
                self._timings = aggregate_step_timings(samples, min_samples=min_samples)
                self._read_at = now
            return self._timings
