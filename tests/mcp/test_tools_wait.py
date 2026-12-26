from __future__ import annotations

import asyncio
import uuid

import pytest
from redis.exceptions import TimeoutError as RedisTimeoutError

import vts.services.redis_outage as outage_mod
from tests.mcp.conftest import FakeRepo, FakeUser, FakeTask, FakeRedisWithPubSub
from vts.db.models import TaskStatus
from vts.mcp.tools import wait_for_task


async def test_wait_returns_immediately_if_terminal() -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.completed)
    repo.tasks[t.id] = t

    res = await wait_for_task(
        task_id=t.id,
        until="done",
        timeout_seconds=5,
        user=user,
        repo=repo,
        redis=redis,
        events_channel="vts:events",
    )
    assert res.reached is True
    assert res.status == "completed"


async def test_wait_returns_immediately_if_archived() -> None:
    # archived is a final state: nothing further will happen, so waiting on it
    # must return rather than block until timeout (vts-hdl).
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.archived)
    repo.tasks[t.id] = t

    res = await wait_for_task(
        task_id=t.id,
        until="done",
        timeout_seconds=5,
        user=user,
        repo=repo,
        redis=redis,
        events_channel="vts:events",
    )
    assert res.reached is True
    assert res.status == "archived"


async def test_wait_unblocks_on_archived_status_event() -> None:
    # A task archived while we wait must unblock the waiter via the SSE path too.
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.running)
    repo.tasks[t.id] = t

    async def publish_later():
        await asyncio.sleep(0.05)
        t.status = TaskStatus.archived
        await redis.publish("vts:events", {
            "user_id": user.id,
            "task_id": str(t.id),
            "event": "task_status",
            "data": {"status": "archived"},
        })

    asyncio.create_task(publish_later())
    res = await wait_for_task(
        task_id=t.id,
        until="done",
        timeout_seconds=2,
        user=user,
        repo=repo,
        redis=redis,
        events_channel="vts:events",
    )
    assert res.reached is True
    assert res.status == "archived"


async def test_wait_unblocks_on_task_status_event() -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.running)
    repo.tasks[t.id] = t

    async def publish_later():
        await asyncio.sleep(0.05)
        t.status = TaskStatus.completed
        await redis.publish("vts:events", {
            "user_id": user.id,
            "task_id": str(t.id),
            "event": "task_status",
            "data": {"status": "completed"},
        })

    asyncio.create_task(publish_later())
    res = await wait_for_task(
        task_id=t.id,
        until="done",
        timeout_seconds=2,
        user=user,
        repo=repo,
        redis=redis,
        events_channel="vts:events",
    )
    assert res.reached is True
    assert res.status == "completed"


async def test_wait_timeout_returns_reached_false() -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.running)
    repo.tasks[t.id] = t

    res = await wait_for_task(
        task_id=t.id,
        until="done",
        timeout_seconds=1,
        user=user,
        repo=repo,
        redis=redis,
        events_channel="vts:events",
    )
    assert res.reached is False
    assert res.status == "running"


async def test_wait_filters_other_users_events() -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    other = FakeUser(id=str(uuid.uuid4()), username="bob")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.running)
    repo.tasks[t.id] = t

    async def publish_noise():
        await asyncio.sleep(0.05)
        await redis.publish("vts:events", {
            "user_id": other.id,
            "task_id": str(t.id),
            "event": "task_status",
            "data": {"status": "completed"},
        })

    asyncio.create_task(publish_noise())
    res = await wait_for_task(
        task_id=t.id,
        until="done",
        timeout_seconds=1,
        user=user,
        repo=repo,
        redis=redis,
        events_channel="vts:events",
    )
    assert res.reached is False


async def test_wait_for_transcript_until(tmp_path) -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.running)
    repo.tasks[t.id] = t

    async def publish_phase():
        await asyncio.sleep(0.05)
        # Mirror what the pipeline emits at vts/pipeline/processor.py:1005
        await redis.publish("vts:events", {
            "user_id": user.id,
            "task_id": str(t.id),
            "event": "phase",
            "data": {"phase": "merge_transcript", "status": "done"},
        })

    asyncio.create_task(publish_phase())
    res = await wait_for_task(
        task_id=t.id,
        until="transcript",
        timeout_seconds=2,
        user=user,
        repo=repo,
        redis=redis,
        events_channel="vts:events",
    )
    assert res.reached is True


async def test_wait_for_summary_via_db_recheck(monkeypatch) -> None:
    """until=summary has no dedicated phase event — exercises the DB re-check loop."""
    import vts.mcp.tools as tools_mod
    monkeypatch.setattr(tools_mod, "_WAIT_POLL_INTERVAL_SECONDS", 0.05)

    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.running)
    repo.tasks[t.id] = t
    rec = repo.add_recording(t)

    async def mark_summary_ready():
        await asyncio.sleep(0.08)
        rec.summary_path = "/tmp/fake/summary.md"

    asyncio.create_task(mark_summary_ready())
    res = await wait_for_task(
        task_id=t.id,
        until="summary",
        timeout_seconds=2,
        user=user,
        repo=repo,
        redis=redis,
        events_channel="vts:events",
    )
    assert res.reached is True


async def test_wait_reads_readiness_from_the_recording_not_the_task() -> None:
    """The task has no content fields; only the recording's paths count."""
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    # The recording has only the transcript.
    t = FakeTask(
        id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x",
        status=TaskStatus.running,
    )
    repo.tasks[t.id] = t
    repo.add_recording(t, transcript_path="/tmp/rec/transcript.txt")

    ready = await wait_for_task(
        task_id=t.id, until="transcript", timeout_seconds=1,
        user=user, repo=repo, redis=redis, events_channel="vts:events",
    )
    assert ready.reached is True

    not_ready = await wait_for_task(
        task_id=t.id, until="summary", timeout_seconds=1,
        user=user, repo=repo, redis=redis, events_channel="vts:events",
    )
    assert not_ready.reached is False


async def test_wait_without_a_recording_is_not_ready() -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(
        id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x",
        status=TaskStatus.running,
    )
    repo.tasks[t.id] = t

    res = await wait_for_task(
        task_id=t.id, until="transcript", timeout_seconds=1,
        user=user, repo=repo, redis=redis, events_channel="vts:events",
    )
    assert res.reached is False


# A task deleted while it is waited on: every re-read of it finds nothing, and
# the wait answers the same 404 a wait on an unknown task does.


async def _wait_raises_deleted(t, user, repo, redis, timeout_seconds):
    from fastapi import HTTPException

    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(HTTPException) as caught:
        await wait_for_task(
            task_id=t.id, until="done", timeout_seconds=timeout_seconds,
            user=user, repo=repo, redis=redis, events_channel="vts:events",
        )
    assert caught.value.status_code == 404
    assert caught.value.detail == "Task was deleted"
    return loop.time() - started


async def test_wait_unblocks_on_deleted_event() -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.running)
    repo.tasks[t.id] = t

    async def delete_later():
        await asyncio.sleep(0.05)
        del repo.tasks[t.id]
        await redis.publish("vts:events", {
            "user_id": user.id, "task_id": str(t.id),
            "event": "task_status", "data": {"status": "deleted"},
        })

    asyncio.create_task(delete_later())
    elapsed = await _wait_raises_deleted(t, user, repo, redis, timeout_seconds=3)
    assert elapsed < 1.0


async def test_wait_answers_deleted_on_the_periodic_recheck(monkeypatch) -> None:
    import vts.mcp.tools as tools_mod
    monkeypatch.setattr(tools_mod, "_WAIT_POLL_INTERVAL_SECONDS", 0.05)

    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.running)
    repo.tasks[t.id] = t

    async def delete_later():
        await asyncio.sleep(0.08)
        del repo.tasks[t.id]

    asyncio.create_task(delete_later())
    elapsed = await _wait_raises_deleted(t, user, repo, redis, timeout_seconds=3)
    assert elapsed < 1.0


async def test_wait_answers_deleted_at_the_timeout() -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.running)
    repo.tasks[t.id] = t

    async def delete_later():
        await asyncio.sleep(0.3)
        del repo.tasks[t.id]

    asyncio.create_task(delete_later())
    await _wait_raises_deleted(t, user, repo, redis, timeout_seconds=1)


async def test_wait_answers_deleted_when_an_event_rereads_nothing() -> None:
    """A terminal event whose re-read finds the task gone (deleted right
    after it finished)."""
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    redis = FakeRedisWithPubSub()
    t = FakeTask(id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_url="x", status=TaskStatus.running)
    repo.tasks[t.id] = t

    async def finish_and_delete():
        await asyncio.sleep(0.05)
        del repo.tasks[t.id]
        await redis.publish("vts:events", {
            "user_id": user.id, "task_id": str(t.id),
            "event": "task_status", "data": {"status": "completed"},
        })

    asyncio.create_task(finish_and_delete())
    await _wait_raises_deleted(t, user, repo, redis, timeout_seconds=3)


async def test_wait_ends_when_redis_takes_no_subscription(monkeypatch) -> None:
    """A silent Redis held the call for good, its `timeout_seconds` included;
    unsubscribing on the way out would hang on it once more."""
    class _Silent:
        closed = False

        async def subscribe(self, channel):
            await asyncio.Event().wait()

        unsubscribe = subscribe

        async def close(self):
            self.closed = True

    pubsub = _Silent()
    redis = FakeRedisWithPubSub()
    redis.pubsub = lambda: pubsub
    monkeypatch.setattr(outage_mod, "_ANSWER_LIMIT_S", 0.05)
    waiting = asyncio.ensure_future(wait_for_task(
        task_id=uuid.uuid4(), until="done", timeout_seconds=1,
        user=FakeUser(id=str(uuid.uuid4()), username="alice"), repo=FakeRepo(),
        redis=redis, events_channel="vts:events",
    ))
    # Not `wait_for`: it would wait for a clean-up that hangs.
    done, _pending = await asyncio.wait({waiting}, timeout=2)
    waiting.cancel()
    assert done, "the call hangs"
    with pytest.raises(RedisTimeoutError):
        waiting.result()
    assert pubsub.closed
