"""MCP tools addressed by recording, not by task (vts-lib3).

The task tools came first, when a task WAS the recording. After the split
`search_transcripts` returns `recording_id` as the identifier to keep — and
there was nothing to fetch with it. An assistant that found a passage had to
hop back to a task that may no longer exist.

These tests pin the shape of the fix: the tools exist, and their descriptions
point a client at recordings for artifacts, since a description is the only
thing an LLM client reads before choosing.
"""
from __future__ import annotations

import pytest


async def _tools():
    from vts.mcp.server import build_mcp_server

    return {t.name: t for t in await build_mcp_server().list_tools()}


async def test_the_recording_tools_are_registered() -> None:
    tools = await _tools()
    assert "list_recordings" in tools
    assert "get_recording_transcript" in tools


async def test_the_transcript_tool_says_it_survives_a_deleted_task() -> None:
    """That property is the reason to prefer it, so it has to be stated.

    A client choosing between get_transcript(task_id) and
    get_recording_transcript(recording_id) has only the descriptions to go on.
    """
    tools = await _tools()
    description = (tools["get_recording_transcript"].description or "").lower()
    assert "search_transcripts" in description, (
        "the tool does not say it is the follow-up to a search"
    )
    assert "deleted" in description, (
        "the tool does not mention that it works when the task is gone"
    )


async def test_the_transcript_tool_offers_a_window_around_a_moment() -> None:
    # Fetching a two-hour transcript to show one quote buries the part that
    # mattered; the description has to point that out or nobody will use it.
    tools = await _tools()
    description = (tools["get_recording_transcript"].description or "").lower()
    assert "around_sec" in description
    assert "structured" in description


async def test_the_task_tools_are_still_there() -> None:
    # Kept deliberately: they answer questions about a RUN, and removing them
    # would break clients already wired to them.
    tools = await _tools()
    for name in ("get_transcript", "get_status", "list_tasks"):
        assert name in tools


@pytest.mark.parametrize("old, new", [
    ("get_transcript", "get_recording_transcript"),
    ("get_prompt_result", "get_recording_prompt_result"),
])
async def test_the_task_tools_name_their_successor(old, new) -> None:
    """vts-xm9y: with two ways to one text, a client picks at random unless the
    description says which to take."""
    tools = await _tools()
    description = tools[old].description or ""
    assert "Deprecated" in description
    assert new in description and new in tools


# ---------------------------------------------------- links a client can follow

def test_a_hit_offers_both_links_by_recording():
    """Two links, both addressed by the recording (vts-lzad).

    The player opens the moment for a person to watch, and the transcript reads
    the passage for the assistant. Since the player accepts a recording id,
    neither link dies with the task that produced the recording.
    """
    from vts.mcp.tools_registry.search import hit_links

    live = hit_links(
        recording_id="11111111-1111-1111-1111-111111111111",
        start_sec=754.0,
        base_url="https://vts.example",
    )
    assert live["transcript_url"] == (
        "https://vts.example/api/recordings/11111111-1111-1111-1111-111111111111"
        "/transcript?around_sec=754&window_sec=60"
    )
    assert live["player_url"] == (
        "https://vts.example/r/11111111-1111-1111-1111-111111111111?t=754"
    )


def test_links_are_relative_when_no_base_url_is_configured():
    # A deployment without VTS_PUBLIC_BASE_URL still gets usable paths rather
    # than URLs pointing at a host that does not exist.
    from vts.mcp.tools_registry.search import hit_links

    links = hit_links(
        recording_id="11111111-1111-1111-1111-111111111111",
        start_sec=5.0,
        base_url=None,
    )
    assert links["player_url"] == "/r/11111111-1111-1111-1111-111111111111?t=5"
    assert links["transcript_url"].startswith("/api/recordings/")


# ------------------------------------------- the library shows state, not empties

async def test_mcp_list_recordings_reports_state_and_hides_empty(monkeypatch):
    """vts-lzad: a recording with no text is not listed; the rest carry state."""
    import uuid
    from contextlib import asynccontextmanager

    from fastmcp import Client
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import vts.mcp.server as server_mod
    import vts.mcp.tools_registry.recordings as recordings_mod
    from tests._db import ensure_pgvector, make_test_engine
    from tests.mcp.conftest import FakeUser
    from vts.core.config import Settings
    from vts.db.base import Base
    from vts.db.models import Recording, RecordingState, User, utcnow

    user_id = uuid.uuid4()
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as session:
            session.add(User(id=user_id, username="mcp-state"))
            await session.flush()
            with_text = Recording(
                id=uuid.uuid4(), user_id=user_id, title="Has text",
                artifact_dir="/tmp/vts-test/a",
                transcript_path="/tmp/vts-test/a/transcript.txt",
                listed_at=utcnow(),
                state=RecordingState.incomplete,
            )
            empty = Recording(
                id=uuid.uuid4(), user_id=user_id, title="Empty",
                artifact_dir="/tmp/vts-test/b",
            )
            session.add_all([with_text, empty])
            await session.commit()

            @asynccontextmanager
            async def _session_cm():
                yield session

            async def _authenticate(_session):
                return FakeUser(id=str(user_id)), Settings()

            monkeypatch.setattr(recordings_mod, "mcp_authenticate", _authenticate)
            monkeypatch.setattr(recordings_mod, "get_db_session_factory", lambda: _session_cm)

            async with Client(server_mod.build_mcp_server()) as client:
                result = await client.call_tool("list_recordings", {})

            assert result.is_error is False
            assert [(i.id, i.state) for i in result.data.items] == [
                (str(with_text.id), "incomplete")
            ]
            assert result.data.total == 1
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


async def test_list_recordings_offers_cursors_and_task_filter() -> None:
    """The library cursors and the task filter reach MCP clients (vts-lzad)."""
    tools = await _tools()
    props = tools["list_recordings"].parameters["properties"]
    for name in ("before_ts", "before_id", "after_ts", "after_id", "order", "task_ids"):
        assert name in props, f"list_recordings does not accept {name}"
    for name in ("limit", "offset"):
        assert name in props


async def test_list_recordings_rejects_half_cursor_pairs_and_bad_order() -> None:
    """Rejected before any database access, so no fixtures are needed."""
    import uuid

    from fastmcp import Client

    from vts.mcp.server import build_mcp_server

    async with Client(build_mcp_server()) as client:
        for args in (
            {"before_ts": "2026-01-01T00:00:00Z"},
            {"before_id": str(uuid.uuid4())},
            {"after_ts": "2026-01-01T00:00:00Z"},
            {"after_id": str(uuid.uuid4())},
            {"order": "sideways"},
        ):
            result = await client.call_tool(
                "list_recordings", args, raise_on_error=False
            )
            assert result.is_error is True, f"{args} was accepted"


async def test_get_recording_prompt_result_reads_the_column_not_meta(tmp_path, monkeypatch):
    """vts-lzad: meta lists a stale entry, the column the real one."""
    import uuid
    from contextlib import asynccontextmanager

    from fastmcp import Client

    from tests.mcp.conftest import FakeRecording, FakeRepo, FakeUser
    from vts.core.config import Settings
    from vts.mcp import server as server_mod
    from vts.mcp.tools_registry import recordings as recordings_mod

    real = tmp_path / "memo.md"
    real.write_text("from the column", encoding="utf-8")
    user = FakeUser(id=str(uuid.uuid4()))
    repo = FakeRepo()
    rec = FakeRecording(
        id=uuid.uuid4(), user_id=uuid.UUID(user.id), artifact_dir=str(tmp_path),
        prompt_results=[{"source": "user", "id": "m", "name": "Memo", "path": str(real), "status": "completed"}],
        meta={"prompt_results": [{"source": "user", "id": "stale", "name": "Stale", "path": str(tmp_path / "stale.md")}]},
    )
    repo.recordings[rec.id] = rec

    @asynccontextmanager
    async def _session_cm():
        yield object()

    async def _authenticate(_session):
        return user, Settings()

    monkeypatch.setattr(recordings_mod, "mcp_authenticate", _authenticate)
    monkeypatch.setattr(recordings_mod, "get_db_session_factory", lambda: _session_cm)
    monkeypatch.setattr(recordings_mod, "Repo", lambda _session: repo)

    async with Client(server_mod.build_mcp_server()) as client:
        ok = await client.call_tool(
            "get_recording_prompt_result", {"recording_id": str(rec.id), "ref": "user:m"}
        )
        stale = await client.call_tool(
            "get_recording_prompt_result",
            {"recording_id": str(rec.id), "ref": "user:stale"},
            raise_on_error=False,
        )
    assert ok.data.content == "from the column"
    assert stale.is_error is True
    assert "user:m" in str(stale.content[0].text)
    assert "user:stale" not in str(stale.content[0].text).split("available")[-1]


async def test_subtitles_name_the_voices_the_recording_named(tmp_path, monkeypatch) -> None:
    """A cue speaks with the person's name when that voice of the recording was
    named, and with the localized speaker word for a voice nobody named — the
    same label the player and the HTTP subtitles show, never SPEAKER_NN. The
    names belong to the recording, so a detached one keeps them (vts-0ze3)."""
    import json
    import uuid
    from contextlib import asynccontextmanager

    from fastmcp import Client

    from tests.mcp.conftest import FakeRecording, FakeRepo, FakeUser
    from vts.core.config import Settings
    from vts.mcp import server as server_mod
    from vts.mcp.tools_registry import recordings as recordings_mod

    outputs = tmp_path / "outputs"
    outputs.mkdir()
    (outputs / "transcript.json").write_text(json.dumps({"entries": [
        {"start": 0.0, "end": 2.0, "text": "hello there", "speaker": "SPEAKER_00"},
        {"start": 2.0, "end": 4.0, "text": "hi back", "speaker": "SPEAKER_01"},
        {"start": 300.0, "end": 302.0, "text": "much later", "speaker": "SPEAKER_02"},
    ]}), encoding="utf-8")
    user = FakeUser(id=str(uuid.uuid4()))
    repo = FakeRepo()
    rec = FakeRecording(
        id=uuid.uuid4(), user_id=uuid.UUID(user.id), source_task_id=None,
        artifact_dir=str(tmp_path), language="ru",
    )
    repo.recordings[rec.id] = rec

    async def speaker_names_for_recording(user_id, rid):
        assert rid == rec.id
        return {"SPEAKER_00": "Vasya"}

    repo.speaker_names_for_recording = speaker_names_for_recording

    @asynccontextmanager
    async def _session_cm():
        yield object()

    async def _authenticate(_session):
        return user, Settings()

    monkeypatch.setattr(recordings_mod, "mcp_authenticate", _authenticate)
    monkeypatch.setattr(recordings_mod, "get_db_session_factory", lambda: _session_cm)
    monkeypatch.setattr(recordings_mod, "Repo", lambda _session: repo)

    async with Client(server_mod.build_mcp_server()) as client:
        res = await client.call_tool(
            "get_recording_transcript",
            {"recording_id": str(rec.id), "as_subtitles": True},
        )
        # A window that holds only the third voice still numbers it by the
        # whole recording, as the player does — not "Голос 1" of the window.
        windowed = await client.call_tool(
            "get_recording_transcript",
            {"recording_id": str(rec.id), "as_subtitles": True,
             "around_sec": 301.0, "window_sec": 5.0},
        )
    text = res.data.content
    assert "<v Vasya>hello there" in text
    assert "<v Голос 2>hi back" in text
    assert "<v Голос 3>much later" in text
    assert "SPEAKER_" not in text
    assert "<v Голос 3>much later" in windowed.data.content
    assert "hi back" not in windowed.data.content


def test_player_link_names_the_hits_own_start_not_the_second_before():
    """vts-f7cz: the recording page marks the last sentence starting at or
    before ?t=. A hit starting at 12.7 s linked as ?t=12 marked the sentence
    before it. The link carries the start to the millisecond (trailing zeros
    dropped), so the cited sentence is the hit's own."""
    from vts.mcp.tools_registry.search import hit_links

    rid = "11111111-1111-1111-1111-111111111111"
    for start, t in [(12.7, "12.7"), (12.7349, "12.735"), (754.0, "754"), (0.25, "0.25"), (None, "0")]:
        links = hit_links(recording_id=rid, start_sec=start, base_url="https://vts.example")
        assert links["player_url"] == f"https://vts.example/r/{rid}?t={t}", start


async def test_tool_descriptions_name_only_registered_tools() -> None:
    """A description that points a client at a tool that does not exist sends
    it looking for nothing (`delete_task` once named an `archive_task`)."""
    import re

    tools = await _tools()
    verbs = "get|list|delete|archive|submit|show|search|rename|tag|create|update|set|retry|regenerate|wait"
    named = {
        (tool.name, word)
        for tool in tools.values()
        for word in re.findall(rf"`((?:{verbs})_[a-z0-9_]+)`", tool.description or "")
    }
    assert sorted((t, w) for t, w in named if w not in tools) == []


def test_recording_info_carries_archived_at(tmp_path) -> None:
    """An archived recording says so over MCP as over HTTP: its media is gone
    on purpose, not missing."""
    import uuid
    from datetime import datetime, timezone

    from vts.db.models import Recording, RecordingState
    from vts.mcp.tools_registry.recordings import _info

    stamp = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
    recording = Recording(
        id=uuid.uuid4(), user_id=uuid.uuid4(), artifact_dir=str(tmp_path),
        state=RecordingState.complete, created_at=stamp, archived_at=stamp,
    )
    assert _info(recording, vendor_prompt=None).archived_at == stamp
    recording.archived_at = None
    assert _info(recording, vendor_prompt=None).archived_at is None
