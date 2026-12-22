"""Journey 13 (docs/user-journeys.md): an assistant processes a finished
recording again with another prompt, waits for the new run, and reads the new
result.

This journey is changed or removed only on the owner's decision. A passing
suite after a change that deletes it proves nothing: the change must say that
the owner decided so (see docs/user-journeys.md).

Real tools, real Postgres, real Repo, the recording seeded by the same helper
the reprocess tests use. Authentication and the worker are stood in for.
"""
from __future__ import annotations

import asyncio
import uuid

from tests.mcp.journey_support import Worker, client, factory  # noqa: F401
from tests.test_reprocess_start import NOTE, _seed
from vts.db.models import TaskStatus

NEW_NOTE = "Action items:\n- Anna books the room.\n"


async def test_a_finished_recording_is_processed_again_and_the_new_result_is_read(
    factory, client, tmp_path,
):
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    worker = Worker(factory, root)
    async with client:
        before = await client.call_tool("get_recording_prompt_result", {"recording_id": str(rec_id)})
        assert before.data.content == "# summary"

        started = await client.call_tool("reprocess_recording", {
            "recording_id": str(rec_id), "start_stage": "prompts",
            "options": {"prompts": ["system:summary", f"user:{NOTE}"]},
        })
        run_id = uuid.UUID(started.structured_content["task_id"])
        assert started.structured_content["start_stage"] == "prompts"
        assert started.structured_content["status"] == "queued"

        # While the run works, the result that is being made is "not there"
        # and says what is; the unchanged summary is still the old one.
        mid = await client.call_tool("get_recording_prompt_result", {
            "recording_id": str(rec_id), "ref": f"user:{NOTE}",
        }, raise_on_error=False)
        assert mid.is_error
        assert f"No prompt result 'user:{NOTE}' for this recording; available: " in mid.content[0].text
        kept = await client.call_tool("get_recording_prompt_result", {"recording_id": str(rec_id)})
        assert kept.data.content == "# summary"

        waiting = asyncio.create_task(client.call_tool(
            "wait_for_task", {"task_id": str(run_id), "until": "done", "timeout_seconds": 20},
        ))
        await asyncio.sleep(0.2)
        assert not waiting.done()

        await worker.set_status(run_id, TaskStatus.running)
        await worker.add_result(run_id, "user", NOTE, NEW_NOTE)
        await worker.set_status(run_id, TaskStatus.completed)
        assert (await waiting).data.reached is True

        note = await client.call_tool("get_recording_prompt_result", {
            "recording_id": str(rec_id), "ref": f"user:{NOTE}",
        })
        assert note.data.content == NEW_NOTE
