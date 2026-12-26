"""The shared Redis client gives up at the first failure (vts-rqsw)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from collections.abc import AsyncIterator

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError

from vts.services.redis_client import make_redis


class _Server:
    """Answers like Redis, but drops the connection on `drop_on`."""

    def __init__(self) -> None:
        self.connections = 0
        self.commands: list[str] = []
        self.drop_on = ""
        self.disk_full = False
        self._writers: list[asyncio.StreamWriter] = []

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.append(writer)
        while head := await reader.readline():
            words = []
            for _ in range(int(head[1:])):
                size = int((await reader.readline())[1:])
                words.append((await reader.readexactly(size + 2))[:-2].decode())
            name = words[0].upper()
            self.commands.append(name)
            if name == self.drop_on:
                writer.close()
                return
            if name == "SUBSCRIBE":
                channel = words[1]
                writer.write(f"*3\r\n$9\r\nsubscribe\r\n${len(channel)}\r\n{channel}\r\n:1\r\n".encode())
            elif name in ("PING", "SET") and self.disk_full:
                writer.write(b"-MISCONF Redis is configured to save RDB snapshots\r\n")
            elif name == "PING":
                writer.write(b"+PONG\r\n")
            else:
                writer.write(b"+OK\r\n")

    def drop_all(self) -> None:
        for writer in self._writers:
            writer.close()


@pytest.fixture
async def server() -> AsyncIterator[tuple[_Server, str]]:
    stub = _Server()
    listener = await asyncio.start_server(stub.serve, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    yield stub, f"redis://127.0.0.1:{port}/0"
    listener.close()
    stub.drop_all()


async def test_a_command_on_a_dropped_connection_is_not_sent_twice(server) -> None:
    stub, url = server
    stub.drop_on = "PUBLISH"
    redis = make_redis(url)
    try:
        with pytest.raises(RedisConnectionError):
            async with asyncio.timeout(5):
                await redis.publish("events", "x")
        assert stub.commands.count("PUBLISH") == 1
        # The next command gets a new connection: nothing dead is kept.
        async with asyncio.timeout(5):
            assert await redis.set("k", "v")
    finally:
        await redis.aclose()


async def test_a_dropped_subscription_is_told_and_does_not_connect_inside_the_read(server) -> None:
    stub, url = server
    redis = make_redis(url)
    pubsub = redis.pubsub()
    try:
        async with asyncio.timeout(5):
            await pubsub.subscribe("events")
            await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
        assert stub.connections == 1
        stub.drop_all()
        with pytest.raises(RedisConnectionError):
            async with asyncio.timeout(5):
                await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
        await asyncio.sleep(0.05)
        assert stub.connections == 1
    finally:
        await pubsub.aclose()
        await redis.aclose()


async def test_an_idle_connection_that_died_is_replaced_before_the_command(server) -> None:
    """What the health check is for: the PING meets the dead connection, and
    the command, not sent yet, goes over a new one."""
    stub, url = server
    redis = make_redis(url)
    try:
        async with asyncio.timeout(5):
            await redis.set("k", "1")
            stub.drop_on = "PING"
            [connection] = redis.connection_pool._available_connections
            connection.next_health_check = 0
            stub.commands.clear()
            call = asyncio.ensure_future(redis.set("k", "2"))
            while "PING" not in stub.commands:
                await asyncio.sleep(0)
            stub.drop_on = ""
            assert await call
        assert stub.commands.count("SET") == 1
        assert stub.connections == 2
    finally:
        await redis.aclose()


async def test_a_redis_that_refuses_the_ping_still_answers_reads(server) -> None:
    """A Redis that cannot save to disk refuses PING like a write. redis-py
    sends one first on every new connection, so a plain read failed too."""
    stub, url = server
    stub.disk_full = True
    redis = make_redis(url)
    try:
        async with asyncio.timeout(5):
            assert await redis.execute_command("EXISTS", "k")
            with pytest.raises(ResponseError):
                await redis.set("k", "v")
        assert "PING" in stub.commands
        assert stub.connections == 1
    finally:
        await redis.aclose()


async def test_a_subscription_outlives_a_refused_ping(server) -> None:
    stub, url = server
    redis = make_redis(url)
    pubsub = redis.pubsub()
    try:
        async with asyncio.timeout(5):
            await pubsub.subscribe("events")
            await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
            stub.disk_full = True
            stub.commands.clear()
            pubsub.connection.next_health_check = 0
            assert await pubsub.get_message(ignore_subscribe_messages=True, timeout=1) is None
        assert stub.commands == ["PING"]
        assert stub.connections == 1
    finally:
        await pubsub.aclose()
        await redis.aclose()


async def test_the_url_does_not_switch_the_health_check_off(server) -> None:
    _stub, url = server
    redis = make_redis(f"{url}?health_check_interval=0")
    assert redis.connection_pool.make_connection().health_check_interval == 30


async def test_a_unix_socket_url_works(tmp_path: Path) -> None:
    stub = _Server()
    listener = await asyncio.start_unix_server(stub.serve, str(tmp_path / "s"))
    redis = make_redis(f"unix://{tmp_path / 's'}")
    try:
        async with asyncio.timeout(5):
            assert await redis.set("k", "v")
    finally:
        await redis.aclose()
        listener.close()
