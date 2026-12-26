"""The SSE stream must end when the app shuts down (vts-9er).

Before this fix the generator looped forever on pubsub, so uvicorn's graceful
shutdown blocked until --timeout-graceful-shutdown expired and the container
was SIGKILLed. Measured on the live host: `podman stop -t 15 vts-webapi` waited
the full 15s, with uvicorn logging "Waiting for connections to close."
"""
from __future__ import annotations

import asyncio
import contextlib
import json

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

import vts.services.redis_outage as outage_mod


class _FakePubSub:
    """Just enough pubsub for the SSE generator: it subscribes, polls for
    messages, and unsubscribes on the way out. Never yields a message, which
    is exactly the idle stream that used to block shutdown."""

    def __init__(self) -> None:
        self.subscribed: list[str] = []
        self.closed = False

    async def subscribe(self, channel: str) -> None:
        self.subscribed.append(channel)

    async def get_message(self, ignore_subscribe_messages: bool = False, timeout: float = 0.0):
        # Behave like a real idle channel: block for the timeout, return None.
        await asyncio.sleep(timeout)
        return None

    async def unsubscribe(self, channel: str) -> None:
        pass

    async def close(self) -> None:
        self.closed = True


class _FakeRedis:
    """app.state.redis normally comes from the lifespan, which the
    ASGITransport-based test client never runs."""

    def __init__(self) -> None:
        self.pubsubs: list[_FakePubSub] = []

    def pubsub(self) -> _FakePubSub:
        ps = _FakePubSub()
        self.pubsubs.append(ps)
        return ps


class _FakeRequest:
    """Stands in for the Starlette Request the endpoint now takes.

    The generator polls `is_disconnected()` to notice uvicorn closing the
    connection — which is what actually unblocks a graceful shutdown, since
    uvicorn waits for connections BEFORE running the lifespan.
    """

    def __init__(self, disconnected: bool = False, app=None) -> None:
        self._disconnected = disconnected
        # The handler reads the shutdown flag off `request.app.state` (it lives
        # in a router now, so there is no enclosing `app` to close over).
        self.app = app

    async def is_disconnected(self) -> bool:
        return self._disconnected


async def _call_events_endpoint(app):
    """Invoke the /api/events handler directly, bypassing the transport.

    The endpoint lives in vts.api.routers.tasks; it is reached through the
    router rather than imported. Dependencies are supplied by hand because we
    are not going through FastAPI's dependency injection here.
    """
    from vts.core.config import get_settings
    from vts.services.auth import AuthenticatedUser

    route = next(
        r for r in app.router.routes
        if getattr(r, "path", None) == "/api/events"
    )
    user = AuthenticatedUser(
        id="00000000-0000-0000-0000-0000000000a1",
        username="tester",
        requested_by="tester",
        is_admin=False,
        acting_as="tester",
    )
    return await route.endpoint(
        request=_FakeRequest(app=app), user=user, redis=app.state.redis, settings=get_settings()
    )


@pytest.mark.asyncio
async def test_event_stream_ends_when_shutdown_is_signalled(client, authed_app):
    """Setting the shutdown event must end the stream promptly."""
    app, _factory = authed_app

    # Both of these normally come from the lifespan, which does not run here.
    app.state.redis = _FakeRedis()
    app.state.shutting_down = asyncio.Event()

    frames: list[str] = []

    async def read_stream() -> None:
        async with client.stream("GET", "/api/events") as response:
            assert response.status_code == 200
            async for line in response.aiter_lines():
                frames.append(line)

    reader = asyncio.create_task(read_stream())
    try:
        # Give the generator time to subscribe and emit its first frame.
        await asyncio.sleep(0.5)
        app.state.shutting_down.set()

        # Must finish quickly — the whole point is not waiting out a timeout.
        await asyncio.wait_for(reader, timeout=10)
    finally:
        if not reader.done():
            reader.cancel()

    body = "\n".join(frames)
    assert "event: server_shutdown" in body, body
    # The generator's finally must still run, or the subscription leaks.
    assert app.state.redis.pubsubs, "the generator never subscribed"
    assert app.state.redis.pubsubs[0].closed, "pubsub was not closed on exit"


@pytest.mark.asyncio
async def test_event_stream_still_starts_without_the_flag(client, authed_app):
    """A missing app.state.shutting_down must not break the endpoint.

    Defensive: the attribute only exists once the lifespan has run, so the
    generator must not raise if something constructs the app differently.

    Driven through the endpoint directly rather than the test client, because
    httpx's ASGITransport does NOT stream — it awaits `response_complete`
    and buffers the whole body (verified by reading its source). A stream that
    never ends therefore cannot be consumed through it at all; only the first
    test can use the client, and only because its stream does end.
    """
    app, _factory = authed_app
    app.state.redis = _FakeRedis()
    if hasattr(app.state, "shutting_down"):
        delattr(app.state, "shutting_down")

    response = await _call_events_endpoint(app)
    agen = response.body_iterator
    try:
        first = await asyncio.wait_for(agen.__anext__(), timeout=5)
    finally:
        await agen.aclose()

    assert first.startswith("event: server_version"), first


@pytest.mark.asyncio
async def test_event_stream_ends_when_the_client_disconnects(client, authed_app):
    """A disconnected client must end the stream — this is what actually
    unblocks uvicorn's graceful shutdown.

    uvicorn calls connection.shutdown() on every open connection and THEN
    waits for them; only afterwards does it run the lifespan. So the lifespan
    event alone arrives too late: measured on the live host, a stop still took
    the full 15s with only that check in place. Noticing the disconnect is
    what makes the stop prompt.
    """
    app, _factory = authed_app
    app.state.redis = _FakeRedis()
    app.state.shutting_down = asyncio.Event()  # never set: disconnect must suffice

    from vts.core.config import get_settings
    from vts.services.auth import AuthenticatedUser

    route = next(
        r for r in app.router.routes if getattr(r, "path", None) == "/api/events"
    )
    request = _FakeRequest(disconnected=False, app=app)
    response = await route.endpoint(
        request=request,
        user=AuthenticatedUser(
            id="00000000-0000-0000-0000-0000000000a1",
            username="tester",
            requested_by="tester",
            is_admin=False,
            acting_as="tester",
        ),
        redis=app.state.redis,
        settings=get_settings(),
    )
    agen = response.body_iterator

    # First frame proves the stream is live.
    first = await asyncio.wait_for(agen.__anext__(), timeout=5)
    assert first.startswith("event: server_version"), first

    # Now hang up. The generator polls is_disconnected once a second, so it
    # must finish well inside the 30s pubsub read it would otherwise sit in.
    request._disconnected = True
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(agen.__anext__(), timeout=10)

    assert app.state.redis.pubsubs[0].closed, "pubsub was not closed on disconnect"


@pytest.mark.asyncio
async def test_sigterm_sets_the_shutdown_flag_before_the_lifespan(authed_app):
    """SIGTERM must set app.state.shutting_down at signal-delivery time.

    This is the whole fix for the webapi half of vts-9er. uvicorn's
    Server.shutdown() waits for open connections BEFORE running the lifespan:

        connection.shutdown() for each connection
        await asyncio.wait_for(self._wait_tasks_to_complete(), timeout=...)  <- waits here
        await self.lifespan.shutdown()                                       <- flag was set here

    So a flag set by the lifespan arrives after the wait it was meant to cut
    short, and an idle SSE stream held the stop for the full
    --timeout-graceful-shutdown (measured: 15s on the live host, twice).

    uvicorn installs its own handler with plain signal.signal (server.py:319),
    and that handler only flips `should_exit`. We chain ours in front of it,
    which fires at signal delivery — before shutdown() is even entered.
    Measured on an isolated harness with one live SSE client: 15.19s without
    the chained handler, 0.19s with it.
    """
    import signal

    app, _factory = authed_app

    # The fixture builds the app but never enters the lifespan, and the
    # handler is installed on the way in — so drive the lifespan here, which
    # is also the path uvicorn actually takes.
    before = signal.getsignal(signal.SIGTERM)
    async with app.router.lifespan_context(app):
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler), (
            "no SIGTERM handler installed; the app must register one at startup"
        )
        assert handler is not before, "the previous handler was not replaced"
        assert not app.state.shutting_down.is_set()

        # Deliver the signal the way the kernel would, then let the loop run
        # the call_soon_threadsafe the handler schedules.
        handler(signal.SIGTERM, None)
        await asyncio.sleep(0)

        assert app.state.shutting_down.is_set(), (
            "SIGTERM did not set the shutdown flag; the SSE stream would keep "
            "uvicorn waiting for the full graceful-shutdown timeout"
        )

    # On the way out the signal must be handed back, so uvicorn's own restore
    # in capture_signals() puts back what was there before the app started.
    assert signal.getsignal(signal.SIGTERM) is before, (
        "the previous SIGTERM handler was not restored"
    )


class _SilentPubSub(_FakePubSub):
    async def subscribe(self, channel: str) -> None:
        await asyncio.Event().wait()


class _RefusingPubSub(_FakePubSub):
    async def subscribe(self, channel: str) -> None:
        raise RedisConnectionError("connection refused")


@pytest.mark.asyncio
@pytest.mark.parametrize("pubsub", [_SilentPubSub, _RefusingPubSub])
async def test_a_stream_that_cannot_subscribe_ends(authed_app, monkeypatch, pubsub):
    """It hung before its subscription for as long as Redis stayed silent. An
    ended stream is what makes the browser connect again and re-read what it
    has missed."""
    app, _factory = authed_app
    monkeypatch.setattr("vts.api.routers.tasks.redis_outage", outage_mod.RedisOutage())
    monkeypatch.setattr(outage_mod, "_ANSWER_LIMIT_S", 0.05)
    app.state.redis = _FakeRedis()
    made = pubsub()
    monkeypatch.setattr(app.state.redis, "pubsub", lambda: made)

    response = await _call_events_endpoint(app)

    async def _read() -> list[str]:
        return [frame async for frame in response.body_iterator]

    frames = await asyncio.wait_for(_read(), timeout=5)
    assert [frame.splitlines()[0] for frame in frames] == ["event: server_version"]
    assert made.closed


class _StubRedis:
    """A server that answers redis-py, until it is told to be silent. It takes
    connections all the same then, as a stopped process or a lost network path
    behind a proxy does."""

    def __init__(self) -> None:
        self.silent = False
        self.pings = 0
        self.subscribers: list[asyncio.StreamWriter] = []
        self._open: list[asyncio.StreamWriter] = []

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self._server.close()
        for writer in self._open:
            writer.close()

    def drop(self) -> None:
        for writer in self.subscribers:
            writer.close()

    def publish(self, data: dict) -> None:
        body = json.dumps(data).encode()
        for writer in self.subscribers:
            writer.write(b"*3\r\n$7\r\nmessage\r\n$1\r\nc\r\n$%d\r\n%s\r\n" % (len(body), body))

    async def _serve(self, reader, writer) -> None:
        self._open.append(writer)
        while line := await reader.readline():
            args = []
            for _ in range(int(line[1:])):
                size = int((await reader.readline())[1:])
                args.append((await reader.readexactly(size + 2))[:-2])
            if self.silent:
                continue
            command = args[0].upper()
            if command == b"SUBSCRIBE":
                self.subscribers.append(writer)
                writer.write(b"*3\r\n$9\r\nsubscribe\r\n$1\r\nc\r\n:1\r\n")
            elif command == b"PING":
                self.pings += 1
                if len(args) > 1:
                    writer.write(b"*2\r\n$4\r\npong\r\n$%d\r\n%s\r\n" % (len(args[1]), args[1]))
                else:
                    writer.write(b"+PONG\r\n")
            else:
                writer.write(b"+OK\r\n")


@pytest.mark.asyncio
@pytest.mark.parametrize("dropped", [False, True])
@pytest.mark.parametrize("reconnects", [False, True])
async def test_a_stream_on_a_redis_that_falls_silent_ends(
    authed_app, monkeypatch, dropped, reconnects,
):
    """The subscription stayed open without events, and the page showed what it
    had until it was reloaded. A channel that is only quiet stays open. With
    the real client: the check relies on what it sends and answers. One that
    connects again by itself waits for its new connection without a limit."""
    from vts.services.redis_client import make_redis

    app, _factory = authed_app
    monkeypatch.setattr("vts.api.routers.tasks.redis_outage", outage_mod.RedisOutage())
    monkeypatch.setattr("vts.api.routers.tasks.HEALTH_CHECK_SECONDS", 0.1, raising=False)
    monkeypatch.setattr("vts.services.redis_client.HEALTH_CHECK_SECONDS", 0.1)
    monkeypatch.setattr(outage_mod, "_ANSWER_LIMIT_S", 0.3)
    server = _StubRedis()
    app.state.redis = redis = make_redis(f"redis://127.0.0.1:{await server.start()}/0")
    if reconnects:
        from redis.asyncio.retry import Retry
        from redis.backoff import NoBackoff

        redis.connection_pool.set_retry(Retry(NoBackoff(), 1))
        redis.connection_pool.connection_kwargs["retry"] = Retry(NoBackoff(), 1)
    frames: list[str] = []

    async def _read() -> None:
        response = await _call_events_endpoint(app)
        async for frame in response.body_iterator:
            frames.append(frame.splitlines()[0])

    stream = asyncio.create_task(_read())
    try:
        await asyncio.sleep(1.0)
        assert not stream.done(), "ended on a quiet channel"
        server.publish({"user_id": "00000000-0000-0000-0000-0000000000a1", "event": "task_status"})
        await asyncio.sleep(0.05)
        assert "event: task_status" in frames

        server.silent = True
        if dropped:
            server.drop()
        done, _pending = await asyncio.wait({stream}, timeout=3)
        assert done, "the stream stays open"
        await stream
        assert server.pings >= 3, "the quiet channel was never asked"
    finally:
        stream.cancel()
        await redis.aclose()
        await server.stop()


@pytest.mark.asyncio
async def test_an_open_stream_holds_no_pooled_database_connection(authed_app, monkeypatch):
    """FastAPI closes a request's session only after its response, which here
    may last for hours: whoever checks the user must have ended the
    transaction by then. Driven as an ASGI call, with the real user check."""
    from vts.core.config import get_settings
    from vts.services.auth import require_user

    app, factory = authed_app
    monkeypatch.setenv("VTS_OAUTH_MODE", "none")
    get_settings.cache_clear()
    del app.dependency_overrides[require_user]
    app.state.redis = _FakeRedis()
    app.state.shutting_down = asyncio.Event()
    started, statuses = asyncio.Event(), []

    async def _receive() -> dict:
        await asyncio.Event().wait()

    async def _send(message: dict) -> None:
        if message["type"] == "http.response.start":
            statuses.append(message["status"])
        elif message.get("body"):
            started.set()

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": "/api/events", "raw_path": b"/api/events", "root_path": "",
        "query_string": b"", "headers": [(b"host", b"test"), (b"x-forwarded-user", b"tester")],
        "client": ("127.0.0.1", 1), "server": ("test", 80),
    }
    stream = asyncio.create_task(app(scope, _receive, _send))
    try:
        await asyncio.wait_for(started.wait(), timeout=10)
        assert statuses == [200]
        assert factory.kw["bind"].pool.checkedout() == 0
    finally:
        app.state.shutting_down.set()
        await asyncio.wait_for(stream, timeout=10)


class _MessagePubSub(_FakePubSub):
    """A channel that delivers one message, then blocks like an idle one.

    The message is what gets the generator to a `yield`; the block afterwards
    is what leaves a pending `get_message` future behind when the consumer
    walks away mid-stream.
    """

    def __init__(self) -> None:
        super().__init__()
        self._delivered = False

    async def get_message(self, ignore_subscribe_messages: bool = False, timeout: float = 0.0):
        if not self._delivered:
            self._delivered = True
            import json as _json

            payload = {"user_id": "00000000-0000-0000-0000-0000000000a1", "event": "task_updated"}
            return {"data": _json.dumps(payload).encode("utf-8")}
        await asyncio.sleep(timeout)
        return None


@pytest.mark.asyncio
async def test_cancelling_the_stream_cancels_the_in_flight_pubsub_read(authed_app):
    """A client that hangs up must not strand the in-flight pubsub read.

    The loop parks in `asyncio.wait` with a fresh `get_message` future
    pending. When the client disconnects, Starlette cancels the task running
    the generator, and the CancelledError lands inside that wait. The existing
    `finally` cancels `stop` and `gone` — but not `read`, which is left owned
    by nobody. It later fails with a redis ConnectionError that asyncio reports
    as "Task exception was never retrieved": recurring log noise on prod, and
    one leaked future per disconnect (vts-9tr3).

    Note the read must be cancelled from inside the generator. Cancelling the
    consuming task does not reach it: `ensure_future` makes an independent
    task, not a child of whoever awaited it.
    """
    app, _factory = authed_app
    _pubsub = _FakePubSub()
    app.state.redis = _FakeRedis()
    app.state.redis.pubsub = lambda: _pubsub  # type: ignore[method-assign]
    app.state.shutting_down = asyncio.Event()

    response = await _call_events_endpoint(app)
    agen = response.body_iterator

    await agen.__anext__()  # server_version, then the loop starts a read

    # Park the generator inside asyncio.wait, then hang up on it.
    pump = asyncio.ensure_future(agen.__anext__())
    await asyncio.sleep(0.05)
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump
    with contextlib.suppress(RuntimeError):
        await agen.aclose()
    await asyncio.sleep(0.05)

    leaked = [
        t
        for t in asyncio.all_tasks()
        if t is not asyncio.current_task()
        and not t.done()
        and "get_message" in repr(t.get_coro())
    ]
    assert not leaked, f"leaked pubsub read(s): {leaked}"


@pytest.mark.asyncio
async def test_entering_the_lifespan_in_a_test_runs_no_recovery_sweep(authed_app, monkeypatch):
    """The API's start-up sweep opens its own session on the configured
    database, not the test's: a test that enters the lifespan must not run
    it (vts-6ybt). Tests of the sweep itself opt in (`real_startup_sweep`)."""
    calls: list = []

    async def _recording_sweep(session) -> int:
        calls.append(session)
        return 0

    monkeypatch.setattr("vts.services.reprocess.recover_interrupted_starts", _recording_sweep)
    app, _factory = authed_app
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0.2)

    assert calls == []
