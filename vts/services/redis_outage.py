"""What a long-lived process does while Redis is away: say so once, and
subscribe again when it is back (vts-8p5y)."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable
from contextlib import suppress
from typing import Any

from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

# At most one warning per this time, however many calls fail and however often
# the connection comes and goes.
_WARN_EVERY_S = 60.0

_RESUBSCRIBE_PAUSE_S = 1.0


class RedisOutage:
    """Turns the failures of many callers into one warning when Redis goes
    away (and a rare reminder), and one message when it is back."""

    def __init__(self) -> None:
        self._warned_at: float | None = None
        self._away_since: float | None = None

    def failed(self, exc: RedisError) -> None:
        now = time.monotonic()
        if self._warned_at is not None and now - self._warned_at < _WARN_EVERY_S:
            return
        self._warned_at = now
        if self._away_since is None:
            self._away_since = now
        logger.warning(
            "Redis does not answer; cancels, pauses and live updates wait for it: %s", exc,
        )

    def answered(self) -> None:
        if self._away_since is None:
            return
        logger.info("Redis answers again after %.0f s", time.monotonic() - self._away_since)
        self._away_since = None


# One for the process: its pool, loops and steps all talk to the same Redis.
redis_outage = RedisOutage()


async def ask(call: Awaitable[Any]) -> Any:
    """The answer to a Redis call, or None while Redis does not answer: not
    known, which is neither yes nor no. Any other error is raised."""
    try:
        answer = await call
    except RedisError as exc:
        redis_outage.failed(exc)
        return None
    redis_outage.answered()
    return answer


async def wake_on_message(
    redis: Any, channel: str, wakeup: asyncio.Event, *, pubsub: Any = None,
) -> None:
    """Set `wakeup` for every message on `channel`, until cancelled.

    A lost subscription is made again, with a pause between the attempts.
    After each one `wakeup` is set once: messages may have been missed.
    `pubsub`: one that is subscribed already; it is closed here."""
    while True:
        try:
            if pubsub is None:
                pubsub = redis.pubsub()
                await pubsub.subscribe(channel)
                redis_outage.answered()
                wakeup.set()
            async for _ in pubsub.listen():
                wakeup.set()
        except RedisError as exc:
            redis_outage.failed(exc)
        finally:
            # A new one each time: closing it also gives its connection back.
            if pubsub is not None:
                with suppress(Exception):
                    await pubsub.aclose()
                pubsub = None
        await asyncio.sleep(_RESUBSCRIBE_PAUSE_S)
