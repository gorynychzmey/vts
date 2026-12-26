"""What a long-lived process does while Redis is away: say so once, and
subscribe again when it is back (vts-8p5y)."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Coroutine
from contextlib import suppress
from typing import Any

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

logger = logging.getLogger(__name__)

# At most one warning per this time, however many calls fail and however often
# the connection comes and goes.
_WARN_EVERY_S = 60.0

_RESUBSCRIBE_PAUSE_S = 1.0

# How long a call may wait for its answer. Redis answers these in milliseconds;
# the limit leaves room for a lost packet, which TCP sends again within a
# second, and stays below the time a pause gives a step to stop itself (3 s).
_ANSWER_LIMIT_S = 2.0

# After a call that waited in vain: how long `ask` does not even try. A step
# may publish many events meanwhile, and must not wait the limit for each.
_QUIET_S = 5.0

# What an outage looks like (a Redis still loading its data included). Any
# other error is an answer: a refused command, a mistake in the call.
OUTAGE_ERRORS = (RedisConnectionError, RedisTimeoutError)


class RedisOutage:
    """Turns the failures of many callers into one warning when Redis goes
    away (and a rare reminder), and one message when it is back."""

    def __init__(self) -> None:
        self._warned_at: float | None = None
        self._away_since: float | None = None
        self._quiet_until: float | None = None

    def failed(self, exc: Exception) -> None:
        now = time.monotonic()
        if self._away_since is None:
            self._away_since = now
        if isinstance(exc, RedisTimeoutError):
            self._quiet_until = now + _QUIET_S
        if self._warned_at is not None and now - self._warned_at < _WARN_EVERY_S:
            return
        self._warned_at = now
        logger.warning(
            "Redis does not answer; cancels and pauses wait for it, live updates are dropped: %s",
            exc,
        )

    def may_ask(self) -> bool:
        """False for a while after a call that waited in vain. Then one caller
        asks for all: the others still do not until it has its answer."""
        if self._quiet_until is None:
            return True
        now = time.monotonic()
        if now < self._quiet_until:
            return False
        self._quiet_until = now + _QUIET_S
        return True

    def answered(self) -> None:
        self._quiet_until = None
        if self._away_since is None:
            return
        logger.info("Redis answers again after %.0f s", time.monotonic() - self._away_since)
        self._away_since = None


# One for the process: its pool, loops and steps all talk to the same Redis.
redis_outage = RedisOutage()


async def limited(call: Awaitable[Any]) -> Any:
    """The answer to a Redis call, or redis' TimeoutError after
    `_ANSWER_LIMIT_S`: a Redis that takes the connection and stays silent
    would hold the caller, and the row lock it may have, for as long. Not a
    `socket_timeout` of the client, which would end a subscription's wait for
    the next message too. redis-py closes the connection of a call that is
    cancelled, so a late answer is not read as another call's."""
    try:
        async with asyncio.timeout(_ANSWER_LIMIT_S):
            return await call
    except TimeoutError as exc:
        raise RedisTimeoutError(f"no answer within {_ANSWER_LIMIT_S:g} s") from exc


async def ask(call: Coroutine[Any, Any, Any], *, always: bool = False) -> Any:
    """The answer to a Redis call, or None while Redis does not answer: not
    known, which is neither yes nor no. Any other error is raised.
    `always`: try also shortly after another call has waited in vain, for what
    is rare and nobody repeats."""
    if not redis_outage.may_ask() and not always:
        call.close()
        return None
    try:
        answer = await limited(call)
    except OUTAGE_ERRORS as exc:
        redis_outage.failed(exc)
        return None
    redis_outage.answered()
    return answer


async def get_message_or_fail(pubsub: Any, *, wait: float) -> Any:
    """The next message of a subscription, or None after `wait` seconds without
    one. Raises redis' TimeoutError when Redis is silent, which redis-py does
    not tell from a quiet channel.

    redis-py sends a PING before a read once it has read nothing for the
    client's `health_check_interval`, which `wait` must not be shorter than.
    So the read after a quiet one has an answer: a message, or the PONG, which
    makes it return None early. Each read has a limit of its own as well: one
    that connects again first would wait for a silent Redis for good."""
    loop = asyncio.get_running_loop()
    for timeout in (wait, _ANSWER_LIMIT_S):
        began = loop.time()
        try:
            async with asyncio.timeout(timeout + _ANSWER_LIMIT_S):
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=timeout,
                )
        except TimeoutError as exc:
            raise RedisTimeoutError("no answer to a new connection") from exc
        # Less the clock's resolution, by which a timeout may come early.
        if message is not None or loop.time() - began < timeout - 0.001:
            return message
    raise RedisTimeoutError(f"no answer within {_ANSWER_LIMIT_S:g} s on a subscription")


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
                await limited(pubsub.subscribe(channel))
                redis_outage.answered()
                wakeup.set()
            async for _ in pubsub.listen():
                wakeup.set()
        except OUTAGE_ERRORS as exc:
            redis_outage.failed(exc)
        except Exception:  # noqa: BLE001 - logged
            # Refused, not away: asking again would not help, and the loop
            # still looks for work by itself every few seconds.
            logger.exception("the subscription to %s ended", channel)
            return
        finally:
            # A new one each time: closing it also gives its connection back.
            if pubsub is not None:
                with suppress(Exception):
                    await pubsub.aclose()
                pubsub = None
        await asyncio.sleep(_RESUBSCRIBE_PAUSE_S)
