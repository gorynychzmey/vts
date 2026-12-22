"""Recordings as MCP tools (vts-lib3).

The task tools came first, when a task WAS the recording. Since the split a
task is a job and a recording is what it produced — and `search_transcripts`
already returns `recording_id` as the identifier to keep. Without these tools
that identifier could not be used to read anything, so an assistant that found
a passage had to hop back to a task that may no longer exist.

These are the tools for the ARCHIVE. The task-scoped ones remain for asking
about a run in progress.
"""
from __future__ import annotations

import copy
import logging
import uuid
from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.base import ToolResult

from vts.db.models import Recording, Task, TaskStatus
from vts.db.repo import RecordingFilters, Repo
from vts.db.session import get_db_session_factory
from vts.mcp.auth import mcp_authenticate
from vts.mcp.annotations import DESTRUCTIVE, READ_ONLY, REPROCESS, UPDATE
from vts.mcp.schemas import (
    PeopleList,
    PromptResult,
    PersonInfo,
    RecordingInfo,
    RecordingList,
    RecordingTranscript,
    ReprocessOptionsIn,
    TagInfo,
    TranscriptEntry,
)
from vts.services.diarization.merge import label_map, speaker_label_word
from vts.services.prompt_registry import ref_key
from vts.services.reprocess_stages import Stage
from vts.services.subtitles import render_webvtt
from vts.api._helpers.artifact_store import recording_label_language
from vts.api._helpers.recordings import rename_recording
from vts.api._helpers.task_input import tag_filter_or_none, tag_names_lenient, tag_names_or_422
from vts.services.recording_artifacts import (
    RecordingArtifactMissing,
    read_recording_result,
    read_recording_transcript,
    recording_result_entries,
    recording_transcript_entries,
)


def _info(
    recording: Recording, *, people: list[str] | None = None, tags: list[str] | None = None,
) -> RecordingInfo:
    from pathlib import Path

    from vts.api._helpers.base import _find_media_file

    transcript = recording.transcript_path
    summary = recording.summary_path
    return RecordingInfo(
        id=recording.id,
        source_task_id=recording.source_task_id,
        people=list(people or []),
        tags=list(tags or []),
        title=recording.title,
        duration_sec=recording.duration_sec,
        language=recording.language,
        has_transcript=bool(transcript and Path(transcript).exists()),
        has_summary=bool(summary and Path(summary).exists()),
        has_media=_find_media_file(recording.artifact_dir) is not None,
        state=recording.state.value,
        created_at=recording.created_at,
        listed_at=recording.listed_at,
        archived_at=recording.archived_at,
    )


logger = logging.getLogger(__name__)


def recording_prompt_result(recording: Recording, ref: str) -> PromptResult:
    """One prompt result of a recording (a summary, a memo), by "source:id".

    Shared by `get_recording_prompt_result` and the MCP Apps summary view
    (vts-vtma.5). Raises 404 naming the refs that do exist.
    """
    wanted = (ref or "").strip() or "system:summary"
    source, _, ident = wanted.partition(":")
    # The entry stores a PATH, not the text: a reader looking for a "text" key
    # returned 200 with empty content once, and a caller cannot tell an empty
    # summary from a broken reader. The oldest recordings have no entry for the
    # summary at all; for them `summary_path` is the only copy. No stored path
    # means "not ready", as over HTTP: a default-named outputs/summary.md left
    # behind by a restart is the summary being replaced (vts-lzad).
    try:
        content = read_recording_result(recording, source, ident)
    except RecordingArtifactMissing:
        content = None
    if content is not None:
        return PromptResult(
            task_id=recording.source_task_id,
            source=source,
            id=ident,
            content=content,
        )
    available = [
        ref_key(e.get("source", ""), e.get("id", ""))
        for e in recording_result_entries(recording)
    ]
    raise HTTPException(
        status_code=404,
        detail=(
            f"No prompt result {wanted!r} for this recording"
            + (f"; available: {', '.join(available)}" if available else "")
        ),
    )


_NOTHING_CHANGED = "nothing_changed: pass start_stage to recompute unchanged settings"
_REFUSALS = {
    "archived": "archived: the recording is archived and cannot be reprocessed.",
    "no_media": "no_media: the recording's media is gone, so there is nothing to process again.",
    "stage_after_change": (
        "stage_after_change: start_stage comes after the first changed setting; "
        "start there or earlier (dry_run=true lists the stages)."
    ),
    "language_unknown": (
        "language_unknown: the recording's language is not known, so a run that keeps "
        "its transcription cannot start; give options.language or start earlier."
    ),
}


def _refusal_text(exc: Exception) -> str:
    """A ReprocessRefused as the tools say it. An unknown prompt is named."""
    text = getattr(exc, "text", None)
    if text:
        return text
    reason = getattr(exc, "reason", str(exc))
    return _REFUSALS.get(reason, reason)


# What the user can do in the web app about a run that has stopped. No tool
# does it, and waiting changes nothing.
_STOPPED_RUN_ACTIONS = {
    TaskStatus.failed: "retry it or cancel it",
    TaskStatus.paused: "resume it or cancel it",
    TaskStatus.awaiting_input: "name its voices, resume it or cancel it",
}


def _run_in_progress_text(run: Task) -> str:
    status = TaskStatus(run.status)
    action = _STOPPED_RUN_ACTIONS.get(status)
    if action is not None:
        # The summary view reads the status from this wording
        # (vts/mcp/ui/summary_main.js).
        return (
            f"run_in_progress: run {run.id} of this recording is {status.value} and does not "
            f"continue by itself; {action} in the VTS web app, then try again."
        )
    return (
        f"run_in_progress: run {run.id} of this recording is still unfinished; "
        f"call wait_for_task with task_id={run.id} and retry once it has finished."
    )


async def _effective_options(
    repo: Repo, user_id: uuid.UUID, recording: Recording,
    given: ReprocessOptionsIn | None, *, validate: bool = True,
) -> tuple[dict, dict, list[str]]:
    """`(effective, order, dropped)`: the recording's own order overlaid with
    the settings given, in the shape the web API's reprocess takes.

    Delivery given in the call is validated and refused when a target is gone.
    Inherited delivery is filtered to the targets that still exist: the dead
    ones are dropped and named in `dropped`, so an old order never blocks a
    reprocess. `order` is `effective` with the inherited delivery as it was,
    which is what changed settings are judged by."""
    from vts.api.schemas import TaskOptionsIn
    from vts.services.delivery_submit import DeliveryValidationError, validate_delivery_refs
    from vts.services.prompt_registry import parse_ref
    from vts.services.recording_meta import ORDER_OPTION_KEYS

    stored = recording.options if isinstance(recording.options, dict) else {}
    merged = {k: copy.deepcopy(stored[k]) for k in ORDER_OPTION_KEYS if k in stored}
    changes = given.model_dump(exclude_unset=True) if given is not None else {}
    for key, value in changes.items():
        # An explicit null clears the language (detection); elsewhere it is "not given".
        if value is None and key != "language":
            continue
        merged[key] = value
    if changes.get("prompts") is not None:
        refs: list[dict[str, str]] = []
        for raw in changes["prompts"]:
            try:
                source, ident = parse_ref(raw)
            except ValueError as exc:
                raise ToolError(str(exc)) from None
            ref = {"source": source, "id": ident}
            if ref not in refs:
                refs.append(ref)
        merged["prompts"] = refs
    effective = TaskOptionsIn.model_validate(merged).model_dump()
    order = copy.deepcopy(effective)
    dropped: list[str] = []
    if not validate:
        return effective, order, dropped
    # Validated as REST does; the stored shape has no empty keys.
    if changes.get("delivery") is not None:
        try:
            effective["delivery"] = await validate_delivery_refs(
                repo, user_id, effective.get("delivery")
            )
        except DeliveryValidationError as exc:
            raise ToolError(str(exc)) from None
        return effective, copy.deepcopy(effective), dropped
    # Only a target that no longer exists is dropped. One whose adapter is
    # not loaded right now stays: its delivery parks in `waiting_adapter`
    # until the plugin is back, as for any delivery that was not given.
    kept: list[dict] = []
    for entry in effective.get("delivery") or []:
        target = None
        try:
            target = await repo.get_delivery_target(user_id, uuid.UUID(str(entry.get("deliver_to"))))
        except ValueError:
            pass
        if target is None:
            dropped.append(str(entry.get("deliver_to")))
            continue
        kept_entry = {"deliver_to": str(target.id)}
        if entry.get("variant"):
            kept_entry["variant"] = str(entry["variant"])
        kept.append(kept_entry)
    effective["delivery"] = kept
    return effective, order, dropped


def register(mcp: FastMCP) -> None:
    """Register this domain's tools on `mcp`."""

    @mcp.tool(name="list_recordings", annotations=READ_ONLY)
    async def _list_recordings(
        limit: int = 50,
        offset: int = 0,
        q: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        diarized: bool | None = None,
        person: str | None = None,
        before_ts: datetime | None = None,
        before_id: uuid.UUID | None = None,
        after_ts: datetime | None = None,
        after_id: uuid.UUID | None = None,
        order: Literal["asc", "desc"] = "desc",
        task_ids: list[uuid.UUID] | None = None,
        tags: list[str] | None = None,
        tag_match: Literal["all", "any"] = "all",
    ) -> RecordingList:
        """List the recordings in the library, newest first (by when each got
        its text, `listed_at`).

        Page with `limit`/`offset`, or with cursors: `before_ts` + `before_id`
        (the `listed_at` and `id` of the last item seen) for older ones,
        `after_ts` + `after_id` with `order="asc"` for newer ones. `task_ids`
        keeps only the recordings of those tasks.

        A recording is a processed video or audio file that stays available
        after the job that produced it is gone. Use `id` from here with
        `get_recording_transcript`. Recordings without any transcript yet are
        not listed; each item's `state` says whether its results are final.

        Each item carries `people` — the names identified by voice, empty when
        the recording was not diarised. Filter with `person` (a name, matched
        case-insensitively on any part) or `diarized` to get only recordings
        that do or do not have identified voices.

        `total` counts everything matching the filters, not this page. With
        `offset` paging, `offset` + len(items) < total means there is more to
        fetch; with cursors, a page shorter than `limit` means the end.

        Each item carries `tags`, its tag names. Filter with `tags` (names,
        case-insensitive): `tag_match="all"` (default) keeps recordings that
        carry every one of them — an unknown name then matches nothing —
        and `"any"` keeps those carrying at least one. `list_tags` shows the
        names that exist.
        """
        if order not in ("asc", "desc"):
            raise ValueError("order must be 'asc' or 'desc'")
        if (before_ts is None) != (before_id is None):
            raise ValueError("before_ts and before_id must be supplied together")
        if (after_ts is None) != (after_id is None):
            raise ValueError("after_ts and after_id must be supplied together")
        before = (before_ts, before_id) if before_ts is not None else None
        after = (after_ts, after_id) if after_ts is not None else None
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            user_id = uuid.UUID(user.id)
            repo = Repo(session)

            # Both voice filters resolve to a set of recording ids: the
            # bindings belong to the recording (vts-0ze3), whichever run made
            # them and whether or not it still exists. An explicit `task_ids`
            # applies as well; the recordings must satisfy both.
            recording_ids = exclude_ids = None
            if person or diarized is not None:
                if person:
                    matched: list[uuid.UUID] = []
                    for sp in await repo.speakers_by_name(user_id, person):
                        matched.extend(
                            await repo.recordings_featuring_speaker(user_id, sp.id)
                        )
                    ids = list(dict.fromkeys(matched))
                else:
                    ids = await repo.diarized_recording_ids(user_id)
                if person or diarized:
                    # Nobody matched: an empty page is the honest answer, not
                    # the unfiltered list.
                    if not ids:
                        return RecordingList(items=[], total=0)
                    recording_ids = ids
                else:
                    exclude_ids = ids

            filters = RecordingFilters(
                q=q, created_from=created_from, created_to=created_to,
                task_ids=task_ids,
                recording_ids=recording_ids, exclude_recording_ids=exclude_ids,
                tags=tag_filter_or_none(tags), tag_match=tag_match,
            )
            items = await repo.list_recordings(
                user_id,
                limit=max(1, min(int(limit), 200)),
                offset=max(0, int(offset)),
                before=before, after=after, order=order,
                filters=filters,
            )
            total = await repo.count_recordings(user_id, filters=filters)

            # Names belong to the recording (vts-0ze3): a detached one keeps them.
            people = await repo.speaker_names_for_recordings(
                user_id, [r.id for r in items]
            )
            tags_by_recording = await repo.tags_for_recordings([r.id for r in items])
            return RecordingList(
                items=[
                    _info(
                        r,
                        people=people.get(r.id, []),
                        tags=[t.name for t in tags_by_recording.get(r.id, [])],
                    )
                    for r in items
                ],
                total=total,
            )

    @mcp.tool(name="list_tags", annotations=READ_ONLY)
    async def _list_tags() -> list[TagInfo]:
        """List the caller's tags with how many recordings carry each, sorted
        by name. A tag no recording carries is listed with count 0. Use the
        names with `list_recordings(tags=...)`, `list_tasks(tags=...)` and
        `tag_recording`. `id` is what a preset's `options.tags` holds."""
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            rows = await Repo(session).list_tags(uuid.UUID(user.id))
            return [TagInfo(id=tag.id, name=tag.name, count=count) for tag, count in rows]

    @mcp.tool(name="tag_recording", annotations=UPDATE)
    async def _tag_recording(
        recording_id: uuid.UUID,
        add: list[str] | None = None,
        remove: list[str] | None = None,
    ) -> list[str]:
        """Add and/or remove tags on a recording; returns its tag names after
        the change, sorted by name.

        `add` creates tags that do not exist yet; `remove` ignores names the
        recording does not carry. Other tags on the recording are left alone,
        and a tag no recording carries any more stays in `list_tags` with
        count 0. Names are trimmed, compared case-insensitively and at most 64
        characters; an invalid name in `add` is rejected before anything
        changes, while `remove` is lenient: a name that cannot match any tag
        is simply not removed.
        """
        add_names = tag_names_or_422(add)
        remove_names = tag_names_lenient(remove)
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            repo = Repo(session)
            recording = await repo.get_recording_for_user(uuid.UUID(user.id), recording_id)
            if recording is None:
                raise HTTPException(status_code=404, detail="Recording not found")
            tags = await repo.change_recording_tags(recording, add_names, remove_names)
            await session.commit()
            return [t.name for t in tags]

    @mcp.tool(name="list_people", annotations=READ_ONLY)
    async def _list_people() -> PeopleList:
        """List the people in the voice registry.

        These are the names that voice identification can attach to a speaker.
        Use a name with `list_recordings(person=...)` or `list_tasks(person=...)`
        to find where someone appears.

        `task_count` is how many tasks (runs) the recordings this person is
        identified in have. It is 0 for a person whose recordings have no
        task left; they are still found by `list_recordings(person=...)`.
        """
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            user_id = uuid.UUID(user.id)
            # By recording: a rerun counts, and so do runs of a recording
            # whose first run was deleted (vts-6ybt).
            counts = await Repo(session).run_counts_by_speaker(user_id)
            people = await Repo(session).list_speakers(user_id)
            return PeopleList(
                items=[
                    PersonInfo(
                        id=p.id,
                        name=p.name,
                        task_count=int(counts.get(p.id, 0)),
                        created_at=getattr(p, "created_at", None),
                    )
                    for p in people
                ],
                total=len(people),
            )

    @mcp.tool(name="get_recording_prompt_result", annotations=READ_ONLY)
    async def _get_recording_prompt_result(
        recording_id: uuid.UUID, ref: str = "system:summary",
    ) -> PromptResult:
        """Read one prompt result (a summary, a memo) of a RECORDING.

        The recording-scoped counterpart of `get_prompt_result`. Prefer it
        after `search_transcripts`: the results are snapshotted onto the
        recording, so they survive the deletion of the job that produced them,
        while the task-scoped tool 404s once the task is gone.

        `ref` is a "source:id" string — "system:summary" for the markdown
        summary, or "user:<prompt-uuid>" for a custom prompt.
        """
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            recording = await Repo(session).get_recording_for_user(
                uuid.UUID(user.id), recording_id
            )
            if recording is None:
                raise HTTPException(status_code=404, detail="Recording not found")
            return recording_prompt_result(recording, ref)

    @mcp.tool(name="reprocess_recording", annotations=REPROCESS)
    async def _reprocess_recording(
        recording_id: uuid.UUID,
        start_stage: Stage | None = None,
        options: ReprocessOptionsIn | None = None,
        resend: bool = True,
        dry_run: bool = False,
    ) -> ToolResult:
        """Process a finished recording again, as a new run from a chosen stage.

        `options` are the settings to change (language, audio_only, transcript,
        diarize, speaker_no_manual_stop, prompts as "source:id" refs, delivery);
        what is not given stays as the recording has it. `start_stage` is one
        of download, transcription, diarization, speaker_matching, clean_text,
        prompts, delivery. It defaults to the first stage a changed setting
        reaches, and may not come after it; when nothing changed it is
        required, and that stage is recomputed.

        The recording's current results are kept as a version first and come
        back if the run fails, so nothing is lost. A run takes minutes: follow
        the returned `task_id` with `wait_for_task`. `resend` delivers to every
        target again (false: only to targets not delivered to before). A
        recording has one unfinished run at a time: `run_in_progress` names it
        and says whether to wait for it or to finish it in the web app.
        A rerun is cancelled in the web app, which brings the previous results
        back; `delete_task` on it deletes the whole recording, every version
        included.

        `dry_run=true` checks everything a start checks and creates nothing: it
        returns `first_changed`, `stages` (which can be started from), `error`
        and `would_start`, the stage a real call would start at (null when it
        would be refused, with the reason in `error`).

        Delivery targets the recording had that no longer exist are left out
        of the run and named in `dropped_delivery`; a target named in `options`
        that does not exist is refused.
        """
        from vts.services.redis_bus import RedisBus
        from vts.services.redis_client import make_redis
        from vts.services.reprocess import (
            ReprocessRefused,
            RunInProgress,
            base_run_options,
            check_recording_state,
            check_start,
            preview_reprocess,
            start_reprocess,
        )

        factory = get_db_session_factory()
        async with factory() as session:
            user, settings = await mcp_authenticate(session)
            user_id = uuid.UUID(user.id)
            repo = Repo(session)
            recording = await repo.get_recording_for_user(user_id, recording_id)
            if recording is None:
                raise HTTPException(status_code=404, detail="Recording not found")
            # The recording's own state is judged before anything about the
            # settings, so an archived recording never reads "nothing changed".
            state_refusal: str | None = None
            try:
                check_recording_state(recording)
            except ReprocessRefused as exc:
                state_refusal = _refusal_text(exc)
            if state_refusal is not None and not dry_run:
                raise ToolError(state_refusal)

            settings_error: str | None = None
            try:
                effective, order, dropped = await _effective_options(
                    repo, user_id, recording, options
                )
            except ToolError as exc:
                if not dry_run:
                    raise
                # A dry run reports it; the stages shown are those of the
                # recording's own order.
                settings_error = str(exc)
                effective, order, dropped = await _effective_options(
                    repo, user_id, recording, None, validate=False
                )
            preview = preview_reprocess(recording, order, await base_run_options(repo, recording))
            start = start_stage or preview.first_changed

            refusal: str | None = state_refusal or settings_error
            if refusal is None:
                if start is None:
                    refusal = _NOTHING_CHANGED
                else:
                    try:
                        await check_start(repo, recording, user_id, effective, start, order)
                    except ReprocessRefused as exc:
                        refusal = _refusal_text(exc)
                    else:
                        unfinished = await repo.unfinished_run_for_recording(user_id, recording.id)
                        if unfinished is not None:
                            refusal = _run_in_progress_text(unfinished)

            if dry_run:
                return ToolResult(
                    content=(
                        f"Would start at {start.value}." if refusal is None and start is not None
                        else f"Would be refused: {refusal}"
                    ),
                    structured_content={
                        "first_changed": preview.first_changed.value if preview.first_changed else None,
                        "stages": [
                            {"stage": s.stage.value, "selectable": s.selectable} for s in preview.stages
                        ],
                        "error": refusal or preview.error,
                        "would_start": None if refusal or start is None else start.value,
                        "dropped_delivery": dropped,
                    },
                )
            if refusal is not None:
                raise ToolError(refusal)

            redis = make_redis(settings.redis_url)
            try:
                run = await start_reprocess(
                    session, RedisBus(redis, settings), user_id=user_id,
                    recording_id=recording_id, options=effective, start_stage=start,
                    resend=resend, order_options=order,
                )
            except RunInProgress:
                # Lost the race to another start: name the run that won.
                winner = await repo.unfinished_run_for_recording(user_id, recording_id)
                raise ToolError(
                    _run_in_progress_text(winner) if winner is not None else "run_in_progress"
                ) from None
            except ReprocessRefused as exc:
                if exc.status_code == 404:
                    raise HTTPException(status_code=404, detail=exc.reason) from None
                raise ToolError(_refusal_text(exc)) from None
            finally:
                await redis.aclose()
        return ToolResult(
            content=(
                f"Started run {run.id} of «{recording.title or 'Untitled recording'}» from "
                f"{start.value}. Follow it with wait_for_task."
            ),
            structured_content={
                "task_id": str(run.id), "start_stage": start.value, "status": "queued",
                "dropped_delivery": dropped,
            },
        )

    @mcp.tool(name="rename_recording", annotations=UPDATE)
    async def _rename_recording(recording_id: uuid.UUID, title: str) -> RecordingInfo:
        """Give a recording a name of its own.

        The name sticks: it is marked custom, so later processing of the same
        source will not overwrite it. Renaming a recording does NOT rename the
        task that produced it — they are separate objects, and the recording is
        the one that lasts.
        """
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            repo = Repo(session)
            recording = await repo.get_recording_for_user(
                uuid.UUID(user.id), recording_id
            )
            if recording is None:
                raise HTTPException(status_code=404, detail="Recording not found")
            await rename_recording(session, recording, title)
            await session.commit()
            await session.refresh(recording)
            tags = (await repo.tags_for_recordings([recording.id])).get(recording.id, [])
            return _info(recording, tags=[t.name for t in tags])

    @mcp.tool(name="get_recording_transcript", annotations=READ_ONLY)
    async def _get_recording_transcript(
        recording_id: uuid.UUID,
        variant: str = "raw",
        structured: bool = False,
        as_subtitles: bool = False,
        around_sec: float | None = None,
        window_sec: float = 60.0,
    ) -> RecordingTranscript:
        """Read a recording's transcript or summary.

        This is the tool to use after `search_transcripts`: pass the hit's
        `recording_id`. It works even when the originating task has been
        deleted — the recording keeps its own artifacts.

        `variant` is "raw" (the transcript), "redacted" (the processed one) or
        "summary".

        Set `structured=true` to get `entries` with timecodes and speakers
        instead of flat text — that is what lets you cite a passage rather than
        only quote it.

        With `around_sec` (and `structured=true`) only the passage around that
        second is returned. Prefer that when expanding a search hit: fetching a
        two-hour transcript to show one quote buries the part that mattered.

        Set `as_subtitles=true` to get the same passage as WebVTT — one text
        with timecodes and speaker names in it, ready to hand to a player or
        quote with positions. It honours `around_sec`, so a hit can be turned
        into a short subtitle excerpt rather than a whole file.
        """
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            repo = Repo(session)
            recording = await repo.get_recording_for_user(uuid.UUID(user.id), recording_id)
            if recording is None:
                raise HTTPException(status_code=404, detail="Recording not found")

            kind = variant if variant in {"raw", "redacted", "summary"} else "raw"
            try:
                if as_subtitles:
                    # Subtitles are a RENDERING of the same entries, not a
                    # separate artifact — so the window and speaker names come
                    # out identical to the structured form by construction.
                    entries = recording_transcript_entries(
                        recording, around_sec=around_sec, window_sec=window_sec
                    )
                    # A voice named in this recording speaks under that name;
                    # an unnamed one gets the localized speaker word, numbered
                    # by first appearance in the WHOLE recording — the label
                    # the player and the HTTP subtitles show, never the raw
                    # SPEAKER_NN (vts-lzad). Names belong to the recording
                    # (vts-0ze3), so they outlive its task.
                    names = await repo.speaker_names_for_recording(
                        recording.user_id, recording.id
                    )
                    labels = label_map(
                        recording_transcript_entries(recording),
                        speaker_label_word(recording_label_language(recording)),
                        names=names,
                    )
                    return RecordingTranscript(
                        recording_id=recording.id,
                        title=recording.title,
                        variant=kind,
                        around_sec=around_sec,
                        # render_webvtt takes player BLOCKS ({label, sentences}),
                        # not the flat {start, end, text, speaker} entries — one
                        # block per entry keeps each line its own cue.
                        content=render_webvtt([
                            {
                                "label": labels.get(e.get("speaker") or "", ""),
                                "sentences": [{
                                    "start": e.get("start"),
                                    "end": e.get("end"),
                                    "text": e.get("text", ""),
                                }],
                            }
                            for e in entries
                        ]),
                        entries=[],
                    )
                if structured or around_sec is not None:
                    entries = recording_transcript_entries(
                        recording, around_sec=around_sec, window_sec=window_sec
                    )
                    return RecordingTranscript(
                        recording_id=recording.id,
                        title=recording.title,
                        variant=kind,
                        around_sec=around_sec,
                        entries=[
                            TranscriptEntry(
                                start_sec=float(e.get("start") or 0.0),
                                end_sec=float(e.get("end") or 0.0),
                                text=str(e.get("text") or ""),
                                speaker=(str(e["speaker"]) if e.get("speaker") else None),
                            )
                            for e in entries
                        ],
                    )
                return RecordingTranscript(
                    recording_id=recording.id,
                    title=recording.title,
                    variant=kind,
                    content=read_recording_transcript(recording, kind),
                )
            except RecordingArtifactMissing as exc:
                # 404 with the reason: "archived away" and "never produced" are
                # different answers, and a client should not have to guess.
                raise HTTPException(status_code=404, detail=str(exc)) from exc
