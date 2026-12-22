"""Journey 11 (docs/user-journeys.md): an assistant submits a link, waits for it,
and reads the transcript and a prompt result.

This journey is changed or removed only on the owner's decision. A passing
suite after a change that deletes it proves nothing: the change must say that
the owner decided so (see docs/user-journeys.md).

Real tools, real Postgres, real Repo. Only authentication and the worker are
stood in for; the test moves the run itself and writes the results where the
pipeline writes them.
"""
from __future__ import annotations

import asyncio
import uuid

from tests.mcp.journey_support import Worker, client, factory  # noqa: F401
from vts.db.models import TaskStatus

URL = "https://example.com/watch?v=journey"
TRANSCRIPT = "Anna: Shall we ship on Friday?\nBoris: Friday works, if the tests are green.\n"
SUMMARY = "# Summary\n\nThe team agreed to ship on Friday if the tests are green.\n"


async def test_a_link_goes_in_and_the_transcript_and_the_summary_come_out(factory, client, tmp_path):
    worker = Worker(factory, tmp_path)
    async with client:
        submitted = await client.call_tool("submit_video", {"url": URL})
        task_id = uuid.UUID(submitted.data.task_id)
        assert submitted.data.status == "queued"

        # Nothing is ready yet: the transcript is "not ready", not an empty text.
        not_ready = await client.call_tool(
            "get_transcript", {"task_id": str(task_id)}, raise_on_error=False,
        )
        assert not_ready.is_error
        assert "Transcript is not ready" in not_ready.content[0].text

        waiting = asyncio.create_task(
            client.call_tool("wait_for_task", {"task_id": str(task_id), "until": "done", "timeout_seconds": 20})
        )
        await asyncio.sleep(0.2)
        assert not waiting.done()  # still queued: the wait really waits

        await worker.set_status(task_id, TaskStatus.running)
        await worker.write_results(
            task_id, transcript=TRANSCRIPT,
            results={("system", "summary"): SUMMARY},
        )
        await worker.set_status(task_id, TaskStatus.completed)

        waited = await waiting
        assert waited.data.reached is True
        assert waited.data.status == "completed"

        transcript = await client.call_tool("get_transcript", {"task_id": str(task_id)})
        assert transcript.data.content == TRANSCRIPT
        assert transcript.data.format == "txt"

        summary = await client.call_tool("get_prompt_result", {"task_id": str(task_id)})
        assert summary.data.source == "system"
        assert summary.data.id == "summary"
        assert summary.data.content == SUMMARY

        status = await client.call_tool("get_status", {"task_id": str(task_id)})
        assert status.data.status == "completed"
