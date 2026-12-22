"""The edit lock on an unfinished run (vts-6ybt, Stage 3b).

The reprocess dialog edits an unfinished run in place. While it is open it
holds a lock on the run, kept alive by a heartbeat: the worker does not
dequeue a locked queued run, and a second dialog is refused with
`being_edited`. A lock that is not renewed expires on its own, so a closed
browser tab never strands a queued run.
"""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command

from tests._db import TEST_DATABASE_URL
from tests.conftest import _TEST_USER_ID
from tests.test_migration_0036_chain import _alembic_config, _reset_schema, _sql

USER = uuid.UUID(_TEST_USER_ID)
T0 = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)


class _CapturingRedis:
    """Enough for RedisBus; keeps every publish, by channel."""

    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        self.published: list[tuple[str, str]] = []

    async def publish(self, channel, message) -> int:
        self.published.append((str(channel), message))
        return 0

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None) -> None:
        self.store[key] = value

    async def setex(self, key, ttl, value) -> None:
        self.store[key] = value

    async def delete(self, *keys) -> None:
        for key in keys:
            self.store.pop(key, None)

    async def exists(self, *keys) -> int:
        return sum(1 for key in keys if key in self.store)

    def status_events(self) -> list[tuple[str, dict]]:
        out = []
        for channel, message in self.published:
            if channel.endswith("events"):
                payload = json.loads(message)
                if payload.get("event") == "task_status":
                    out.append((payload["task_id"], payload["data"]))
        return out

    def queue_notifies(self) -> int:
        return sum(1 for channel, _ in self.published if channel.endswith("queue:notify"))


@pytest.fixture(autouse=True)
def _tmp_artifacts(monkeypatch, tmp_path):
    monkeypatch.setenv("VTS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))


@pytest.fixture
def clock(monkeypatch):
    """The endpoints read the time through `edit_lock.current_time`."""
    now = {"t": T0}
    monkeypatch.setattr("vts.services.edit_lock.current_time", lambda: now["t"])
    return now


@pytest.fixture
def redis(authed_app):
    app, _factory = authed_app
    fake = _CapturingRedis()
    app.state.redis = fake
    return fake


def _bus(fake):
    from vts.core.config import get_settings
    from vts.services.redis_bus import RedisBus

    return RedisBus(fake, get_settings())


async def _run(factory, *, status="queued", user_id=USER, created_at=None, **cols) -> uuid.UUID:
    """A run of its own recording, with `status` and any lock columns."""
    from vts.db.models import Recording, Task, TaskStatus

    async with factory() as session:
        rec = Recording(user_id=user_id, artifact_dir=f"/a/{uuid.uuid4()}")
        session.add(rec)
        await session.flush()
        task = Task(
            id=uuid.uuid4(), user_id=user_id, source_url="file://a.m4a", options={},
            artifact_dir=rec.artifact_dir, status=TaskStatus(status), recording_id=rec.id,
            **({"created_at": created_at} if created_at else {}), **cols,
        )
        session.add(task)
        await session.commit()
        return task.id


async def _task(factory, task_id):
    from vts.db.models import Task

    async with factory() as session:
        return await session.get(Task, task_id)


async def _dequeue(factory, now):
    from vts.db.repo import Repo

    async with factory() as session:
        got = await Repo(session).dequeue_task(now=now)
        await session.commit()
        return got


async def _acquire(factory, task_id, now, bus=None):
    from vts.services import edit_lock

    async with factory() as session:
        task = await _task_in(session, task_id)
        lock = await edit_lock.acquire(session, bus, task, now=now)
        await session.commit()
        return lock


async def _task_in(session, task_id):
    from vts.db.models import Task

    return await session.get(Task, task_id)


def _at(body_value: str) -> datetime:
    return datetime.fromisoformat(body_value)


# --- the worker skips a locked queued run ---------------------------------------


@pytest.mark.asyncio
async def test_locked_queued_task_is_not_dequeued(authed_app):
    _app, factory = authed_app
    older = await _run(factory, created_at=T0 - timedelta(hours=2))
    younger = await _run(factory, created_at=T0 - timedelta(hours=1))
    await _acquire(factory, older, T0)

    # The locked oldest run does not hold up the one behind it.
    assert await _dequeue(factory, T0 + timedelta(seconds=1)) == younger
    assert await _dequeue(factory, T0 + timedelta(seconds=1)) is None
    assert (await _task(factory, older)).status.value == "queued"


@pytest.mark.asyncio
async def test_expired_lock_lets_the_worker_take_it(authed_app):
    """Review Focus 1: the tab closes while the dialog holds the lock on a
    queued run. Nobody releases it; after 120 s the worker takes the run."""
    _app, factory = authed_app
    run = await _run(factory, created_at=T0 - timedelta(hours=1))
    lock = await _acquire(factory, run, T0)
    assert lock.expires_at == T0 + timedelta(seconds=120)

    assert await _dequeue(factory, T0 + timedelta(seconds=119)) is None
    assert await _dequeue(factory, T0 + timedelta(seconds=120)) is None
    assert await _dequeue(factory, T0 + timedelta(seconds=121)) == run
    assert (await _task(factory, run)).status.value == "running"


# --- acquire / release over the API ------------------------------------------


@pytest.mark.asyncio
async def test_second_acquire_is_being_edited(authed_app, client, redis, clock):
    _app, factory = authed_app
    run = await _run(factory)

    first = await client.post(f"/api/tasks/{run}/edit-lock")
    assert first.status_code == 200, first.text
    body = first.json()
    assert set(body) == {
        "token", "expires_at", "mode", "options", "base", "pending_start_stage", "resend", "position",
    }
    assert body["mode"] == "queued"
    assert _at(body["expires_at"]) == T0 + timedelta(seconds=120)
    stored = await _task(factory, run)
    assert stored.edit_lock_token == uuid.UUID(body["token"])
    assert stored.edit_lock_until == T0 + timedelta(seconds=120)

    clock["t"] = T0 + timedelta(seconds=119)
    second = await client.post(f"/api/tasks/{run}/edit-lock")
    assert second.status_code == 409
    assert second.json()["detail"] == "being_edited"
    assert (await _task(factory, run)).edit_lock_token == uuid.UUID(body["token"])

    # An expired lock is taken over by the next dialog.
    clock["t"] = T0 + timedelta(seconds=121)
    third = await client.post(f"/api/tasks/{run}/edit-lock")
    assert third.status_code == 200, third.text
    assert third.json()["token"] != body["token"]
    assert _at(third.json()["expires_at"]) == T0 + timedelta(seconds=241)


@pytest.mark.asyncio
async def test_acquire_after_release_succeeds(authed_app, client, redis, clock):
    """Review Focus 3: two tabs; the second retries after the first closes."""
    _app, factory = authed_app
    run = await _run(factory)
    first = (await client.post(f"/api/tasks/{run}/edit-lock")).json()
    assert (await client.post(f"/api/tasks/{run}/edit-lock")).status_code == 409

    released = await client.request(
        "DELETE", f"/api/tasks/{run}/edit-lock", json={"token": first["token"]},
    )
    assert released.status_code == 204
    stored = await _task(factory, run)
    assert stored.edit_lock_token is None
    assert stored.edit_lock_until is None
    assert stored.status.value == "queued"

    again = await client.post(f"/api/tasks/{run}/edit-lock")
    assert again.status_code == 200, again.text
    assert again.json()["token"] != first["token"]


@pytest.mark.asyncio
async def test_release_with_a_wrong_token_is_lock_lost_and_keeps_the_lock(
    authed_app, client, redis, clock,
):
    _app, factory = authed_app
    run = await _run(factory)
    held = (await client.post(f"/api/tasks/{run}/edit-lock")).json()

    resp = await client.request(
        "DELETE", f"/api/tasks/{run}/edit-lock", json={"token": str(uuid.uuid4())},
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "lock_lost"
    stored = await _task(factory, run)
    assert stored.edit_lock_token == uuid.UUID(held["token"])
    assert stored.edit_lock_until == T0 + timedelta(seconds=120)


@pytest.mark.asyncio
async def test_release_of_an_own_expired_lock_nobody_took_clears_it(
    authed_app, client, redis, clock,
):
    _app, factory = authed_app
    run = await _run(factory)
    held = (await client.post(f"/api/tasks/{run}/edit-lock")).json()

    clock["t"] = T0 + timedelta(seconds=300)
    resp = await client.request(
        "DELETE", f"/api/tasks/{run}/edit-lock", json={"token": held["token"]},
    )
    assert resp.status_code == 204
    stored = await _task(factory, run)
    assert stored.edit_lock_token is None
    assert stored.edit_lock_until is None


# --- heartbeat ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_heartbeat_extends_and_wrong_token_is_lock_lost(authed_app, client, redis, clock):
    _app, factory = authed_app
    run = await _run(factory)
    held = (await client.post(f"/api/tasks/{run}/edit-lock")).json()

    clock["t"] = T0 + timedelta(seconds=30)
    beat = await client.put(f"/api/tasks/{run}/edit-lock", json={"token": held["token"]})
    assert beat.status_code == 200, beat.text
    assert set(beat.json()) == {"expires_at"}
    assert _at(beat.json()["expires_at"]) == T0 + timedelta(seconds=150)
    assert (await _task(factory, run)).edit_lock_until == T0 + timedelta(seconds=150)

    wrong = await client.put(f"/api/tasks/{run}/edit-lock", json={"token": str(uuid.uuid4())})
    assert wrong.status_code == 409
    assert wrong.json()["detail"] == "lock_lost"
    assert (await _task(factory, run)).edit_lock_until == T0 + timedelta(seconds=150)

    # Too late: the lock expired, so the heartbeat does not revive it.
    clock["t"] = T0 + timedelta(seconds=151)
    late = await client.put(f"/api/tasks/{run}/edit-lock", json={"token": held["token"]})
    assert late.status_code == 409
    assert late.json()["detail"] == "lock_lost"
    assert (await _task(factory, run)).edit_lock_until == T0 + timedelta(seconds=150)


# --- the run paused for the dialog --------------------------------------------


@pytest.mark.asyncio
async def test_release_without_changes_unpauses_a_task_paused_for_edit(
    authed_app, client, redis, clock,
):
    _app, factory = authed_app
    run = await _run(factory, status="paused", paused_for_edit=True)
    rec_id = str((await _task(factory, run)).recording_id)
    redis.store[f"{_bus(redis).settings.redis_prefix}task:{run}:pause"] = b"1"
    held = (await client.post(f"/api/tasks/{run}/edit-lock")).json()
    assert held["mode"] == "paused"

    resp = await client.request(
        "DELETE", f"/api/tasks/{run}/edit-lock", json={"token": held["token"], "changed": False},
    )
    assert resp.status_code == 204
    stored = await _task(factory, run)
    assert stored.status.value == "queued"
    assert stored.paused_for_edit is False
    assert stored.edit_lock_token is None
    assert stored.edit_lock_until is None
    assert redis.store == {}
    assert redis.status_events() == [(str(run), {"status": "queued", "recording_id": rec_id})]
    assert redis.queue_notifies() == 1


@pytest.mark.asyncio
async def test_release_leaves_a_run_the_user_paused_paused(authed_app, client, redis, clock):
    _app, factory = authed_app
    run = await _run(factory, status="paused")
    held = (await client.post(f"/api/tasks/{run}/edit-lock")).json()

    resp = await client.request(
        "DELETE", f"/api/tasks/{run}/edit-lock", json={"token": held["token"]},
    )
    assert resp.status_code == 204
    stored = await _task(factory, run)
    assert stored.status.value == "paused"
    assert stored.edit_lock_token is None
    assert redis.status_events() == []
    assert redis.queue_notifies() == 0


@pytest.mark.asyncio
async def test_release_with_changes_does_not_unpause(authed_app, client, redis, clock):
    _app, factory = authed_app
    run = await _run(factory, status="paused", paused_for_edit=True)
    held = (await client.post(f"/api/tasks/{run}/edit-lock")).json()

    resp = await client.request(
        "DELETE", f"/api/tasks/{run}/edit-lock", json={"token": held["token"], "changed": True},
    )
    assert resp.status_code == 204
    stored = await _task(factory, run)
    assert stored.status.value == "paused"
    assert stored.paused_for_edit is False
    assert stored.edit_lock_token is None
    assert redis.status_events() == []
    assert redis.queue_notifies() == 0


@pytest.mark.asyncio
async def test_release_does_not_requeue_a_run_being_deleted(authed_app, client, redis, clock):
    from vts.db.models import Task

    _app, factory = authed_app
    run = await _run(factory, status="paused", paused_for_edit=True)
    held = (await client.post(f"/api/tasks/{run}/edit-lock")).json()
    async with factory() as session:
        task = await session.get(Task, run)
        task.options = {"delete_requested": True}
        await session.commit()

    resp = await client.request(
        "DELETE", f"/api/tasks/{run}/edit-lock", json={"token": held["token"]},
    )
    assert resp.status_code == 204
    stored = await _task(factory, run)
    assert stored.status.value == "paused"
    assert stored.edit_lock_token is None
    assert redis.status_events() == []


@pytest.mark.asyncio
async def test_expired_lock_leaves_a_paused_for_edit_task_paused(authed_app, client, redis, clock):
    _app, factory = authed_app
    run = await _run(factory, status="paused", paused_for_edit=True)
    assert (await client.post(f"/api/tasks/{run}/edit-lock")).status_code == 200

    assert await _dequeue(factory, T0 + timedelta(seconds=121)) is None
    stored = await _task(factory, run)
    assert stored.status.value == "paused"
    assert stored.paused_for_edit is True
    assert redis.status_events() == []

    # A later dialog opens on it as a paused run.
    clock["t"] = T0 + timedelta(seconds=121)
    again = await client.post(f"/api/tasks/{run}/edit-lock")
    assert again.status_code == 200, again.text
    assert again.json()["mode"] == "paused"


@pytest.mark.asyncio
async def test_resume_clears_paused_for_edit(authed_app, client, redis, clock):
    """After the lock expired the user presses Resume. A stale flag would let a
    later dialog's release unpause a run the user paused deliberately."""
    _app, factory = authed_app
    run = await _run(factory, status="paused", paused_for_edit=True)

    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run)]})
    assert resp.json()["results"] == {str(run): "queued"}
    stored = await _task(factory, run)
    assert stored.status.value == "queued"
    assert stored.paused_for_edit is False


# --- which runs can be locked ----------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("status,mode", [
    ("queued", "queued"),
    ("running", "running"),
    ("waiting", "running"),
    ("paused", "paused"),
    ("awaiting_input", "paused"),
    ("failed", "paused"),
])
async def test_acquire_mode_follows_the_status(authed_app, client, redis, clock, status, mode):
    _app, factory = authed_app
    run = await _run(factory, status=status)

    resp = await client.post(f"/api/tasks/{run}/edit-lock")
    assert resp.status_code == 200, resp.text
    assert resp.json()["mode"] == mode
    # Taking the lock changes nothing else: a running run keeps running.
    stored = await _task(factory, run)
    assert stored.status.value == status
    assert stored.paused_for_edit is False
    assert redis.published == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["completed", "canceled", "archived"])
async def test_acquire_refused_for_completed(authed_app, client, redis, clock, status):
    _app, factory = authed_app
    run = await _run(factory, status=status)

    resp = await client.post(f"/api/tasks/{run}/edit-lock")
    assert resp.status_code == 409
    assert resp.json()["detail"] == "not_editable"
    stored = await _task(factory, run)
    assert stored.edit_lock_token is None
    assert stored.edit_lock_until is None


@pytest.mark.asyncio
async def test_acquire_refused_for_a_run_being_deleted(authed_app, client, redis, clock):
    from vts.db.models import Task

    _app, factory = authed_app
    run = await _run(factory, status="paused")
    async with factory() as session:
        task = await session.get(Task, run)
        task.options = {"delete_requested": True}
        await session.commit()

    resp = await client.post(f"/api/tasks/{run}/edit-lock")
    assert resp.status_code == 409
    assert resp.json()["detail"] == "being_deleted"
    assert (await _task(factory, run)).edit_lock_token is None


# --- ownership and secrecy ------------------------------------------------------


@pytest.mark.asyncio
async def test_other_users_task_is_404(authed_app, client, redis, clock):
    from vts.db.models import User

    _app, factory = authed_app
    other = uuid.uuid4()
    async with factory() as session:
        session.add(User(id=other, username="someone-else"))
        await session.commit()
    run = await _run(factory, user_id=other)

    assert (await client.post(f"/api/tasks/{run}/edit-lock")).status_code == 404
    token = {"token": str(uuid.uuid4())}
    assert (await client.put(f"/api/tasks/{run}/edit-lock", json=token)).status_code == 404
    assert (
        await client.request("DELETE", f"/api/tasks/{run}/edit-lock", json=token)
    ).status_code == 404
    stored = await _task(factory, run)
    assert stored.edit_lock_token is None
    assert stored.edit_lock_until is None


@pytest.mark.asyncio
async def test_the_token_is_returned_only_to_its_holder(authed_app, client, redis, clock):
    _app, factory = authed_app
    run = await _run(factory)
    token = (await client.post(f"/api/tasks/{run}/edit-lock")).json()["token"]

    single = await client.get(f"/api/tasks/{run}")
    assert single.status_code == 200, single.text
    assert token not in single.text
    listed = await client.get("/api/tasks")
    assert listed.status_code == 200, listed.text
    assert token not in listed.text


# --- a token the page made (its POST may be answered after it is gone) -----------

MINE = "5e0c9a52-6a55-4a6e-9a53-0f7f3c1f0001"
OTHER = "5e0c9a52-6a55-4a6e-9a53-0f7f3c1f0002"


@pytest.mark.asyncio
async def test_a_client_made_token_is_the_locks_and_releases_it(authed_app, client, redis, clock):
    _app, factory = authed_app
    run = await _run(factory)

    taken = await client.post(f"/api/tasks/{run}/edit-lock", json={"token": MINE})

    assert taken.status_code == 200, taken.text
    body = taken.json()
    assert (body["token"], body["mode"]) == (MINE, "queued")
    assert _at(body["expires_at"]) == T0 + timedelta(seconds=120)
    assert (await _task(factory, run)).edit_lock_token == uuid.UUID(MINE)
    # The page never read that answer: it releases the lock it asked for.
    released = await client.request(
        "DELETE", f"/api/tasks/{run}/edit-lock", json={"token": MINE},
    )
    assert released.status_code == 204, released.text
    stored = await _task(factory, run)
    assert (stored.edit_lock_token, stored.edit_lock_until) == (None, None)


@pytest.mark.asyncio
async def test_the_same_token_again_renews_the_lock_and_another_is_being_edited(
    authed_app, client, redis, clock,
):
    _app, factory = authed_app
    run = await _run(factory, status="paused", paused_for_edit=True)
    await client.post(f"/api/tasks/{run}/edit-lock", json={"token": MINE})

    clock["t"] = T0 + timedelta(seconds=50)
    again = await client.post(f"/api/tasks/{run}/edit-lock", json={"token": MINE})
    assert again.status_code == 200, again.text
    body = again.json()
    assert (body["token"], body["mode"]) == (MINE, "paused")
    assert _at(body["expires_at"]) == T0 + timedelta(seconds=170)

    for refused_body in ({"json": {"token": OTHER}}, {"json": {}}, {}):
        refused = await client.post(f"/api/tasks/{run}/edit-lock", **refused_body)
        assert (refused.status_code, refused.json()) == (409, {"detail": "being_edited"})
    stored = await _task(factory, run)
    assert stored.edit_lock_token == uuid.UUID(MINE)
    assert stored.edit_lock_until == T0 + timedelta(seconds=170)
    assert stored.paused_for_edit is True


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"token": None}])
async def test_a_body_without_a_token_gets_one(authed_app, client, redis, clock, body):
    _app, factory = authed_app
    run = await _run(factory)
    taken = await client.post(f"/api/tasks/{run}/edit-lock", json=body)
    assert taken.status_code == 200, taken.text
    assert (await _task(factory, run)).edit_lock_token == uuid.UUID(taken.json()["token"])


@pytest.mark.asyncio
async def test_a_malformed_token_is_422_and_locks_nothing(authed_app, client, redis, clock):
    _app, factory = authed_app
    run = await _run(factory)
    refused = await client.post(f"/api/tasks/{run}/edit-lock", json={"token": "mine"})
    assert refused.status_code == 422
    assert (await _task(factory, run)).edit_lock_token is None


@pytest.mark.asyncio
async def test_a_client_made_token_stays_between_the_page_and_the_server(
    authed_app, client, redis, clock, caplog,
):
    import logging

    _app, factory = authed_app
    run = await _run(factory)
    with caplog.at_level(logging.DEBUG):
        for _ in range(2):
            taken = await client.post(f"/api/tasks/{run}/edit-lock", json={"token": MINE})
            assert taken.json()["token"] == MINE
        refused = await client.post(f"/api/tasks/{run}/edit-lock", json={"token": OTHER})
        single = await client.get(f"/api/tasks/{run}")
        listed = await client.get("/api/tasks")
        await client.request("DELETE", f"/api/tasks/{run}/edit-lock", json={"token": MINE})

    assert (single.status_code, listed.status_code) == (200, 200)
    for text in (refused.text, single.text, listed.text, str(redis.published)):
        assert MINE not in text
    # SQL echoed at debug level shows bound parameters; nothing else may.
    ours = [r.getMessage() for r in caplog.records if not r.name.startswith("sqlalchemy")]
    assert not [line for line in ours if MINE in line]


# --- migration 0046 ------------------------------------------------------------------


def _columns() -> dict[str, dict]:
    rows = _sql([(
        "SELECT column_name, data_type, is_nullable, column_default "
        "FROM information_schema.columns WHERE table_name = 'tasks' "
        "AND column_name IN ('edit_lock_until', 'edit_lock_token', 'paused_for_edit', 'pending_edit')",
        {},
    )])
    return {r["column_name"]: r for r in rows}


def test_upgrade_downgrade_0046(monkeypatch):
    monkeypatch.setenv("VTS_DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("VTS_ENVIRONMENT", "dev")
    monkeypatch.delenv("VTS_ALLOW_PROD_MIGRATIONS", raising=False)
    _reset_schema()
    cfg = _alembic_config()
    task_id = uuid.uuid4()
    try:
        command.upgrade(cfg, "0045b_recordings_run_input")
        _sql([
            ("INSERT INTO users (id, username, created_at) VALUES (:u, 'mig', now())", {"u": USER}),
            ("INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
             "created_at, updated_at) VALUES (:t, :u, 'x', 'paused', '/a', '{}', now(), now())",
             {"t": task_id, "u": USER}),
        ])
        command.upgrade(cfg, "head")
        cols = _columns()
        assert {k: (v["data_type"], v["is_nullable"]) for k, v in cols.items()} == {
            "edit_lock_until": ("timestamp with time zone", "YES"),
            "edit_lock_token": ("uuid", "YES"),
            "paused_for_edit": ("boolean", "NO"),
            "pending_edit": ("json", "YES"),
        }
        assert cols["paused_for_edit"]["column_default"] == "false"
        # The existing run got the defaults.
        assert _sql([(
            "SELECT edit_lock_until, edit_lock_token, paused_for_edit, pending_edit "
            "FROM tasks WHERE id = :t", {"t": task_id},
        )]) == [{
            "edit_lock_until": None, "edit_lock_token": None,
            "paused_for_edit": False, "pending_edit": None,
        }]

        command.downgrade(cfg, "0045b_recordings_run_input")
        assert _columns() == {}
        assert _sql([("SELECT status FROM tasks WHERE id = :t", {"t": task_id})]) == [
            {"status": "paused"}
        ]
        command.upgrade(cfg, "head")
        assert set(_columns()) == {
            "edit_lock_until", "edit_lock_token", "paused_for_edit", "pending_edit",
        }
    finally:
        _reset_schema()


@pytest.mark.asyncio
async def test_release_announces_from_a_session_that_expires_on_commit(authed_app):
    """The announcement follows the commit; a session that expires its rows on
    commit must not make it read the run again."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from vts.db.models import Task
    from vts.services import edit_lock

    _app, factory = authed_app
    run = await _run(factory, status="paused", paused_for_edit=True)
    rec_id = str((await _task(factory, run)).recording_id)
    held = await _acquire(factory, run, T0)
    fake = _CapturingRedis()

    expiring = async_sessionmaker(bind=factory.kw["bind"], class_=AsyncSession)
    async with expiring() as session:
        task = await session.get(Task, run)
        await edit_lock.release(session, _bus(fake), task, held.token, changed=False)

    assert fake.status_events() == [(str(run), {"status": "queued", "recording_id": rec_id})]
    assert fake.queue_notifies() == 1
    assert (await _task(factory, run)).status.value == "queued"


@pytest.mark.asyncio
async def test_late_release_of_an_own_expired_lock_still_unpauses(authed_app, client, redis, clock):
    """The run stayed paused when the lock expired; the dialog's own close,
    arriving late and with nobody else holding the run, still queues it."""
    _app, factory = authed_app
    run = await _run(factory, status="paused", paused_for_edit=True)
    held = (await client.post(f"/api/tasks/{run}/edit-lock")).json()

    clock["t"] = T0 + timedelta(seconds=300)
    resp = await client.request(
        "DELETE", f"/api/tasks/{run}/edit-lock", json={"token": held["token"]},
    )
    assert resp.status_code == 204
    stored = await _task(factory, run)
    assert stored.status.value == "queued"
    assert stored.paused_for_edit is False
    assert redis.queue_notifies() == 1


# --- Task 1 review carries (vts-6ybt, Stage 3b Task 2) -----------------------


@pytest.mark.asyncio
async def test_release_of_a_queued_lock_wakes_the_worker(authed_app, client, redis, clock):
    """A queued run is not dequeued while locked; once the dialog lets go the
    worker must hear of it at once, not on its next idle poll."""
    _app, factory = authed_app
    run = await _run(factory)
    held = (await client.post(f"/api/tasks/{run}/edit-lock")).json()

    resp = await client.request(
        "DELETE", f"/api/tasks/{run}/edit-lock", json={"token": held["token"]},
    )
    assert resp.status_code == 204
    assert redis.queue_notifies() == 1
    # Still queued: nothing changed, so nothing is announced.
    assert redis.status_events() == []
    assert (await _task(factory, run)).status.value == "queued"


@pytest.mark.asyncio
async def test_release_clears_the_pause_flag_only_after_its_commit(authed_app):
    """Cleared before the commit, a worker could see neither the flag nor the
    queued status, and a failed commit would leave the run paused with its
    flag gone."""
    from vts.services import edit_lock

    _app, factory = authed_app
    run = await _run(factory, status="paused", paused_for_edit=True)
    held = await _acquire(factory, run, T0)
    seen: list[str] = []

    class _Bus:
        async def clear_pause_request(self, task_id) -> None:
            seen.append((await _task(factory, task_id)).status.value)

        async def notify_queued(self) -> None:
            return None

        async def publish_event(self, **_kwargs) -> None:
            return None

    async with factory() as session:
        task = await _task_in(session, run)
        await edit_lock.release(session, _Bus(), task, held.token, changed=False)

    assert seen == ["queued"]


@pytest.mark.asyncio
async def test_heartbeat_does_not_move_updated_at(authed_app, client, redis, clock):
    """`list_tasks` sorts by `updated_at`: a heartbeat every 30 s must not
    float the run being edited to the top."""
    from sqlalchemy import update

    from vts.db.models import Task

    _app, factory = authed_app
    run = await _run(factory)
    held = (await client.post(f"/api/tasks/{run}/edit-lock")).json()
    stamp = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    async with factory() as session:
        await session.execute(
            update(Task).where(Task.id == run).values(updated_at=stamp)
        )
        await session.commit()

    clock["t"] = T0 + timedelta(seconds=30)
    beat = await client.put(f"/api/tasks/{run}/edit-lock", json={"token": held["token"]})
    assert beat.status_code == 200, beat.text
    stored = await _task(factory, run)
    assert stored.edit_lock_until == T0 + timedelta(seconds=150)
    assert stored.updated_at == stamp
