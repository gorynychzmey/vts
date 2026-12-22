"""The MCP Apps player view (vts-vtma.2).

Pins the contract a host relies on: the entry tool points at a `ui://`
resource that resolves, the resource is a self-contained HTML document of the
MCP Apps MIME type, the app-only tool is marked so the host keeps it from the
model, and the existing tools did not change.
"""
from __future__ import annotations

import re
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import pytest
from fastmcp import Client

from vts.core.config import Settings
from vts.mcp.tools_registry.apps import PAGE_BLOCKS, PLAYER_URI, page_of_blocks

_OWNER = uuid.UUID("00000000-0000-0000-0000-00000000c0de")


@dataclass
class _User:
    id: str = str(_OWNER)
    username: str = "owner"


@dataclass
class _Recording:
    id: uuid.UUID
    user_id: uuid.UUID = _OWNER
    title: str | None = "Weekly call"
    duration_sec: float | None = 1800.0
    source_task_id: uuid.UUID | None = field(default_factory=uuid.uuid4)
    artifact_dir: str = "/nonexistent"
    meta: dict = field(default_factory=dict)
    summary_path: str | None = None
    prompt_results: list = field(default_factory=list)
    options: dict = field(default_factory=dict)
    archived_at: object = None


class _Repo:
    def __init__(self, recordings):
        self.recordings = {r.id: r for r in recordings}

    async def get_recording_for_user(self, user_id, recording_id):
        r = self.recordings.get(recording_id)
        return r if r is not None and r.user_id == user_id else None

    async def speaker_names_for_recordings(self, user_id, recording_ids):
        return {recording_ids[0]: ["Вася"]}

    async def get_task_for_user(self, user_id, task_id):
        return None  # the producing task is gone unless a test says otherwise

    async def unfinished_run_for_recording(self, user_id, recording_id):
        return None  # no run in progress unless a test says otherwise

    async def vendor_prompt_id(self, user_id):
        return None


def _blocks(n):
    return [
        {"label": f"Голос {i % 2 + 1}", "speaker": "SPEAKER_00", "start": i, "end": i + 1,
         "sentences": [{"start": float(i), "end": i + 1.0, "text": f"sentence {i}"}]}
        for i in range(n)
    ]


@asynccontextmanager
async def _session():
    yield object()


@pytest.fixture
def client_for(monkeypatch):
    import vts.mcp.tools_registry.apps as apps_mod
    from vts.mcp.server import build_mcp_server

    def make(recordings, blocks, settings=None):
        async def _auth(_session):
            return _User(), settings or Settings()

        async def _load(recording, _session):
            return blocks

        monkeypatch.setattr(apps_mod, "mcp_authenticate", _auth)
        monkeypatch.setattr(apps_mod, "get_db_session_factory", lambda: _session)
        monkeypatch.setattr(apps_mod, "Repo", lambda _s: _Repo(recordings))
        monkeypatch.setattr(apps_mod, "load_recording_player_blocks", _load)
        return Client(build_mcp_server())

    return make


# ------------------------------------------------------------ host contract

async def test_the_entry_tool_points_at_a_resource_that_resolves():
    from vts.mcp.server import build_mcp_server

    async with Client(build_mcp_server()) as client:
        tools = {t.name: t for t in await client.list_tools()}
        uri = tools["show_recording"].meta["ui"]["resourceUri"]
        assert uri == PLAYER_URI
        contents = await client.read_resource(uri)
    assert contents[0].mimeType == "text/html;profile=mcp-app"


async def test_the_app_only_tool_is_marked_for_the_app_alone():
    # The host filters it from the model by this marker; listing it is what
    # the spec asks of the server.
    from vts.mcp.server import build_mcp_server

    async with Client(build_mcp_server()) as client:
        tools = {t.name: t for t in await client.list_tools()}
    assert tools["app_player_blocks"].meta["ui"]["visibility"] == ["app"]
    assert "visibility" not in tools["show_recording"].meta["ui"]


async def test_the_server_announces_the_extension():
    from vts.mcp.server import build_mcp_server

    async with Client(build_mcp_server()) as client:
        extensions = client.initialize_result.capabilities.model_dump().get("extensions") or {}
    assert "io.modelcontextprotocol/ui" in extensions


async def test_the_view_is_one_self_contained_document():
    from vts.mcp.server import build_mcp_server

    async with Client(build_mcp_server()) as client:
        html = (await client.read_resource(PLAYER_URI))[0].text
    # Its scripts are inlined, the shared core included...
    assert "VtsPlayerCore" in html and "VtsAppBridge" in html
    assert "__CSS__" not in html and "__JS__" not in html
    # ...and nothing is fetched from elsewhere: the CSP declares no domains.
    assert not re.search(r'<(script|link|img)[^>]+(src|href)=', html)


async def test_existing_tools_carry_no_view():
    # Tools stay primary: the read tools a client already uses keep their
    # results and gain no UI.
    from vts.mcp.server import build_mcp_server

    async with Client(build_mcp_server()) as client:
        tools = {t.name: t for t in await client.list_tools()}
    for name in ("get_transcript", "get_recording_transcript"):
        assert "ui" not in (tools[name].meta or {}), name


async def test_search_results_open_in_the_search_view():
    # search_transcripts gains only _meta.ui; its result schema is the one
    # clients already parse (vts-vtma.4).
    from vts.mcp.server import build_mcp_server
    from vts.mcp.tools_registry.apps import SEARCH_URI

    async with Client(build_mcp_server()) as client:
        tools = {t.name: t for t in await client.list_tools()}
        search = tools["search_transcripts"]
        assert search.meta["ui"] == {"resourceUri": SEARCH_URI}
        assert set(search.outputSchema["properties"]) >= {"query", "threshold", "total", "hits"}
        html = (await client.read_resource(SEARCH_URI))[0].text
    assert "VtsPlayerView" in html and "VtsAppBridge" in html
    assert not re.search(r'<(script|link|img)[^>]+(src|href)=', html)


# ------------------------------------------------------------ the entry tool

async def test_show_recording_returns_a_summary_and_the_first_page(client_for):
    rec = _Recording(id=uuid.uuid4())
    async with client_for([rec], _blocks(PAGE_BLOCKS + 5)) as client:
        result = await client.call_tool("show_recording", {"recording_id": str(rec.id), "at_sec": 12.5})
    data = result.structured_content
    assert data["recording_id"] == str(rec.id)
    assert data["title"] == "Weekly call"
    assert data["people"] == ["Вася"]
    assert data["at_sec"] == 12.5
    assert len(data["blocks"]) == PAGE_BLOCKS
    assert data["next_cursor"] == str(PAGE_BLOCKS)
    # Only what the player shows: no raw tag, no internal fields.
    assert data["blocks"][0] == {"label": "Голос 1", "sentences": [{"start": 0.0, "text": "sentence 0"}]}
    text = result.content[0].text
    assert "Weekly call" in text and "get_recording_transcript" in text
    # The model gets metadata, not the transcript.
    assert "sentence 0" not in text


async def test_a_detached_recording_still_names_its_people(client_for):
    """The names belong to the recording, not to its task (vts-0ze3)."""
    rec = _Recording(id=uuid.uuid4(), source_task_id=None)
    async with client_for([rec], _blocks(3)) as client:
        data = (await client.call_tool("show_recording", {"recording_id": str(rec.id)})).structured_content
    assert data["people"] == ["Вася"]


async def test_a_short_transcript_fits_one_page(client_for):
    rec = _Recording(id=uuid.uuid4())
    async with client_for([rec], _blocks(3)) as client:
        data = (await client.call_tool("show_recording", {"recording_id": str(rec.id)})).structured_content
    assert len(data["blocks"]) == 3
    assert data["next_cursor"] is None
    assert data["at_sec"] is None


async def test_someone_elses_recording_is_not_shown(client_for):
    rec = _Recording(id=uuid.uuid4(), user_id=uuid.uuid4())
    async with client_for([rec], _blocks(3)) as client:
        result = await client.call_tool(
            "show_recording", {"recording_id": str(rec.id)}, raise_on_error=False
        )
    assert result.is_error


# ------------------------------------------------------------ the app-only tool

async def test_pages_follow_one_another_without_gaps(client_for):
    rec = _Recording(id=uuid.uuid4())
    total = 2 * PAGE_BLOCKS + 7
    async with client_for([rec], _blocks(total)) as client:
        first = (await client.call_tool("show_recording", {"recording_id": str(rec.id)})).structured_content
        texts = [b["sentences"][0]["text"] for b in first["blocks"]]
        cursor = first["next_cursor"]
        while cursor:
            page = (await client.call_tool(
                "app_player_blocks", {"recording_id": str(rec.id), "cursor": cursor}
            )).structured_content
            texts += [b["sentences"][0]["text"] for b in page["blocks"]]
            cursor = page["next_cursor"]
    assert texts == [f"sentence {i}" for i in range(total)]


async def test_the_app_only_tool_checks_ownership_too(client_for):
    # The server never trusts the view: a page goes through the same check as
    # the entry tool.
    rec = _Recording(id=uuid.uuid4(), user_id=uuid.uuid4())
    async with client_for([rec], _blocks(PAGE_BLOCKS + 1)) as client:
        result = await client.call_tool(
            "app_player_blocks", {"recording_id": str(rec.id), "cursor": "100"}, raise_on_error=False
        )
    assert result.is_error


@pytest.mark.parametrize("cursor", ["abc", "-1", "999"])
def test_a_cursor_it_did_not_issue_is_refused(cursor):
    from fastmcp.exceptions import ToolError

    with pytest.raises(ToolError):
        page_of_blocks(_blocks(10), cursor, size=4)


def test_the_last_page_has_no_cursor():
    page, nxt = page_of_blocks(_blocks(8), "4", size=4)
    assert [b["sentences"][0]["text"] for b in page] == ["sentence 4", "sentence 5", "sentence 6", "sentence 7"]
    assert nxt is None


# ------------------------------------------------------------ media (vts-vtma.3)

def _settings(public_base_url):
    return Settings(public_base_url=public_base_url, session_secret="test-session-secret")


def test_the_csp_allows_media_from_the_public_origin_only():
    from vts.mcp.tools_registry.apps import player_app_config

    meta = player_app_config("https://vts.example.org/some/path").model_dump(by_alias=True, exclude_none=True)
    assert meta["csp"] == {"resourceDomains": ["https://vts.example.org"]}
    assert "connectDomains" not in meta["csp"]


def test_without_a_public_address_the_csp_declares_nothing():
    from vts.mcp.tools_registry.apps import player_app_config

    meta = player_app_config(None).model_dump(by_alias=True, exclude_none=True)
    assert "csp" not in meta


async def test_a_media_link_is_signed_for_this_recording_and_user(client_for, monkeypatch, tmp_path):
    import vts.api._helpers.base as base
    from vts.services.media_urls import media_signing_key, verify_media_signature

    media = tmp_path / "video.mkv"
    media.write_bytes(b"x")
    monkeypatch.setattr(base, "_find_media_file", lambda _d: media)
    rec = _Recording(id=uuid.uuid4())
    settings = _settings("https://vts.example.org")
    async with client_for([rec], [], settings) as client:
        data = (await client.call_tool("app_media_url", {"recording_id": str(rec.id)})).structured_content
    assert data["kind"] == "video"
    url = data["url"]
    assert url.startswith(f"https://vts.example.org/api/recordings/{rec.id}/media?u={_OWNER}&exp=")
    sig = url.rsplit("sig=", 1)[1]
    assert verify_media_signature(media_signing_key(settings), rec.id, _OWNER, data["expires_at"], sig)


@pytest.mark.parametrize("public, has_media, reason", [
    (None, True, "no public address configured"),
    ("https://vts.example.org", False, "no media"),
])
async def test_no_link_when_there_is_nothing_to_link(client_for, monkeypatch, tmp_path, public, has_media, reason):
    import vts.api._helpers.base as base

    media = tmp_path / "a.mp3"
    media.write_bytes(b"x")
    monkeypatch.setattr(base, "_find_media_file", lambda _d: media if has_media else None)
    rec = _Recording(id=uuid.uuid4())
    async with client_for([rec], [], _settings(public)) as client:
        data = (await client.call_tool("app_media_url", {"recording_id": str(rec.id)})).structured_content
    assert data == {"url": None, "kind": None, "expires_at": None, "reason": reason}


async def test_no_link_for_someone_elses_recording(client_for):
    rec = _Recording(id=uuid.uuid4(), user_id=uuid.uuid4())
    async with client_for([rec], [], _settings("https://vts.example.org")) as client:
        result = await client.call_tool("app_media_url", {"recording_id": str(rec.id)}, raise_on_error=False)
    assert result.is_error


async def test_the_media_tool_is_app_only():
    from vts.mcp.server import build_mcp_server

    async with Client(build_mcp_server()) as client:
        tools = {t.name: t for t in await client.list_tools()}
    assert tools["app_media_url"].meta["ui"]["visibility"] == ["app"]


# ------------------------------------------------------------ summary (vts-vtma.5)

def _with_results(tmp_path):
    out = tmp_path / "outputs"
    out.mkdir()
    (out / "summary.md").write_text("# Итог\n\n- пункт", encoding="utf-8")
    (out / "memo.md").write_text("Memo text", encoding="utf-8")
    return _Recording(
        id=uuid.uuid4(), artifact_dir=str(tmp_path), summary_path=str(out / "summary.md"),
        prompt_results=[
            {"source": "system", "id": "summary", "name": "Summary", "path": str(out / "summary.md"), "status": "completed"},
            {"source": "user", "id": "m1", "name": "Memo", "path": str(out / "memo.md"), "status": "completed"},
            {"source": "user", "id": "p2", "name": "Pending one", "path": str(out / "x.md"), "status": "pending"},
        ],
    )


async def test_show_summary_returns_the_result_and_the_switcher(client_for, tmp_path):
    rec = _with_results(tmp_path)
    async with client_for([rec], []) as client:
        result = await client.call_tool("show_summary", {"recording_id": str(rec.id)})
    data = result.structured_content
    assert data["ref"] == "system:summary"
    assert data["markdown"] == "# Итог\n\n- пункт"
    # Only finished results can be switched to: a pending one has no text.
    assert data["results"] == [
        {"ref": "system:summary", "name": "Summary"},
        {"ref": "user:m1", "name": "Memo"},
    ]
    text = result.content[0].text
    assert "Summary, Memo" in text and "get_recording_prompt_result" in text
    assert "пункт" not in text
    # The recording has no media here, so the view must not offer to re-run.
    assert data["regenerate"]["available"] is False
    assert data["regenerate"]["reason"] == "no_media"


def test_regenerate_is_offered_only_for_a_recording_that_can_be_reprocessed(tmp_path):
    from types import SimpleNamespace

    from vts.db.models import TaskStatus
    from vts.mcp.tools_registry.apps import regenerate_state

    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "video.mkv").write_bytes(b"v")
    prompts = {"prompts": [{"source": "system", "id": "summary"}, {"source": "user", "id": "m1"}]}
    rec = SimpleNamespace(options=prompts, archived_at=None, artifact_dir=str(tmp_path))

    ok = regenerate_state(rec, unfinished=None)
    assert (ok["available"], ok["reason"]) == (True, None)
    # The current set is what the view preselects, as the web dialog does.
    assert ok["current"] == ["system:summary", "user:m1"]

    for status, reason in (
        ("queued", "run_in_progress"), ("running", "run_in_progress"),
        ("waiting", "run_in_progress"), ("failed", "run_failed"),
        ("paused", "run_paused"), ("awaiting_input", "run_awaiting_input"),
    ):
        busy = regenerate_state(rec, unfinished=TaskStatus(status))
        assert (busy["available"], busy["reason"]) == (False, reason)
    rec.archived_at = object()
    assert regenerate_state(rec, unfinished=TaskStatus.failed)["reason"] == "archived"
    rec.archived_at = None
    rec.artifact_dir = str(tmp_path / "gone")
    assert regenerate_state(rec, unfinished=TaskStatus.failed)["reason"] == "no_media"


async def test_show_summary_can_open_on_another_result(client_for, tmp_path):
    rec = _with_results(tmp_path)
    async with client_for([rec], []) as client:
        data = (await client.call_tool("show_summary", {"recording_id": str(rec.id), "ref": "user:m1"})).structured_content
    assert data["ref"] == "user:m1"
    assert data["markdown"] == "Memo text"


async def test_show_summary_names_what_exists_when_asked_for_what_does_not(client_for, tmp_path):
    rec = _with_results(tmp_path)
    async with client_for([rec], []) as client:
        result = await client.call_tool(
            "show_summary", {"recording_id": str(rec.id), "ref": "user:nope"}, raise_on_error=False
        )
    assert result.is_error
    assert "user:m1" in result.content[0].text


async def test_the_summary_view_is_registered_and_self_contained():
    from vts.mcp.server import build_mcp_server
    from vts.mcp.tools_registry.apps import SUMMARY_URI

    async with Client(build_mcp_server()) as client:
        tools = {t.name: t for t in await client.list_tools()}
        assert tools["show_summary"].meta["ui"] == {"resourceUri": SUMMARY_URI}
        html = (await client.read_resource(SUMMARY_URI))[0].text
    assert "VtsMarkdown" in html and "VtsAppBridge" in html
    assert not re.search(r'<(script|link|img)[^>]+(src|href)=', html)


async def test_the_switcher_lists_the_column_not_the_stale_meta(client_for, tmp_path):
    """vts-lzad: meta keeps a stale snapshot; only the column counts."""
    rec = _with_results(tmp_path)
    rec.meta = {"prompt_results": [
        {"source": "user", "id": "ghost", "name": "Ghost", "path": "/x", "status": "completed"},
    ]}
    async with client_for([rec], []) as client:
        result = await client.call_tool("show_summary", {"recording_id": str(rec.id)})
    refs = [r["ref"] for r in result.structured_content["results"]]
    assert refs == ["system:summary", "user:m1"]


async def test_show_summary_during_a_full_restart_shows_the_regenerate_state(client_for, monkeypatch, tmp_path):
    """vts-lzad: a full restart deletes the result files, marks the entries
    pending and clears summary_path. The view must still open — with nothing
    to switch to and the regeneration under way — rather than fail with 404."""
    from types import SimpleNamespace

    import vts.mcp.tools_registry.apps as apps_mod

    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "video.mkv").write_bytes(b"v")
    rec = _Recording(
        id=uuid.uuid4(), artifact_dir=str(tmp_path), summary_path=None,
        options={"prompts": [{"source": "system", "id": "summary"}, {"source": "user", "id": "m1"}]},
        prompt_results=[
            {"source": "system", "id": "summary", "name": "Summary", "status": "pending"},
            {"source": "user", "id": "m1", "name": "Memo", "status": "pending"},
        ],
    )

    class _RepoWithRun(_Repo):
        async def unfinished_run_for_recording(self, user_id, recording_id):
            return SimpleNamespace(id=uuid.uuid4(), status="running")

    async with client_for([rec], []) as client:
        monkeypatch.setattr(apps_mod, "Repo", lambda _s: _RepoWithRun([rec]))
        for ref in ("system:summary", "user:m1"):
            result = await client.call_tool(
                "show_summary", {"recording_id": str(rec.id), "ref": ref}, raise_on_error=False
            )
            assert not result.is_error, result.content[0].text
            data = result.structured_content
            assert data["ref"] == ref
            assert data["markdown"] == ""
            assert data["results"] == []
            assert data["regenerate"]["reason"] == "run_in_progress"
            assert data["regenerate"]["current"] == ["system:summary", "user:m1"]


async def test_a_vanished_result_file_is_not_offered_in_the_switcher(client_for, tmp_path):
    rec = _with_results(tmp_path)
    (tmp_path / "outputs" / "memo.md").unlink()
    async with client_for([rec], []) as client:
        result = await client.call_tool("show_summary", {"recording_id": str(rec.id)})
    assert result.structured_content["results"] == [{"ref": "system:summary", "name": "Summary"}]
