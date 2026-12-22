"""The delivery tools answer for the caller's own tasks only.

Through the real MCP client and a real database: what the lookup returns for
another user's task is the point, so nothing here stands in for the repo.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

import vts.mcp.tools_registry.delivery as delivery_mod
from tests.test_delivery_outcome_on_recording import (
    _attempt,
    _Bus,
    _nothing,
    _statuses,
    _two_failed_results,
)
from tests.test_rerun_lifecycle import (  # noqa: F401 - autouse fixtures
    USER_ID,
    _no_embeddings,
    _seed,
    _targets,
    _wire_redis,
)
from vts.core.config import Settings
from vts.db.models import DeliveryAttempt, DeliveryStatus, User
from vts.mcp.server import build_mcp_server

STRANGER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000b2")


@pytest.fixture
def bus() -> _Bus:
    fake = _Bus()
    fake.aclose = lambda: _nothing()
    return fake


@pytest.fixture
def act_as(authed_app, tmp_path, monkeypatch, bus):
    """Make the MCP caller the given user."""
    _app, factory = authed_app
    settings = Settings(artifacts_root=tmp_path / "art", redis_prefix="test:")
    monkeypatch.setattr(delivery_mod, "get_db_session_factory", lambda: factory)
    monkeypatch.setattr(delivery_mod, "make_redis", lambda _url: bus)

    def _set(user_id: uuid.UUID) -> None:
        async def _auth(_session):
            return SimpleNamespace(id=str(user_id), username="caller"), settings

        monkeypatch.setattr(delivery_mod, "mcp_authenticate", _auth)

    return _set


async def _failed_delivery(factory, tmp_path) -> tuple[uuid.UUID, uuid.UUID]:
    """(task, delivery) of the seeded user, plus a second user in the database."""
    run_id, _rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Wiki"])
    delivery_id = await _attempt(
        factory, run_id, ids["Wiki"], error="DeliveryError: private words", dead=True
    )
    async with factory() as session:
        session.add(User(id=STRANGER_ID, username="stranger"))
        await session.commit()
    return run_id, delivery_id


async def _status(factory, delivery_id) -> DeliveryStatus:
    async with factory() as session:
        return (await session.get(DeliveryAttempt, delivery_id)).status


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["get_delivery_status", "retry_delivery"])
async def test_another_users_task_is_not_found(authed_app, tmp_path, act_as, bus, tool):
    _app, factory = authed_app
    run_id, delivery_id = await _failed_delivery(factory, tmp_path)
    act_as(STRANGER_ID)

    async with Client(build_mcp_server()) as mcp:
        with pytest.raises(ToolError, match="Task not found") as refused:
            await mcp.call_tool(tool, {"task_id": str(run_id)})

    assert "private words" not in str(refused.value)
    assert await _status(factory, delivery_id) is DeliveryStatus.dead
    assert bus.published == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["get_delivery_status", "retry_delivery"])
async def test_an_unknown_task_is_not_found(authed_app, tmp_path, act_as, bus, tool):
    _app, factory = authed_app
    await _failed_delivery(factory, tmp_path)
    act_as(USER_ID)

    async with Client(build_mcp_server()) as mcp:
        with pytest.raises(ToolError, match="Task not found"):
            await mcp.call_tool(tool, {"task_id": str(uuid.uuid4())})

    assert bus.published == []


@pytest.mark.asyncio
async def test_the_owner_still_reads_the_status(authed_app, tmp_path, act_as):
    _app, factory = authed_app
    run_id, delivery_id = await _failed_delivery(factory, tmp_path)
    act_as(USER_ID)

    async with Client(build_mcp_server()) as mcp:
        answer = await mcp.call_tool("get_delivery_status", {"task_id": str(run_id)})

    [row] = answer.structured_content["result"]
    assert (row["id"], row["status"], row["last_error"]) == (
        str(delivery_id), "dead", "DeliveryError: private words",
    )


@pytest.mark.asyncio
async def test_retry_can_name_one_delivery(authed_app, tmp_path, act_as):
    _app, factory = authed_app
    run_id, _rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Wiki"])
    rows = await _two_failed_results(factory, run_id, ids["Wiki"])
    act_as(USER_ID)

    async with Client(build_mcp_server()) as mcp:
        answer = await mcp.call_tool(
            "retry_delivery", {"task_id": str(run_id), "delivery_id": str(rows["raw"])}
        )
        assert answer.structured_content == {"reset": 1}
        assert await _statuses(factory, rows) == {"summary": "dead", "raw": "pending"}

        with pytest.raises(ToolError, match="delivery_id must be a UUID"):
            await mcp.call_tool("retry_delivery", {"task_id": str(run_id), "delivery_id": "raw"})


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["delivery_id", "target_id"])
async def test_retry_refuses_an_empty_id_instead_of_taking_all(authed_app, tmp_path, act_as, bus, name):
    _app, factory = authed_app
    run_id, _rec_id = await _seed(factory, tmp_path / "art")
    ids = await _targets(factory, ["Wiki"])
    rows = await _two_failed_results(factory, run_id, ids["Wiki"])
    act_as(USER_ID)

    async with Client(build_mcp_server()) as mcp:
        with pytest.raises(ToolError, match=f"{name} must be a UUID"):
            await mcp.call_tool("retry_delivery", {"task_id": str(run_id), name: ""})

    assert await _statuses(factory, rows) == {"summary": "dead", "raw": "dead"}
    assert bus.published == []
