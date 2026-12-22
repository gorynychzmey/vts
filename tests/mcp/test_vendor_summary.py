"""The MCP tools on a recording whose summary the user's own row of the vendor
prompt made (vts-6ybt): {user, <uuid>, is_system}, in `prompt_results` only.
Real tools, real Postgres; see journey_support for what is stood in for."""
from __future__ import annotations

import asyncio
import uuid

import pytest

from tests.mcp.journey_support import USER_ID, JourneyUser, Worker, client, factory  # noqa: F401
from vts.db.models import RecordingState, TaskStatus
from vts.db.repo import Repo

SUMMARY = "# Summary\n\nShip on Friday."
OLDER = "# Summary\n\nAn older one."


@pytest.fixture
async def shaped(factory, client, tmp_path, monkeypatch):
    """(client, worker, vendor id, task id, recording id): a running first run
    ordered with the user's own row, no result yet."""
    import vts.mcp.tools_registry.apps as apps_mod
    from vts.core.config import Settings

    async def _auth(_session):
        return JourneyUser(), Settings(artifacts_root=tmp_path / "artifacts")

    monkeypatch.setattr(apps_mod, "mcp_authenticate", _auth)
    monkeypatch.setattr(apps_mod, "get_db_session_factory", lambda: factory)
    async with factory() as session:
        repo = Repo(session)
        vendor = (await repo.create_prompt(USER_ID, "Summary", "text", is_system=True)).id
        task = await repo.create_task(
            user_id=USER_ID, source_url="https://example.com/v", artifact_dir=str(tmp_path / "rec"),
            options={"transcript": True, "prompts": [{"source": "user", "id": str(vendor)}]},
        )
        task.status = TaskStatus.running
        await session.commit()
        recording = await repo.recording_for_task(task.id)
        ids = task.id, recording.id
    async with client:
        yield client, Worker(factory, tmp_path), vendor, *ids


async def test_the_default_ref_returns_the_summary(shaped):
    client, worker, vendor, task_id, rec_id = shaped
    await worker.write_results(task_id, transcript="t", results={("user", str(vendor)): SUMMARY})
    await worker.set_status(task_id, TaskStatus.completed)

    # The default, and the ref the tools used to document as the summary's.
    for args in ({}, {"ref": "summary"}, {"ref": "system:summary"}):
        for tool, target in (
            ("get_prompt_result", {"task_id": str(task_id)}),
            ("get_recording_prompt_result", {"recording_id": str(rec_id)}),
        ):
            got = (await client.call_tool(tool, {**target, **args})).data
            assert got.content == SUMMARY, (tool, args)
            assert (got.source, got.id) == ("user", str(vendor)), (tool, args)
        view = (await client.call_tool("show_summary", {"recording_id": str(rec_id), **args})).structured_content
        assert view["markdown"] == SUMMARY
        assert view["ref"] == view["summary_ref"] == f"user:{vendor}"
        assert view["results"] == [{"ref": f"user:{vendor}", "name": "Summary"}]

    text = (await client.call_tool(
        "get_recording_transcript", {"recording_id": str(rec_id), "variant": "summary"})).data
    assert text.content == SUMMARY
    listed = (await client.call_tool("list_recordings", {})).structured_content["items"]
    assert [r["has_summary"] for r in listed] == [True]


async def test_waiting_for_the_summary_ends_when_the_users_row_wrote_it(shaped):
    client, worker, vendor, task_id, _rec = shaped
    waiting = asyncio.create_task(client.call_tool(
        "wait_for_task", {"task_id": str(task_id), "until": "summary", "timeout_seconds": 3}))
    await asyncio.sleep(0.2)
    assert not waiting.done()
    # The run goes on (its delivery, say): only the summary is there.
    await worker.add_result(task_id, "user", str(vendor), SUMMARY)
    waited = (await waiting).data
    assert (waited.reached, waited.status) == (True, "running")


async def test_a_result_under_each_ref_and_both_can_be_read(shaped, factory):
    client, worker, vendor, task_id, rec_id = shaped
    await worker.write_results(task_id, transcript="t", results={
        ("system", "summary"): OLDER, ("user", str(vendor)): SUMMARY})
    await worker.set_status(task_id, TaskStatus.completed)

    view = (await client.call_tool("show_summary", {"recording_id": str(rec_id)})).structured_content
    assert (view["markdown"], view["ref"]) == (SUMMARY, f"user:{vendor}")
    assert view["results"] == [
        {"ref": "system:summary", "name": "Another summary"},
        {"ref": f"user:{vendor}", "name": "Summary"},
    ]
    for tool, target in (
        ("get_prompt_result", {"task_id": str(task_id)}),
        ("get_recording_prompt_result", {"recording_id": str(rec_id)}),
    ):
        assert (await client.call_tool(tool, target)).data.content == SUMMARY
        older = await client.call_tool(tool, {**target, "ref": "system:summary"})
        assert older.data.content == OLDER


async def test_the_view_opens_empty_while_the_summary_is_being_made(shaped):
    client, _worker, _vendor, _task, rec_id = shaped
    view = (await client.call_tool("show_summary", {"recording_id": str(rec_id)})).structured_content
    assert (view["markdown"], view["ref"], view["results"]) == ("", "summary", [])
    missing = await client.call_tool(
        "get_recording_prompt_result", {"recording_id": str(rec_id)}, raise_on_error=False)
    assert missing.is_error


async def test_a_reprocessed_summary_is_not_there_until_it_is_written(shaped, factory):
    """A rerun aligned with the order clears the row's result; the wait must
    not take the previous one for the new."""
    from vts.db.models import Recording

    client, worker, vendor, task_id, rec_id = shaped
    await worker.write_results(task_id, transcript="t", results={})
    async with factory() as session:
        assert (await session.get(Recording, rec_id)).state is RecordingState.processing
    waited = (await client.call_tool(
        "wait_for_task", {"task_id": str(task_id), "until": "summary", "timeout_seconds": 1})).data
    assert waited.reached is False
    assert uuid.UUID(str(waited.task_id)) == task_id
