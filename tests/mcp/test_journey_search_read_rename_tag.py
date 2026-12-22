"""Journey 12 (docs/user-journeys.md): an assistant searches the archive, reads
the recording it found at the moment of the hit, then renames and tags it.

This journey is changed or removed only on the owner's decision. A passing
suite after a change that deletes it proves nothing: the change must say that
the owner decided so (see docs/user-journeys.md).

Real tools, real Postgres, real Repo. Authentication, the worker and the
embedding gateway are stood in for: the gateway answers every query with the
direction the seeded passage was embedded in.
"""
from __future__ import annotations

import uuid

from tests.mcp.journey_support import USER_ID, Worker, client, factory  # noqa: F401
from vts.db.models import TaskStatus, TranscriptChunk

URL = "https://example.com/watch?v=budget"
ENTRIES = [
    {"start": 0.0, "end": 20.0, "speaker": "SPEAKER_00", "text": "Welcome to the planning call."},
    {"start": 20.0, "end": 45.0, "speaker": "SPEAKER_01", "text": "The budget for the new office is forty thousand."},
    {"start": 400.0, "end": 420.0, "speaker": "SPEAKER_00", "text": "That is all for today."},
]
PASSAGE = "The budget for the new office is forty thousand."


def _direction(near: float) -> list[float]:
    import math

    return [near, math.sqrt(1.0 - near * near)] + [0.0] * 1022


async def test_a_phrase_leads_to_its_recording_which_is_then_renamed_and_tagged(
    factory, client, tmp_path, monkeypatch,
):
    class _Gateway:
        def __init__(self, **_kw): ...

        async def embed(self, texts):
            return [_direction(1.0) for _ in texts]

    monkeypatch.setattr("vts.services.embeddings.EmbeddingClient", _Gateway)

    worker = Worker(factory, tmp_path)
    async with client:
        submitted = await client.call_tool("submit_video", {"url": URL})
        task_id = uuid.UUID(submitted.data.task_id)
        await worker.write_results(
            task_id, transcript="\n".join(e["text"] for e in ENTRIES),
            results={("system", "summary"): "# Summary\n"},
            structured={"entries": ENTRIES},
        )
        await worker.set_status(task_id, TaskStatus.completed)
        found_id = (await client.call_tool("list_recordings", {})).data.items[0].id
        async with factory() as session:
            session.add(TranscriptChunk(
                recording_id=uuid.UUID(found_id), user_id=USER_ID, chunk_index=0,
                text=PASSAGE, start_sec=20.0, end_sec=45.0, speakers=["SPEAKER_01"],
                embedding=_direction(0.9), embedding_model="bge-m3",
            ))
            await session.commit()

        # 1. Search: one hit, the passage itself, with the moment it starts.
        found = await client.call_tool("search_transcripts", {"query": "how much is the office budget"})
        assert found.data.returned == 1
        hit = found.data.hits[0]
        assert str(hit.recording_id) == found_id
        assert hit.text == PASSAGE
        assert hit.start_sec == 20.0
        assert hit.player_url == f"/r/{found_id}?t=20"

        # 2. Read the recording around that moment: the hit and its neighbour,
        #    not the closing remark 6 minutes later.
        around = await client.call_tool("get_recording_transcript", {
            "recording_id": found_id, "structured": True, "around_sec": hit.start_sec,
        })
        assert [e.text for e in around.data.entries] == [
            "Welcome to the planning call.", PASSAGE,
        ]

        # 3. Rename and tag; both stick and are visible when listing again.
        renamed = await client.call_tool("rename_recording", {
            "recording_id": found_id, "title": "Office budget call",
        })
        assert renamed.data.title == "Office budget call"
        tags = await client.call_tool("tag_recording", {
            "recording_id": found_id, "add": ["Finance", "office"],
        })
        assert tags.data == ["Finance", "office"]

        listed = await client.call_tool("list_recordings", {"tags": ["finance"]})
        assert [(i.title, i.tags) for i in listed.data.items] == [
            ("Office budget call", ["Finance", "office"]),
        ]
