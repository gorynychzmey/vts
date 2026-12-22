"""What the recording page reads about a run's deliveries, and the events that
tell an open page to read it again (vts-zhg6)."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest

from tests.test_rerun_lifecycle import (  # noqa: F401 - autouse fixtures
    BASE_OPTIONS,
    USER_ID,
    _no_embeddings,
    _processor,
    _RecordingRedis,
    _seed,
    _stage,
    _start,
    _targets,
    _wire_redis,
)
from vts.db.models import DeliveryAttempt, Task, TaskStatus, User, utcnow
from vts.db.repo import Repo


async def _attempt(factory, run_id, target_id, *, variant="summary", **outcome) -> uuid.UUID:
    async with factory() as session:
        repo = Repo(session)
        row = await repo.create_delivery_attempt(
            task_id=run_id, target_id=target_id, adapter="webhook", variant=variant,
            max_attempts=3, next_attempt_at=datetime.now(timezone.utc),
        )
        if outcome.get("delivered"):
            await repo.record_delivery_result(row.id, external_id="d1", external_url=outcome["delivered"])
        if "error" in outcome:
            dead = outcome.get("dead", False)
            await repo.record_delivery_failure(
                row.id, last_error=outcome["error"], dead=dead,
                next_attempt_at=None if dead else utcnow(),
            )
        if outcome.get("parked"):
            await repo.park_delivery_for_adapter(row.id, next_attempt_at=utcnow())
        await session.commit()
        return row.id


class _Bus(_RecordingRedis):
    def events(self) -> list[dict]:
        return [m for _channel, m in self.published if isinstance(m, dict) and m.get("event") == "delivery"]


@pytest.fixture
def redis(authed_app):
    app, _factory = authed_app
    fake = _Bus()
    app.state.redis = fake
    return fake


@pytest.mark.asyncio
async def test_runs_of_a_recording_say_what_became_of_each_delivery(client, authed_app, tmp_path):
    _app, factory = authed_app
    run_id, rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Notes app", "Team share", "Wiki", "Archive"])
    secret = "DeliveryError: 401 Unauthorized for https://user:hunter2@dav.example.invalid/x"
    await _attempt(factory, run_id, ids["Notes app"], delivered="https://docs.example.invalid/d1")
    await _attempt(factory, run_id, ids["Team share"])
    await _attempt(factory, run_id, ids["Wiki"], error="ConnectError: refused")
    await _attempt(factory, run_id, ids["Archive"], parked=True)
    await _attempt(factory, run_id, ids["Team share"], error=secret, dead=True)
    await _attempt(factory, run_id, None, error="RuntimeError: boom", dead=True)

    resp = await client.get(f"/api/recordings/{rec_id}/runs")

    assert resp.status_code == 200, resp.text
    [run] = resp.json()
    got = [
        {k: v for k, v in d.items() if k not in ("id", "target_id")}
        for d in run["deliveries"]
    ]

    def one(name, state, error_code=None, url=None, retryable=False):
        return {"target_name": name, "variant": "summary", "state": state, "error_code": error_code,
                "external_url": url, "retryable": retryable}

    assert got == [
        one("Notes app", "delivered", url="https://docs.example.invalid/d1"),
        one("Team share", "sending"),
        one("Wiki", "retrying", "unreachable"),
        one("Archive", "waiting"),
        one("Team share", "failed", "unauthorized", retryable=True),
        # Its destination was deleted: there is nowhere to try again.
        one(None, "failed", "unknown"),
    ]
    assert run["deliveries"][0]["target_id"] == str(ids["Notes app"])
    assert "hunter2" not in resp.text


@pytest.mark.asyncio
async def test_a_run_without_deliveries_lists_none(client, authed_app, tmp_path):
    _app, factory = authed_app
    _run_id, rec_id = await _seed(factory, tmp_path / "art")
    [run] = (await client.get(f"/api/recordings/{rec_id}/runs")).json()
    assert run["deliveries"] == []


@pytest.mark.asyncio
async def test_retry_announces_the_change_to_open_pages(client, authed_app, tmp_path, redis):
    _app, factory = authed_app
    run_id, rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Wiki"])
    await _attempt(factory, run_id, ids["Wiki"], error="DeliveryError: x", dead=True)

    resp = await client.post(f"/api/tasks/{run_id}/deliveries/retry", json={"target_id": str(ids["Wiki"])})

    assert resp.json() == {"reset": 1}
    assert redis.events() == [{
        "user_id": str(USER_ID), "task_id": str(run_id), "event": "delivery",
        "data": {"recording_id": str(rec_id)},
    }]


async def _two_failed_results(factory, run_id, target_id) -> dict[str, uuid.UUID]:
    """The summary and the raw text, both failed on the way to one destination."""
    return {
        variant: await _attempt(factory, run_id, target_id, variant=variant,
                                error="DeliveryError: x", dead=True)
        for variant in ("summary", "raw")
    }


async def _statuses(factory, ids: dict[str, uuid.UUID]) -> dict[str, str]:
    async with factory() as session:
        return {
            variant: (await session.get(DeliveryAttempt, row_id)).status.value
            for variant, row_id in ids.items()
        }


@pytest.mark.asyncio
async def test_a_retry_can_name_one_delivery(client, authed_app, tmp_path, redis):
    """Another result to the same destination may have arrived with a later run
    by now: trying one again must not send that one twice."""
    _app, factory = authed_app
    run_id, _rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Wiki"])
    rows = await _two_failed_results(factory, run_id, ids["Wiki"])

    resp = await client.post(
        f"/api/tasks/{run_id}/deliveries/retry", json={"delivery_id": str(rows["raw"])}
    )

    assert (resp.status_code, resp.json()) == (200, {"reset": 1})
    assert await _statuses(factory, rows) == {"summary": "dead", "raw": "pending"}


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [False, True], ids=["whole task", "destination"])
async def test_the_wider_retries_still_work(client, authed_app, tmp_path, redis, named):
    _app, factory = authed_app
    run_id, _rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Wiki"])
    rows = await _two_failed_results(factory, run_id, ids["Wiki"])

    resp = await client.post(
        f"/api/tasks/{run_id}/deliveries/retry",
        json={"target_id": str(ids["Wiki"])} if named else {},
    )

    assert (resp.status_code, resp.json()) == (200, {"reset": 2})
    assert await _statuses(factory, rows) == {"summary": "pending", "raw": "pending"}


@pytest.mark.asyncio
async def test_a_delivery_of_another_task_is_not_retried(client, authed_app, tmp_path, redis):
    _app, factory = authed_app
    root = tmp_path / "art"
    run_id, _rec_id = await _seed(factory, root)
    ids = await _targets(factory, ["Wiki"])
    async with factory() as session:
        stranger = User(id=uuid.uuid4(), username="stranger")
        session.add(stranger)
        await session.flush()
        other = Task(id=uuid.uuid4(), user_id=stranger.id, source_url="http://x", options={},
                     artifact_dir=str(root / "other"), status=TaskStatus.completed)
        session.add(other)
        await session.commit()
    row = await _attempt(factory, other.id, ids["Wiki"], error="DeliveryError: x", dead=True)

    resp = await client.post(
        f"/api/tasks/{run_id}/deliveries/retry", json={"delivery_id": str(row)}
    )

    assert (resp.status_code, resp.json()) == (200, {"reset": 0})
    assert await _statuses(factory, {"other": row}) == {"other": "dead"}
    assert redis.events() == []


@pytest.mark.asyncio
async def test_a_retry_with_nothing_to_revive_announces_nothing(client, authed_app, tmp_path, redis):
    _app, factory = authed_app
    run_id, _rec_id = await _seed(factory, tmp_path / "art")
    resp = await client.post(f"/api/tasks/{run_id}/deliveries/retry", json={})
    assert resp.json() == {"reset": 0}
    assert redis.events() == []


@pytest.mark.asyncio
async def test_mcp_retry_wakes_the_consumer_and_announces(authed_app, tmp_path, monkeypatch):
    from fastmcp import Client

    import vts.mcp.tools_registry.delivery as delivery_mod
    from vts.core.config import Settings
    from vts.mcp.server import build_mcp_server

    _app, factory = authed_app
    run_id, rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Wiki"])
    await _attempt(factory, run_id, ids["Wiki"], error="DeliveryError: x", dead=True)
    fake = _Bus()
    fake.aclose = lambda: _nothing()
    settings = Settings(artifacts_root=tmp_path / "art", redis_prefix="test:")

    async def _auth(_session):
        from types import SimpleNamespace

        return SimpleNamespace(id=str(USER_ID), username="tester"), settings

    monkeypatch.setattr(delivery_mod, "mcp_authenticate", _auth)
    monkeypatch.setattr(delivery_mod, "get_db_session_factory", lambda: factory)
    monkeypatch.setattr(delivery_mod, "make_redis", lambda _url: fake)

    async with Client(build_mcp_server()) as mcp:
        answer = await mcp.call_tool("retry_delivery", {"task_id": str(run_id)})

    assert answer.structured_content == {"reset": 1}
    assert [channel for channel, _m in fake.published] == ["test:delivery:notify", "test:events"]
    assert fake.events()[0]["data"] == {"recording_id": str(rec_id)}


@pytest.mark.asyncio
async def test_a_retry_stands_when_redis_is_away(client, authed_app, tmp_path):
    app, factory = authed_app

    class _Away:
        async def publish(self, *_args):
            raise ConnectionError("redis is away")

    app.state.redis = _Away()
    run_id, _rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Wiki"])
    await _attempt(factory, run_id, ids["Wiki"], error="DeliveryError: x", dead=True)

    resp = await client.post(f"/api/tasks/{run_id}/deliveries/retry", json={})

    assert (resp.status_code, resp.json()) == (200, {"reset": 1})


async def _nothing() -> None:
    return None


@pytest.mark.asyncio
async def test_the_consumer_announces_the_outcome(authed_app, tmp_path):
    from vts.core.config import get_settings
    from vts.delivery.consumer import delivery_tick

    _app, factory = authed_app
    run_id, rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Wiki"])
    # No "webhook" adapter is installed: the row parks.
    await _attempt(factory, run_id, ids["Wiki"])
    bus = _RecordingBus()

    assert await delivery_tick(factory, get_settings(), datetime.now(timezone.utc), bus) == 1

    assert bus.events == [{
        "user_id": str(USER_ID), "task_id": str(run_id), "event": "delivery",
        "data": {"recording_id": str(rec_id)},
    }]


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["publishing", "reading the run"])
async def test_a_failed_announcement_does_not_strand_the_rest_of_the_batch(
    authed_app, tmp_path, monkeypatch, broken
):
    """The whole batch is claimed before the first row is worked on. A row left
    behind would stay "delivering" until the reaper finds it."""
    from vts.core.config import get_settings
    from vts.delivery import consumer

    _app, factory = authed_app
    run_id, _rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Wiki"])
    # No "webhook" adapter is installed: each row that is worked on parks.
    rows = {
        variant: await _attempt(factory, run_id, ids["Wiki"], variant=variant)
        for variant in ("summary", "raw", "redacted")
    }
    bus = _RecordingBus()

    async def away(**_kwargs):
        raise ConnectionError("redis is away")

    def unreadable(_task):
        raise RuntimeError("the run cannot be read")

    if broken == "publishing":
        monkeypatch.setattr(bus, "publish_event", away)
    else:
        monkeypatch.setattr(consumer.AnnouncedRun, "of", unreadable)

    ran = await consumer.delivery_tick(factory, get_settings(), datetime.now(timezone.utc), bus)

    assert ran == 3
    assert await _statuses(factory, rows) == dict.fromkeys(rows, "waiting_adapter")
    assert bus.events == []


class _RecordingBus:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def publish_event(self, **kwargs) -> None:
        self.events.append(kwargs)


@pytest.mark.asyncio
async def test_queuing_deliveries_announces_them(authed_app, tmp_path, monkeypatch):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    ids = await _targets(factory, ["Wiki"])
    options = {**BASE_OPTIONS, "delivery": [{"deliver_to": str(ids["Wiki"])}]}
    run = await _start(factory, rec_id, options=options, start_stage=_stage("delivery"), resend=True)
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: [])
    processor = _processor(factory, tmp_path, monkeypatch)
    processor.redis = _RecordingRedis()

    await processor.process_task(run.id)

    announced = [e for e in processor.bus.events if e["event"] == "delivery"]
    assert announced == [{
        "user_id": str(USER_ID), "task_id": str(run.id), "event": "delivery",
        "data": {"recording_id": str(rec_id)},
    }]
