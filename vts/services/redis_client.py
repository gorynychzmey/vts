"""One place that builds the Redis client, so every caller gets the same
tolerance for a connection that died while nobody was looking.

Prod, 2026-10-11: `GET /api/tasks` answered 500 four times with
`ConnectionError: … (104, 'Connection reset by peer')` on a cache read, while
Redis itself was up the whole time — PING 12 ms, 19 days uptime, server-side
`timeout 0`, `rejected_connections 0`. Nothing had closed the client: the flow
was reset in the network path between the app and the Redis host while it sat
idle, and the pool handed the dead socket to the next request.

A client built with bare `from_url()` cannot notice that. redis-py does not
probe a connection it has been holding, so the first command after the reset is
the one that fails — in whichever request happens to arrive first.

Two settings make that rare:

* `health_check_interval` — PING a connection idle longer than this before
  reusing it. redis-py passes a failed PING on as the command's own error;
  `_Replaced` connects again instead, which is safe: the command was not sent.
* `socket_keepalive` — ask the kernel to keep the flow alive so it is less
  likely to be dropped in the first place.
Between two health checks a command can still meet a dead socket. It then fails
at once, on purpose (`_FailAtOnce`, vts-rqsw): a command sent twice may be
carried out twice, and a subscription that connects again inside a read waits
without a limit for a Redis that is silent. So every caller handles
`RedisError`; the helpers are in `vts.services.redis_outage`.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError

# Shorter than the 300s keepalive the server sends, so a flow dropped between
# two of its probes is still caught on our side before a command rides it.
HEALTH_CHECK_SECONDS = 30


class _FailAtOnce(Retry):
    """One attempt, whose error goes to the caller.

    `Retry(NoBackoff(), 0)` is not the same: before it raises it calls `fail`,
    which for a subscription connects again, without a time limit."""

    def __init__(self) -> None:
        super().__init__(NoBackoff(), 0)

    async def call_with_retry(
        self, do: Callable[[], Awaitable[Any]], fail: Callable[[Any], Any]
    ) -> Any:
        return await do()


class _Replaced:
    """A connection that connects again when its health check fails.

    A Redis that cannot save to its disk refuses PING (`MISCONF`) like a write,
    but still answers reads: a refused PING is an answer, not a failure."""

    async def check_health(self) -> None:
        try:
            await super().check_health()  # type: ignore[misc]
        except ResponseError:
            return
        except RedisConnectionError:
            await self.disconnect(nowait=True)  # type: ignore[attr-defined]
            await self.connect_check_health(check_health=False)  # type: ignore[attr-defined]

    async def read_response(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return await super().read_response(*args, **kwargs)  # type: ignore[misc]
        except ResponseError as exc:
            # `push_request`: a subscription reads. The one thing it sends that
            # can be refused so is its own PING; None is what it makes of a PONG.
            if kwargs.get("push_request") and str(exc).startswith("MISCONF"):
                return None
            raise


def make_redis(url: str, *, decode_responses: bool = False) -> Redis:
    redis = Redis.from_url(
        url,
        decode_responses=decode_responses,
        health_check_interval=HEALTH_CHECK_SECONDS,
        socket_keepalive=True,
        retry=_FailAtOnce(),
    )
    # The URL decides the class (TCP, TLS, a Unix socket), so extend that one.
    pool = redis.connection_pool
    # Options of the URL win over the arguments above, but the readers of
    # subscriptions count on this interval (`get_message_or_fail`).
    pool.connection_kwargs["health_check_interval"] = HEALTH_CHECK_SECONDS
    if "path" in pool.connection_kwargs:  # a Unix socket has no keepalive
        pool.connection_kwargs.pop("socket_keepalive", None)
    pool.connection_class = type(
        "ReplacedConnection", (_Replaced, pool.connection_class), {}
    )
    return redis
