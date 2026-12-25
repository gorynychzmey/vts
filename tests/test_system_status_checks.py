"""The checks of Redis, the worker and the backends (vts-sf93.11)."""
from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from vts import __version__
from vts.core.config import Settings
from vts.services import system_status
from vts.services.system_status import (
    backend_probes,
    check_http,
    check_redis_and_worker,
)
from vts.services.worker_heartbeat import WorkerHeartbeat

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_environment(monkeypatch):
    """No proxy between the test and its server, no settings of the host."""
    for name in list(os.environ):
        if name.upper().endswith("_PROXY") or name.upper().startswith("VTS_"):
            monkeypatch.delenv(name)


@asynccontextmanager
async def serving(handler):
    async def handle(reader, writer):
        try:
            await reader.readuntil(b"\r\n\r\n")
            await handler(reader, writer)
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
    finally:
        server.close()
        await server.wait_closed()


def answering(status: int, *, extra: str = ""):
    async def handler(reader, writer):
        writer.write(
            f"HTTP/1.1 {status} X\r\n{extra}Content-Length: 0\r\n\r\n".encode()
        )
        await writer.drain()

    return handler


@pytest.mark.parametrize("status", [200, 404])
async def test_http_ok(status):
    async with serving(answering(status)) as url:
        result = await check_http(url)
    assert result == {"state": "ok", "ms": result["ms"]}
    assert isinstance(result["ms"], int)


async def test_http_redirect_is_an_answer_and_is_not_followed():
    extra = "Location: http://127.0.0.1:1/\r\n"
    async with serving(answering(302, extra=extra)) as url:
        result = await check_http(url)
    assert result["state"] == "ok"


async def test_http_does_not_wait_for_the_body():
    async def handler(reader, writer):
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n")
        await writer.drain()
        await reader.read()

    async with serving(handler) as url:
        result = await check_http(url)
    assert result["state"] == "ok"


async def test_http_sends_the_headers():
    seen = []

    async def handle(reader, writer):
        seen.append(await reader.readuntil(b"\r\n\r\n"))
        await answering(200)(reader, writer)
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        await check_http(f"http://127.0.0.1:{port}/", headers={"X-Probe": "yes"})
    assert b"x-probe: yes" in seen[0].lower()


async def test_http_refused():
    server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    result = await check_http(f"http://127.0.0.1:{port}/")
    assert result == {"state": "down", "ms": result["ms"], "error": "ConnectError"}


async def test_http_silent(monkeypatch):
    monkeypatch.setattr(system_status, "CHECK_TIMEOUT_S", 0.2)

    async def silent(reader, writer):
        await reader.read()

    async with serving(silent) as url:
        result = await check_http(url)
    assert result == {"state": "slow", "ms": result["ms"]}
    assert 150 <= result["ms"] < 1000


async def test_http_trickled_answer_does_not_outlast_the_limit(monkeypatch):
    """Each read is in time, the whole answer never is."""
    monkeypatch.setattr(system_status, "CHECK_TIMEOUT_S", 0.2)

    async def trickle(reader, writer):
        writer.write(b"HTTP/1.1 200 OK\r\n")
        with suppress(ConnectionError):
            for _ in range(40):
                writer.write(b"X-More: 1\r\n")
                await writer.drain()
                await asyncio.sleep(0.05)

    async with serving(trickle) as url:
        result = await check_http(url)
    assert result["state"] == "slow"
    assert result["ms"] < 1000


@pytest.mark.parametrize("status", [500, 503, 401, 403])
async def test_http_error_answers(status):
    async with serving(answering(status)) as url:
        result = await check_http(url)
    assert result == {"state": "down", "ms": result["ms"], "error": f"HTTP {status}"}


async def test_http_no_route_in_time(monkeypatch):
    limits = []

    async def never_connected(self, request):
        limits.append(request.extensions["timeout"]["connect"])
        raise httpx.ConnectTimeout("secret")

    monkeypatch.setattr(
        httpx.AsyncHTTPTransport, "handle_async_request", never_connected
    )
    result = await check_http("http://example.invalid/")
    assert result == {"state": "down", "ms": result["ms"], "error": "ConnectTimeout"}
    # Shorter than the whole check, or the outer limit would call it `slow`.
    assert limits[0] < system_status.CHECK_TIMEOUT_S


async def test_http_request_not_taken_in_time(monkeypatch):
    """The connection is open: the server is there."""

    async def not_taken(self, request):
        raise httpx.WriteTimeout("secret")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", not_taken)
    result = await check_http("http://example.invalid/")
    assert result == {"state": "slow", "ms": result["ms"]}


async def test_http_bad_url_is_reported_by_class_only():
    result = await check_http("http://user:secret@example.invalid:port/")
    assert result["state"] == "down"
    assert result["error"] == "InvalidURL"
    assert "secret" not in json.dumps(result)


def test_backend_probes():
    settings = Settings(_env_file=None, llm_api_key="k")
    assert backend_probes(settings) == {
        "asr": ("http://whisper:9000/", {}),
        "diarization": ("http://diarization:9100/health", {}),
        "llm": ("http://llama:8000/v1/models", {"Authorization": "Bearer k"}),
    }


def test_backend_probes_trailing_slashes_and_no_key():
    settings = Settings(
        _env_file=None,
        whisper_url="http://a.example.invalid/",
        diarization_url="http://d.example.invalid/",
        llm_url="http://l.example.invalid/v1/",
        llm_api_key=None,
    )
    assert backend_probes(settings) == {
        "asr": ("http://a.example.invalid/", {}),
        "diarization": ("http://d.example.invalid/health", {}),
        "llm": ("http://l.example.invalid/v1/models", {}),
    }


class FakeRedis:
    def __init__(self, value=None, *, error=None, silent=False):
        self.value, self.error, self.silent = value, error, silent
        self.asked: list[str] = []

    async def get(self, key):
        self.asked.append(key)
        if self.silent:
            await asyncio.sleep(10)
        if self.error:
            raise self.error
        return self.value


def beat(*, age_s=1.0, phase="running", started_s=3600.0, **changes) -> bytes:
    value = {
        "at": (NOW - timedelta(seconds=age_s)).isoformat(),
        "started_at": (NOW - timedelta(seconds=started_s)).isoformat(),
        "phase": phase,
        "version": "1.2.3",
        "active": 1,
    }
    value.update(changes)
    return json.dumps(value).encode()


async def check(value):
    return await check_redis_and_worker(FakeRedis(value), "p:", now=NOW)


async def test_worker_ok():
    redis = FakeRedis(beat(age_s=59))
    redis_result, worker = await check_redis_and_worker(redis, "p:", now=NOW)
    assert redis.asked == ["p:worker:heartbeat"]
    assert redis_result == {"state": "ok", "ms": redis_result["ms"]}
    assert isinstance(redis_result["ms"], int)
    assert worker == {
        "state": "ok",
        "last_seen": "2026-01-15T11:59:01+00:00",
        "started_at": "2026-01-15T11:00:00+00:00",
        "phase": "running",
        "version": "1.2.3",
        "active": 1,
    }


async def test_worker_reads_what_the_worker_writes():
    written = {}

    class Redis:
        async def set(self, key, value):
            written[key] = value.encode()

        async def get(self, key):
            return written.get(key)

    await WorkerHeartbeat(Redis(), "p:").beat("running", 2)
    now = datetime.now(timezone.utc)
    _, worker = await check_redis_and_worker(Redis(), "p:", now=now)
    seen, started = (
        datetime.fromisoformat(worker.pop(name)) for name in ("last_seen", "started_at")
    )
    assert now - timedelta(seconds=30) < started <= seen <= now
    assert worker == {
        "state": "ok", "phase": "running", "version": __version__, "active": 2,
    }


async def test_worker_silent():
    _, worker = await check(beat(age_s=61))
    assert worker["state"] == "down"
    assert worker["last_seen"] == "2026-01-15T11:58:59+00:00"


@pytest.mark.parametrize("minutes, state", [(29, "starting"), (31, "down")])
async def test_worker_starting(minutes, state):
    _, worker = await check(beat(phase="starting", started_s=minutes * 60))
    assert worker["state"] == state


async def test_worker_silent_while_starting_is_down():
    _, worker = await check(beat(phase="starting", age_s=61, started_s=120))
    assert worker["state"] == "down"


@pytest.mark.parametrize("started_at", [None, "yesterday", 5])
async def test_worker_starting_since_unknown_time(started_at):
    _, worker = await check(beat(phase="starting", started_at=started_at))
    assert worker["state"] == "unknown"


async def test_worker_time_without_zone_is_utc():
    _, worker = await check(beat(at="2026-01-15T11:59:30"))
    assert worker["state"] == "ok"
    assert worker["last_seen"] == "2026-01-15T11:59:30+00:00"


async def test_worker_time_of_another_zone_is_given_in_utc():
    _, worker = await check(beat(at="2026-01-15T13:59:30+02:00"))
    assert worker["last_seen"] == "2026-01-15T11:59:30+00:00"


async def test_worker_beat_from_the_future_is_fresh():
    """The clocks of two hosts need not agree."""
    _, worker = await check(beat(age_s=-300))
    assert worker["state"] == "ok"


async def test_worker_never_seen():
    redis_result, worker = await check(None)
    assert redis_result["state"] == "ok"
    assert worker["state"] == "down"
    assert worker["last_seen"] is None


@pytest.mark.parametrize(
    "value",
    [b"x", b"\xff", b"[]", b"{}", b'{"at": 5}', b'{"at": "0001-01-01T00:00:00+02:00"}'],
)
async def test_worker_unreadable(value):
    redis_result, worker = await check(value)
    assert redis_result["state"] == "ok"
    assert worker == {"state": "unknown"}


async def test_redis_away():
    redis = FakeRedis(error=RedisConnectionError("redis://user:secret@host"))
    redis_result, worker = await check_redis_and_worker(redis, "p:", now=NOW)
    assert redis_result == {
        "state": "down", "ms": redis_result["ms"], "error": "ConnectionError",
    }
    assert worker == {"state": "unknown"}


async def test_redis_silent(monkeypatch):
    monkeypatch.setattr(system_status, "CHECK_TIMEOUT_S", 0.2)
    redis_result, worker = await check_redis_and_worker(
        FakeRedis(silent=True), "p:", now=NOW
    )
    assert redis_result == {
        "state": "down", "ms": redis_result["ms"], "error": "TimeoutError",
    }
    assert worker == {"state": "unknown"}
