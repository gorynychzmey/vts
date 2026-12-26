"""MCP Apps: interactive views over the existing data (vts-vtma).

Tools stay primary. A host without MCP Apps support sees `show_recording` as
an ordinary tool with a short text answer, and ignores the `ui://` resource;
no existing tool changed its result for this.

* `ui://vts/player` — the player view: transcript and media.
* `ui://vts/search` — the view on a `search_transcripts` result; a passage
  opens the same player inside it. `search_transcripts` itself only gains
  `_meta.ui` (registered in search.py); its result is unchanged.
* `ui://vts/summary` + `show_summary` — a recording's summary and its other
  prompt results, switchable in the view.
* `ui://vts/speakers` + `show_speakers` — who each voice of a recording is:
  listen to a voice, bind it to a person, create one, leave it anonymous or
  mark it noise. Saved by `app_resolve_speakers` through the same service as
  the web UI's speaker dialog; clips play through `app_speaker_preview_url`.
* The summary view's "Regenerate…" panel calls `reprocess_recording`
  (recordings.py) from the prompts stage with the chosen set. With the set
  the recording already has, every prompt result is computed again; with a
  changed set only the added prompts are computed, a removed prompt's result
  goes to the history and the others stay. The panel says which applies and
  asks before running.
* `show_recording` — model-visible entry tool: "the user wants to look at this
  recording". Its result carries the first page of player blocks.
* `app_player_blocks` — app-only (`visibility: ["app"]`): further pages, for
  the view to fetch without passing a whole transcript through the model.
* `app_media_url` — app-only: a short-lived signed link to the media, which
  the view plays from the host's iframe (no cookie, no bearer there).

Spec: docs/superpowers/specs/2026-11-12-mcp-apps-design.md.
"""
from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException
from fastmcp import FastMCP
from fastmcp.apps.config import UI_MIME_TYPE, AppConfig, ResourceCSP
from fastmcp.exceptions import ToolError
from fastmcp.tools.base import ToolResult

from vts.api._helpers.artifact_store import (
    load_recording_player_blocks,
    shown_player_blocks,
)
from vts.core.config import get_settings
from vts.db.models import Recording, TaskStatus
from vts.db.repo import Repo
from vts.db.session import get_db_session_factory
from vts.services.task_status import can_resume
from vts.mcp.annotations import READ_ONLY, UPDATE
from vts.mcp.auth import mcp_authenticate
from vts.mcp.ui import player_view_html, search_view_html, speakers_view_html, summary_view_html
from vts.services.prompt_registry import ref_key
from vts.services.reprocess import RunInProgress

PLAYER_URI = "ui://vts/player"
SEARCH_URI = "ui://vts/search"
SUMMARY_URI = "ui://vts/summary"
SPEAKERS_URI = "ui://vts/speakers"

# Blocks per page. A block is one ASR segment or speaker turn, so a two-hour
# recording is a handful of pages, and no single result carries the whole
# transcript — a host may show structuredContent to the model.
PAGE_BLOCKS = 100


def page_of_blocks(
    blocks: list[dict[str, Any]], cursor: str | None, size: int = PAGE_BLOCKS
) -> tuple[list[dict[str, Any]], str | None]:
    """One page of blocks and the cursor for the next, None on the last page.

    The cursor is opaque to clients; it is the offset of the next block. A
    cursor that is not one this function produced is a caller mistake, said
    plainly rather than answered with an empty page that would read as "the
    transcript ends here".
    """
    start = 0
    if cursor:
        try:
            start = int(cursor)
        except ValueError:
            raise ToolError("invalid cursor") from None
        if start < 0 or start > len(blocks):
            raise ToolError("invalid cursor")
    end = start + size
    return blocks[start:end], (str(end) if end < len(blocks) else None)


def _summary_text(recording: Any, people: list[str], blocks: list[dict[str, Any]]) -> str:
    """The model-facing answer, and all a host without MCP Apps shows.

    Metadata only, no transcript text: the passage reading tools
    (`get_recording_transcript`) exist for that, with their own redaction
    choice, and the view shows the transcript to the user directly.
    """
    title = recording.title or "Untitled recording"
    parts = [f"Showing «{title}» in the VTS player."]
    if recording.duration_sec:
        minutes = round(recording.duration_sec / 60)
        parts.append(f"Duration about {minutes} min.")
    if people:
        parts.append("People: " + ", ".join(people) + ".")
    sentences = sum(len(b.get("sentences") or []) for b in blocks)
    if sentences:
        parts.append(f"{sentences} timed sentences.")
    else:
        parts.append("There is no transcript yet.")
    parts.append(
        f"To read or quote it, call get_recording_transcript with "
        f"recording_id={recording.id}."
    )
    return " ".join(parts)


def prompt_results_index(
    recording: Any, vendor_prompt: uuid.UUID | None,
) -> list[dict[str, str]]:
    """The prompt results a recording has, as [{ref, name}], for the view's
    switcher. Only completed ones whose file is there: a pending entry has no
    text to show, and a vanished file would open as an error (vts-lzad). The
    summary file of an old recording (before results were recorded
    as results) counts as "system:summary". A result of the vendor prompt
    that is not the recording's summary (it has two refs, and both may have
    one) is named "Another summary", so the two can be told apart."""
    from pathlib import Path

    from vts.services.recording_artifacts import (
        is_vendor_ref,
        readable_result_entries,
        recording_summary,
    )

    current = recording_summary(recording, vendor_prompt)

    def name_of(source: str, ident: str, name: str | None) -> str:
        if not is_vendor_ref(source, ident, vendor_prompt):
            return name or ref_key(source, ident)
        if current is not None and (current.source, current.id) != (source, ident):
            return "Another summary"
        return name or "Summary"

    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in readable_result_entries(recording):
        if entry.get("status") not in (None, "completed"):
            continue
        ref = ref_key(entry.get("source", ""), entry.get("id", ""))
        if ref in seen or ref == ":":
            continue
        seen.add(ref)
        name = str(entry["name"]) if entry.get("name") else None
        out.append({"ref": ref, "name": name_of(str(entry["source"]), str(entry["id"]), name)})
    summary = getattr(recording, "summary_path", None)
    if "system:summary" not in seen and summary and Path(summary).exists():
        out.insert(0, {"ref": "system:summary", "name": name_of("system", "summary", None)})
    return out


_MATCH_OUTCOMES = ("auto", "grey", "miss")


def voice_options(match: dict[str, Any], people: list[dict[str, str]]) -> list[dict[str, Any]]:
    """The people a voice can be bound to, in the web dialog's order: the
    matcher's candidates by distance, then everyone else by name (no distance
    to compare — not "infinitely far")."""
    candidates = [c for c in match.get("candidates") or [] if isinstance(c, dict)]
    ranked = sorted(candidates, key=lambda c: float(c.get("distance") or 0))
    ids = {str(c.get("speaker_id")) for c in ranked}
    rest = sorted((p for p in people if str(p["id"]) not in ids), key=lambda p: str(p["name"]))
    return [
        {"speaker_id": str(c.get("speaker_id")), "name": c.get("name"), "distance": c.get("distance")}
        for c in ranked
    ] + [{"speaker_id": str(p["id"]), "name": p["name"], "distance": None} for p in rest]


def resolution_for_choice(
    label: str, match: dict[str, Any], choice: dict[str, Any], people: list[dict[str, str]]
) -> dict[str, Any]:
    """Turn a view's plain choice for one voice into the resolution the save
    service takes — the same mapping as the web dialog's buildResolutions /
    resolveOutcomeCode (vts/static/app.js), so the calibration data stays
    meaningful whichever UI saved it.

    choice: {"kind": "person", "speaker_id"} | {"kind": "new", "new_name"} |
            {"kind": "anonymous"}, plus optional "is_noise", "add_fragment".
    """
    outcome = match.get("outcome") if match.get("outcome") in _MATCH_OUTCOMES else "miss"
    options = voice_options(match, people)
    matched = str(match["speaker_id"]) if match.get("speaker_id") else None
    kind = choice.get("kind")
    selection = str(choice.get("speaker_id") or "") if kind == "person" else None
    if kind == "person" and not selection:
        raise ToolError(f"{label}: a person needs speaker_id")
    if kind not in ("person", "new", "anonymous"):
        raise ToolError(f"{label}: unknown choice {kind!r}")
    bound = kind == "person"
    if outcome == "miss":
        code = "manual_match" if bound else "left_anonymous"
    elif outcome == "auto":
        code = "auto_accepted" if bound and selection == matched else "auto_overridden"
    else:  # grey
        if not bound:
            code = "left_anonymous"
        else:
            code = "confirmed" if options and selection == options[0]["speaker_id"] else "rejected"
    picked = next((o for o in options if o["speaker_id"] == selection), None)
    distance = picked["distance"] if picked and isinstance(picked["distance"], (int, float)) else (
        match.get("distance") if isinstance(match.get("distance"), (int, float)) else None
    )
    base = {
        "speaker_label": label,
        "outcome": code,
        "distance": distance,
        "is_noise": bool(choice.get("is_noise")),
    }
    # Unless the choice says, as in the web dialog: confirming an auto match
    # stores no voice sample (the matcher already knows the voice, and a
    # sample per confirmation is how samples piled up); a voice bound by hand
    # (grey, or an auto match given to someone else) keeps the clip.
    if outcome == "auto":
        default_fragment = selection != matched
    else:
        default_fragment = outcome != "miss"
    add_fragment = bool(choice.get("add_fragment", default_fragment))
    if kind == "new":
        name = str(choice.get("new_name") or "").strip()
        if name:
            return {**base, "action": "bind_new", "new_name": name, "add_fragment": True}
        return {**base, "action": "leave_anonymous", "add_fragment": False}
    if kind == "anonymous":
        return {**base, "action": "leave_anonymous", "add_fragment": False}
    if outcome == "auto" and selection == matched:
        return {**base, "action": "accept_auto", "speaker_id": selection, "add_fragment": add_fragment}
    return {**base, "action": "bind_existing", "speaker_id": selection, "add_fragment": add_fragment}


# How often the summary view asks how a regeneration is going.
REGENERATE_POLL_SEC = 5


# Why the voices cannot be shown or saved, for the code that says it.
_VOICES_REFUSED = {
    "files_unsettled": (
        "The recording's files could not be put back in order after a change that was "
        "interrupted. Try again later."
    ),
    "voices_changed": (
        "The recording's results have changed since its voices were listed, so nothing was "
        "saved. Show the voices again."
    ),
}


def _voices_refused(exc: HTTPException) -> Exception:
    text = _VOICES_REFUSED.get(str(exc.detail))
    return ToolError(text) if text is not None else exc


def regenerate_state(
    recording: Any, *, unfinished: TaskStatus | None, vendor_prompt: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Whether the view may offer to re-run the prompts, and with which set
    preselected. Computed from the recording: it needs its media or its saved
    text, must not be archived and must have no unfinished run (the one run `reprocess_recording`
    would refuse). `unfinished` is that run's status: a run that has stopped
    (failed, paused, waiting for the user) reads `run_<status>`, one that goes
    on by itself `run_in_progress`. `vendor_prompt` is the id of the user's
    row of the vendor prompt: an order may name the summary by it, while the
    view's boxes (`list_prompts`) name it system:summary."""
    from vts.services.reprocess import ReprocessRefused, check_recording_state

    options = recording.options if isinstance(recording.options, dict) else {}
    current: list[str] = []
    for p in options.get("prompts") or []:
        if not isinstance(p, dict):
            continue
        ref = ref_key(p.get("source", ""), p.get("id", ""))
        if vendor_prompt is not None and ref == ref_key("user", str(vendor_prompt)):
            ref = "system:summary"
        if ref not in current:
            current.append(ref)
    reason: str | None = None
    try:
        check_recording_state(recording)
    except ReprocessRefused as exc:
        reason = exc.reason
    if reason is None and unfinished is not None:
        reason = f"run_{unfinished.value}" if can_resume(unfinished) else "run_in_progress"
    return {
        "available": reason is None,
        "reason": reason,
        "current": current,
        "poll_sec": REGENERATE_POLL_SEC,
    }


def media_origin(public_base_url: str | None) -> str | None:
    """The origin media links point at: scheme and host of the public base
    URL, nothing else. None without one — then there is no media in the view,
    only the transcript (spec §5)."""
    if not public_base_url:
        return None
    parts = urlsplit(public_base_url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}"


def player_app_config(public_base_url: str | None) -> AppConfig:
    """The view's CSP. No connectDomains: every byte of data goes through
    tools. resourceDomains is the media origin only — the host turns it into
    media-src, which is what lets <video> load a signed link."""
    origin = media_origin(public_base_url)
    csp = ResourceCSP(resource_domains=[origin]) if origin else None
    return AppConfig(prefers_border=True, csp=csp)


def register(mcp: FastMCP) -> None:
    @mcp.resource(
        PLAYER_URI,
        name="vts_player",
        description="VTS player: a recording's transcript with timecodes and speakers.",
        mime_type=UI_MIME_TYPE,
        app=player_app_config(get_settings().public_base_url),
    )
    def _player_view() -> str:
        return player_view_html()

    @mcp.resource(
        SEARCH_URI,
        name="vts_search",
        description="VTS search results: passages that open the player on their moment.",
        mime_type=UI_MIME_TYPE,
        # Same CSP as the player: the view plays media once a passage is open.
        app=player_app_config(get_settings().public_base_url),
    )
    def _search_view() -> str:
        return search_view_html()

    @mcp.resource(
        SUMMARY_URI,
        name="vts_summary",
        description="VTS summary: a recording's summary and other prompt results.",
        mime_type=UI_MIME_TYPE,
        app=AppConfig(prefers_border=True),
    )
    def _summary_view() -> str:
        return summary_view_html()

    @mcp.resource(
        SPEAKERS_URI,
        name="vts_speakers",
        description="VTS speakers: who each voice of a recording is.",
        mime_type=UI_MIME_TYPE,
        # Plays voice clips from the public origin, like the player's media.
        app=player_app_config(get_settings().public_base_url),
    )
    def _speakers_view() -> str:
        return speakers_view_html()

    async def _recording_blocks(recording_id: uuid.UUID) -> tuple[Any, list[dict[str, Any]], list[str]]:
        factory = get_db_session_factory()
        async with factory() as session:
            user, _settings = await mcp_authenticate(session)
            repo = Repo(session)
            recording = await repo.get_recording_for_user(uuid.UUID(user.id), recording_id)
            if recording is None:
                raise HTTPException(status_code=404, detail="Recording not found")
            blocks = await load_recording_player_blocks(recording, session)
            # Names belong to the recording (vts-0ze3): a detached one keeps them.
            names = await repo.speaker_names_for_recordings(
                recording.user_id, [recording.id]
            )
            people = list(names.get(recording.id, []))
            return recording, blocks, people

    @mcp.tool(
        name="show_recording",
        annotations=READ_ONLY,
        app=AppConfig(resource_uri=PLAYER_URI),
    )
    async def _show_recording(
        recording_id: uuid.UUID,
        at_sec: float | None = None,
    ) -> ToolResult:
        """Show a recording to the user in the VTS player: its transcript with
        timecodes and speakers, which they can scroll and click.

        Use this when the user wants to SEE a recording or a moment in it —
        for example after `search_transcripts`, pass the hit's `recording_id`
        and its `start_sec` as `at_sec` to open the player on that passage.

        The text answer is a short summary, not the transcript. To read or
        quote the content yourself, use `get_recording_transcript`.
        """
        recording, blocks, people = await _recording_blocks(recording_id)
        shown = shown_player_blocks(blocks)
        first, next_cursor = page_of_blocks(shown, None)
        return ToolResult(
            content=_summary_text(recording, people, shown),
            structured_content={
                "recording_id": str(recording.id),
                "title": recording.title,
                "duration_sec": recording.duration_sec,
                "people": people,
                "at_sec": at_sec,
                "blocks": first,
                "next_cursor": next_cursor,
            },
        )

    @mcp.tool(
        name="app_player_blocks",
        annotations=READ_ONLY,
        app=AppConfig(visibility=["app"]),
    )
    async def _app_player_blocks(recording_id: uuid.UUID, cursor: str) -> ToolResult:
        """Next page of a recording's player blocks, for the VTS player view.
        Called by the view, not by the model."""
        _recording, blocks, _people = await _recording_blocks(recording_id)
        page, next_cursor = page_of_blocks(shown_player_blocks(blocks), cursor)
        return ToolResult(
            content=f"{len(page)} blocks",
            structured_content={"blocks": page, "next_cursor": next_cursor},
        )

    @mcp.tool(
        name="app_media_url",
        annotations=READ_ONLY,
        app=AppConfig(visibility=["app"]),
    )
    async def _app_media_url(recording_id: uuid.UUID) -> ToolResult:
        """A short-lived signed link to a recording's media, for the VTS player
        view. Called by the view, not by the model."""
        from vts.api._helpers.base import _find_media_file
        from vts.services.media_kind import media_kind
        from vts.services.media_urls import media_signing_key, signed_media_path

        factory = get_db_session_factory()
        async with factory() as session:
            user, settings = await mcp_authenticate(session)
            recording = await Repo(session).get_recording_for_user(
                uuid.UUID(user.id), recording_id
            )
            if recording is None:
                raise HTTPException(status_code=404, detail="Recording not found")
        origin = media_origin(settings.public_base_url)
        media_file = _find_media_file(recording.artifact_dir)
        if origin is None or media_file is None:
            # Not an error: the view shows the transcript without a player.
            reason = "no public address configured" if origin is None else "no media"
            return ToolResult(
                content=f"No media: {reason}.",
                structured_content={"url": None, "kind": None, "expires_at": None, "reason": reason},
            )
        path, exp = signed_media_path(
            media_signing_key(settings), recording.id, uuid.UUID(user.id)
        )
        return ToolResult(
            content="Signed media link issued.",
            structured_content={
                "url": origin + path,
                "kind": media_kind(media_file),
                "expires_at": exp,
                "reason": None,
            },
        )

    @mcp.tool(
        name="show_summary",
        annotations=READ_ONLY,
        app=AppConfig(resource_uri=SUMMARY_URI),
    )
    async def _show_summary(recording_id: uuid.UUID, ref: str = "summary") -> ToolResult:
        """Show a recording's summary to the user in the VTS summary view,
        with a switcher to the recording's other prompt results (memos, custom
        prompts).

        `ref` picks the result shown first: "summary" (default) or
        "user:<prompt-uuid>". The text answer names the recording and the
        results it has, not their text; to read or quote a result yourself,
        use `get_recording_prompt_result`.
        """
        from vts.mcp.tools_registry.recordings import recording_prompt_result
        from vts.services.recording_artifacts import (
            SUMMARY_WORD,
            is_summary_request,
            is_vendor_ref,
            recording_result_entries,
            recording_summary,
        )

        factory = get_db_session_factory()
        async with factory() as session:
            user, _settings = await mcp_authenticate(session)
            repo = Repo(session)
            recording = await repo.get_recording_for_user(uuid.UUID(user.id), recording_id)
            if recording is None:
                raise HTTPException(status_code=404, detail="Recording not found")
            unfinished = await repo.unfinished_run_for_recording(uuid.UUID(user.id), recording.id)
            vendor_prompt = await repo.vendor_prompt_id(uuid.UUID(user.id))
        regenerate = regenerate_state(
            recording,
            unfinished=TaskStatus(unfinished.status) if unfinished is not None else None,
            vendor_prompt=vendor_prompt,
        )
        index = prompt_results_index(recording, vendor_prompt)
        summary = recording_summary(recording, vendor_prompt)
        try:
            result = recording_prompt_result(recording, ref, vendor_prompt=vendor_prompt)
            wanted, markdown = ref_key(result.source, result.id), result.content
        except HTTPException as exc:
            # A result the recording knows of but cannot serve yet — a
            # regeneration deletes the files and marks the entries pending —
            # still opens the view, empty, with its regenerate state, so the
            # user sees the work under way instead of an error (vts-lzad).
            # A ref the recording never had stays an error naming what exists.
            wanted = (ref or "").strip() or SUMMARY_WORD
            source, _, ident = wanted.partition(":")
            known = is_summary_request(ref) or is_vendor_ref(source, ident, vendor_prompt) or any(
                ref_key(e.get("source", ""), e.get("id", "")) == wanted
                for e in recording_result_entries(recording)
            )
            if exc.status_code != 404 or not known:
                raise
            markdown = ""
        title = recording.title or "Untitled recording"
        names = ", ".join(r["name"] for r in index) or "none"
        return ToolResult(
            content=(
                f"Showing «{title}» ({wanted}) in the VTS summary view"
                + ("" if markdown else " — its text is not available yet")
                + f". Results available: {names}. To read or quote one, call "
                f"get_recording_prompt_result with recording_id={recording.id}."
            ),
            structured_content={
                "recording_id": str(recording.id),
                "title": recording.title,
                "ref": wanted,
                # Which of the results is the summary; null while there is none.
                "summary_ref": ref_key(summary.source, summary.id) if summary else None,
                "markdown": markdown,
                "results": index,
                "regenerate": regenerate,
            },
        )

    async def _speakers_context(session: Any, user_id: uuid.UUID, recording_id: uuid.UUID):
        """The recording, its task (or None), the enriched matches (or None)
        and the user's people. The files are settled first: the voices listed
        must be those of the version the recording shows."""
        from vts.services.speaker_resolution import settle_voices, speaker_matches_view

        repo = Repo(session)
        recording = await repo.get_recording_for_user(user_id, recording_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Recording not found")
        task = None
        if recording.source_task_id is not None:
            try:
                await settle_voices(session, user_id, recording.source_task_id)
            except HTTPException as exc:
                raise _voices_refused(exc) from exc
            # Another run may have become the current one meanwhile.
            recording = await session.get(Recording, recording_id, populate_existing=True)
            if recording is None:
                raise HTTPException(status_code=404, detail="Recording not found")
        if recording.source_task_id is not None:
            task = await repo.get_task_for_user(user_id, recording.source_task_id)
        matches = await speaker_matches_view(repo, user_id, task) if task is not None else None
        people = [{"id": str(sp.id), "name": sp.name} for sp in await repo.list_speakers(user_id)]
        return recording, task, matches, people

    @mcp.tool(
        name="show_speakers",
        annotations=READ_ONLY,
        app=AppConfig(resource_uri=SPEAKERS_URI),
    )
    async def _show_speakers(recording_id: uuid.UUID) -> ToolResult:
        """Show the voices of a recording to the user in the VTS speakers view,
        where they can listen to each voice and say who it is — bind it to a
        person, create a new one, leave it anonymous or mark it noise.

        The text answer lists the voices and who they are bound to now. The
        view saves through the same code as the VTS web UI's speaker dialog.
        """
        from vts.api._helpers.serialization import can_resolve_speakers_task
        from vts.services.speaker_resolution import preview_counts

        factory = get_db_session_factory()
        async with factory() as session:
            user, _settings = await mcp_authenticate(session)
            recording, task, matches, people = await _speakers_context(
                session, uuid.UUID(user.id), recording_id
            )
        title = recording.title or "Untitled recording"
        if task is None or matches is None:
            reason = "task_deleted" if task is None else "not_diarized"
            return ToolResult(
                content=(
                    f"«{title}» has no voices to show: "
                    + ("the task that produced it was deleted." if task is None
                       else "it was not processed with speaker separation.")
                ),
                structured_content={"recording_id": str(recording.id), "title": recording.title,
                                    "voices": [], "people": people, "editable": False,
                                    "reason": reason, "awaiting_input": False},
            )
        counts = preview_counts(task.artifact_dir)
        voices = []
        # In the matcher's order (SPEAKER_00, 01, ...), as the web dialog lists them.
        for label, match in matches.items():
            if not isinstance(match, dict):
                continue
            voices.append({
                "label": label,
                "display_label": match.get("display_label") or label,
                "outcome": match.get("outcome") if match.get("outcome") in _MATCH_OUTCOMES else "miss",
                "matched_speaker_id": str(match["speaker_id"]) if match.get("speaker_id") else None,
                "decided_speaker_id": match.get("decided_speaker_id"),
                "decided_name": match.get("decided_name"),
                "decided_is_noise": match.get("decided_is_noise"),
                "options": voice_options(match, people),
                "clips": counts.get(label, 0),
            })
        editable = can_resolve_speakers_task(task)
        awaiting = getattr(task.status, "value", str(task.status)) == "awaiting_input"
        lines = []
        for v in voices:
            who = "noise" if v["decided_is_noise"] else (v["decided_name"] or "not identified")
            lines.append(f"{v['display_label']}: {who}")
        return ToolResult(
            content=f"Showing the voices of «{title}» in the VTS speakers view. " + "; ".join(lines) + ".",
            structured_content={"recording_id": str(recording.id), "title": recording.title,
                                "voices": voices, "people": people, "editable": editable,
                                "reason": None if editable else f"task_{task.status.value}",
                                "awaiting_input": awaiting},
        )

    @mcp.tool(
        name="app_speaker_preview_url",
        annotations=READ_ONLY,
        app=AppConfig(visibility=["app"]),
    )
    async def _app_speaker_preview_url(recording_id: uuid.UUID, label: str, index: int = 0) -> ToolResult:
        """A short-lived signed link to one preview clip of a voice, for the
        VTS speakers view. Called by the view, not by the model."""
        from urllib.parse import quote

        from vts.services.media_urls import media_signing_key, signed_path
        from vts.services.speaker_resolution import preview_clip_path

        factory = get_db_session_factory()
        async with factory() as session:
            user, settings = await mcp_authenticate(session)
            recording = await Repo(session).get_recording_for_user(uuid.UUID(user.id), recording_id)
            if recording is None:
                raise HTTPException(status_code=404, detail="Recording not found")
        origin = media_origin(settings.public_base_url)
        if origin is None or preview_clip_path(recording.artifact_dir, label, index) is None:
            reason = "no public address configured" if origin is None else "no clip"
            return ToolResult(content=f"No clip: {reason}.",
                              structured_content={"url": None, "expires_at": None, "reason": reason})
        path = f"/api/recordings/{recording.id}/speaker-previews/{quote(label, safe='')}/{int(index)}/audio"
        signed, exp = signed_path(media_signing_key(settings), path, uuid.UUID(user.id))
        return ToolResult(content="Signed clip link issued.",
                          structured_content={"url": origin + signed, "expires_at": exp, "reason": None})

    @mcp.tool(
        name="app_resolve_speakers",
        annotations=UPDATE,
        app=AppConfig(visibility=["app"]),
    )
    async def _app_resolve_speakers(
        recording_id: uuid.UUID,
        voices: dict[str, dict[str, Any]],
        continue_task: bool = False,
    ) -> ToolResult:
        """Save who each voice of a recording is, from the VTS speakers view.
        `voices` maps a voice label to {"kind": "person"|"new"|"anonymous",
        "speaker_id"?, "new_name"?, "is_noise"?, "add_fragment"?}. Called by
        the view, not by the model."""
        from types import SimpleNamespace

        from vts.services.diarization import create_diarization_backend
        from vts.services.redis_client import make_redis
        from vts.services.speaker_resolution import resolve_and_continue

        if not voices:
            raise ToolError("nothing to save")
        factory = get_db_session_factory()
        async with factory() as session:
            user, settings = await mcp_authenticate(session)
            user_id = uuid.UUID(user.id)
            recording, task, matches, people = await _speakers_context(session, user_id, recording_id)
            if task is None:
                raise ToolError("The task that produced this recording was deleted; its voices cannot be changed.")
            if matches is None:
                raise ToolError("This recording was not processed with speaker separation.")
            resolutions = []
            for label, choice in voices.items():
                if label not in matches or not isinstance(matches[label], dict):
                    raise ToolError(f"unknown voice: {label}")
                # The fields the save service reads, with the web request's
                # defaults for the ones a choice does not set.
                fields = {"speaker_id": None, "new_name": None, "voice_sample_id": None}
                fields.update(resolution_for_choice(label, matches[label], choice or {}, people))
                resolutions.append(SimpleNamespace(**fields))
            redis = make_redis(settings.redis_url)
            try:
                results, queued = await resolve_and_continue(
                    session,
                    user_id=user_id,
                    task_id=task.id,
                    resolutions=resolutions,
                    continue_task=bool(continue_task),
                    redis=redis,
                    settings=settings,
                    diarization=create_diarization_backend(
                        settings.diarization_url, settings.diarization_backend
                    ),
                )
            except RunInProgress:
                raise ToolError(
                    "The voices were saved, but the task cannot continue: a newer "
                    "run of this recording is still in progress."
                ) from None
            except HTTPException as exc:
                raise _voices_refused(exc) from exc
            finally:
                await redis.aclose()
        return ToolResult(
            content=f"Saved {len(results)} voice(s).",
            structured_content={"results": results, "continued": queued},
        )

