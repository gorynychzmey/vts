"""The knowledge library: recordings that outlive the tasks that made them.

A Recording (vts-8w1r / VOS-130) is the lasting object — a task is one way of
creating or updating it. These endpoints are read-only for now: creation happens
in the pipeline, and the library lists what has been produced.

Access is owner-scoped exactly as tasks are: every read goes through
get_recording_for_user / list_recordings, which filter on user_id. Sharing a
recording is not part of this.
"""
from __future__ import annotations

from datetime import datetime
import uuid
from pathlib import Path

from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vts.api._helpers.run_deliveries import deliveries_by_run
from vts.api._helpers.base import _find_media_file
from vts.api._helpers.recording_content import (
    TextVariant,
    recording_entries,
    recording_for_user_or_404,
    recording_result,
    recording_subtitles,
    serve_recording_text,
)
from vts.api._helpers.recordings import (
    announce_archived,
    archive_recording,
    delete_recording_and_files,
    lock_for_archive,
    rename_recording,
    strip_archived,
)
from vts.api._helpers.serialization import load_recording_tags, serialize_task, tag_outs
from vts.api._helpers.task_input import tag_filter_or_none, tag_names_or_422
from vts.api.deps import get_current_user, get_redis, get_session_dep, get_settings_dep
from vts.api.schemas import (
    RecordingListOut,
    ReprocessPreview,
    ReprocessEditOut,
    ReprocessPreviewRequest,
    ReprocessRequest,
    NewestRunOut,
    RecordingOut,
    RecordingSpeakersOut,
    RecordingTranscriptOut,
    SearchHitOut,
    SearchResultOut,
    TagNamesIn,
    TagOut,
    RunOut,
    TaskOut,
    TranscriptEntryOut,
)
from vts.core.config import Settings
from vts.db.models import Recording, Tag
from vts.db.repo import RecordingFilters, Repo
from vts.services.auth import AuthenticatedUser, resolve_user_from_request
from vts.services.redis_bus import RedisBus
from vts.services.corpus_search import search_corpus
from vts.services.media_kind import media_kind
from vts.services.speaker_resolution import recording_speakers_view
from vts.services.prompt_registry import ref_to_dict
from vts.services.recording_artifacts import (
    RecordingArtifactMissing,
    RecordingSummary,
    _artifact_path,
    read_recording_transcript,
    readable_result_entries,
    recording_result_entries,
    recording_summary,
    recording_transcript_entries,
)

router = APIRouter()


def _listed_prompt_results(recording: Recording, summary: RecordingSummary | None) -> list[dict]:
    """The results a library card shows as tabs, as a task card does: every
    unfinished entry (pending, failed) stays, so a Memo tab survives a
    regeneration as a disabled tab instead of vanishing; a COMPLETED entry
    whose file is gone is dropped, since it would only open as a 404
    (vts-lzad).

    The oldest recordings keep a {system, summary} result in `summary_path`
    alone. When the summary shown is the one of the user's own row, that
    result is listed here, or nothing would lead to it."""
    readable = {id(e) for e in readable_result_entries(recording)}
    listed = [
        e for e in recording_result_entries(recording)
        if e.get("status") not in (None, "completed") or id(e) in readable
    ]
    old = recording.summary_path
    if (
        old and summary is not None and summary.source != "system" and Path(old).is_file()
        and not any((e.get("source"), e.get("id")) == ("system", "summary") for e in listed)
    ):
        listed.append({
            "source": "system", "id": "summary", "name": "Summary", "path": old,
            "status": "completed",
        })
    return listed


def _serialize(
    recording: Recording, tags: list[Tag] | None = None,
    speaker_names: list[str] | None = None,
    newest_run: tuple[uuid.UUID, Any, bool] | None = None,
    *, vendor_prompt: uuid.UUID | None,
) -> RecordingOut:
    """A recording as the library shows it.

    The four `has_*` flags are probed from disk rather than stored: archiving
    removes the media (and, for an archived task, the transcript stays but the
    rest goes), so a stored flag would go stale the moment a recording is
    archived. What is NOT probed is duration and language — those are columns
    precisely because they must survive the files.
    """
    transcript = recording.transcript_path
    summary = recording_summary(recording, vendor_prompt)
    has_summary = summary is not None and summary.path.exists()
    # No directory means no artifacts, full stop. `Path("")` is `Path(".")`, so
    # the probe below used to read ./outputs/... — relative to wherever the
    # process was started, which is not a property of the recording at all
    # (same shape as artifacts_removable_for_task, which returns False here).
    artifact_dir = recording.artifact_dir or ""
    redacted = _artifact_path(recording, "redacted") if (
        artifact_dir or recording.redacted_path
    ) else None
    media_file = _find_media_file(recording.artifact_dir)
    return RecordingOut(
        id=recording.id,
        source_task_id=recording.source_task_id,
        title=recording.title,
        title_is_custom=bool(recording.title_is_custom),
        source_url=recording.source_url,
        duration_sec=recording.duration_sec,
        language=recording.language,
        tags=tag_outs(tags),
        has_transcript=bool(transcript and Path(transcript).exists()),
        state=recording.state.value,
        has_redacted=bool(redacted and redacted.exists()),
        has_summary=has_summary,
        summary_ref=ref_to_dict(summary.source, summary.id) if has_summary else None,
        has_media=media_file is not None,
        media_kind=media_kind(media_file) if media_file is not None else None,
        prompt_results=_listed_prompt_results(recording, summary),
        options=recording.options,
        recorded_at=recording.recorded_at,
        created_at=recording.created_at,
        listed_at=recording.listed_at,
        seen_at=recording.seen_at,
        archived_at=recording.archived_at,
        can_reprocess=media_file is not None and recording.archived_at is None,
        speaker_names=speaker_names or [],
        newest_run=(
            NewestRunOut(
                id=newest_run[0], status=getattr(newest_run[1], "value", newest_run[1]),
                parked=newest_run[2],
            )
            if newest_run is not None else None
        ),
        updated_at=recording.updated_at,
    )


async def _serialize_one(repo: Repo, recording: Recording) -> RecordingOut:
    """One recording as a single read answers it: its tags and newest run
    (speaker names are the list's)."""
    newest = await repo.newest_runs_for_recordings(recording.user_id, [recording.id])
    return _serialize(
        recording, await load_recording_tags(repo, recording), newest_run=newest.get(recording.id),
        vendor_prompt=await repo.vendor_prompt_id(recording.user_id),
    )


@router.get("/api/recordings", response_model=RecordingListOut)
async def list_recordings(
    limit: int = 50,
    offset: int = 0,
    q: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    before_ts: datetime | None = None,
    before_id: uuid.UUID | None = None,
    after_ts: datetime | None = None,
    after_id: uuid.UUID | None = None,
    order: str = "desc",
    task_id: list[uuid.UUID] | None = Query(default=None),
    recording_id: list[uuid.UUID] | None = Query(default=None),
    tag: list[str] | None = Query(default=None),
    tag_match: Literal["all", "any"] = "all",
    person: list[uuid.UUID] | None = Query(default=None),
    person_match: Literal["all", "any"] = "all",
    only_new: bool = False,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> RecordingListOut:
    """The user's recordings, newest first by when each got text, filtered
    server-side. Page with `limit`/`offset` or the `before_*`/`after_*`
    cursors plus `order`. Repeatable filters: `task_id` (any run of it),
    `recording_id`, `tag` and `person` (with `tag_match`/`person_match`).
    """
    # The filters live here rather than in the browser because the client only
    # holds the pages it has loaded: filtering there answers "not among the 30
    # you have", which is indistinguishable to the user from "does not exist".
    if order not in ("asc", "desc"):
        raise HTTPException(status_code=422, detail="order must be 'asc' or 'desc'")
    if (before_ts is None) != (before_id is None):
        raise HTTPException(status_code=422, detail="before_ts and before_id must be supplied together")
    if (after_ts is None) != (after_id is None):
        raise HTTPException(status_code=422, detail="after_ts and after_id must be supplied together")
    before = (before_ts, before_id) if before_ts is not None else None
    after = (after_ts, after_id) if after_ts is not None else None
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    repo = Repo(session)
    user_id = uuid.UUID(user.id)
    filters = RecordingFilters(
        q=q, created_from=created_from, created_to=created_to,
        task_ids=task_id or None,
        recording_ids=recording_id or None,
        tags=tag_filter_or_none(tag), tag_match=tag_match, only_new=only_new,
        persons=person, person_match=person_match,
    )
    items = await repo.list_recordings(
        user_id, limit=limit, offset=offset, before=before, after=after,
        order=order, filters=filters,
    )
    # Counted with the SAME filters, so the number beside the heading describes
    # the result set rather than the corpus.
    total = await repo.count_recordings(user_id, filters=filters)
    ids = [r.id for r in items]
    tags = await repo.tags_for_recordings(ids)
    names = await repo.speaker_names_for_recordings(user_id, ids)
    newest = await repo.newest_runs_for_recordings(user_id, ids)
    vendor_prompt = await repo.vendor_prompt_id(user_id)
    return RecordingListOut(
        items=[
            _serialize(
                r, tags.get(r.id), names.get(r.id), newest.get(r.id), vendor_prompt=vendor_prompt,
            )
            for r in items
        ],
        total=int(total or 0),
    )


@router.get("/api/recordings/by-task/{task_id}", response_model=RecordingOut)
async def get_recording_by_task(
    task_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> RecordingOut:
    """The recording a task produced, whether or not it is listed yet.

    The library listing (`?task_id=`) skips recordings without text, but a
    task has its recording from the moment it is created; the recording page
    opens a queued task through this. 404 for another user's task, or a task
    with no recording."""
    repo = Repo(session)
    recording = await repo.recording_for_user_task(uuid.UUID(user.id), task_id)
    if recording is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    return await _serialize_one(repo, recording)


@router.get("/api/recordings/{recording_id}", response_model=RecordingOut)
async def get_recording(
    recording_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> RecordingOut:
    """One recording. 404 for another user's, same as tasks."""
    repo = Repo(session)
    recording = await recording_for_user_or_404(repo, uuid.UUID(user.id), recording_id)
    return await _serialize_one(repo, recording)


@router.get("/api/recordings/{recording_id}/runs", response_model=list[RunOut])
async def get_recording_runs(
    recording_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> list[RunOut]:
    """Every run of the recording, newest first, with its steps — the history
    behind the row's state. Empty when the recording has no runs; 404 for
    another user's recording."""
    repo = Repo(session)
    user_id = uuid.UUID(user.id)
    recording = await recording_for_user_or_404(repo, user_id, recording_id)
    runs = await repo.tasks_for_recording(user_id, recording_id, load_steps=True)
    vendor_prompt = await repo.vendor_prompt_id(user_id)
    deliveries = await deliveries_by_run(repo, user_id, [run.id for run in runs])
    return [
        RunOut(
            **dict(serialize_task(run, recording=recording, vendor_prompt=vendor_prompt)),
            deliveries=deliveries.get(run.id, []),
        )
        for run in runs
    ]


@router.post(
    "/api/recordings/{recording_id}/reprocess", response_model=TaskOut, status_code=201,
    responses={
        200: {"model": ReprocessEditOut, "description": "The edit was applied."},
        202: {"model": ReprocessEditOut, "description": "Applied after the running step."},
    },
)
async def reprocess_recording_endpoint(
    recording_id: uuid.UUID,
    payload: ReprocessRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> TaskOut:
    """Process a recording again from `start_stage`: a new run (201), or with
    `lock_token` an edit of its unfinished run (200 applied, 202 pending the
    running step). 409 `lock_required`, `lock_lost`, `archived`, `no_media`;
    422 for a stage the change or missing media rules out.
    """
    # vts-6ybt. The docstring is the OpenAPI description, capped at 300
    # characters for ChatGPT Actions.
    from vts.services.edit_lock import NotEditable
    from vts.services.reprocess import (
        ReprocessRefused,
        prepare_options,
        start_reprocess,
        submit_edit,
    )

    repo = Repo(session)
    user_id = uuid.UUID(user.id)
    recording = await recording_for_user_or_404(repo, user_id, recording_id)
    bus = RedisBus(redis, settings)
    unfinished = await repo.unfinished_run_for_recording(user_id, recording_id)
    prepared = await prepare_options(
        repo, user_id, recording, payload.options.model_dump(), run=unfinished,
    )
    if prepared.delivery_error is not None:
        raise ReprocessRefused(
            422, prepared.delivery_error, code=prepared.delivery_error_code)
    options = prepared.options
    if unfinished is not None:
        # The dialog edits the run in place, under its lock (Stage 3b).
        if payload.lock_token is None:
            raise ReprocessRefused(409, "lock_required")
        applied = await submit_edit(
            session, bus, unfinished, lock_token=payload.lock_token, options=options,
            start_stage=payload.start_stage, resend=payload.resend, settings=settings,
            base=payload.base,
        )
        out = ReprocessEditOut(applied=applied, pending=not applied)
        return JSONResponse(
            status_code=200 if applied else 202,
            content=out.model_dump(exclude_defaults=applied),
        )
    if payload.lock_token is not None:
        # The dialog thought it was editing a run that has finished meanwhile:
        # never a silent new run.
        raise NotEditable()
    run = await start_reprocess(
        session, bus, user_id=user_id, recording_id=recording_id,
        options=options, start_stage=payload.start_stage, resend=payload.resend,
    )
    await session.refresh(run, attribute_names=["steps"])
    recording = await repo.get_recording_for_user(user_id, recording_id)
    return serialize_task(
        run, recording=recording, vendor_prompt=await repo.vendor_prompt_id(user_id),
    )


@router.post(
    "/api/recordings/{recording_id}/reprocess/preview", response_model=ReprocessPreview,
)
async def preview_reprocess_endpoint(
    recording_id: uuid.UUID,
    payload: ReprocessPreviewRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> ReprocessPreview:
    """Which stages a reprocess with these settings may start from: the
    first changed stage and those before it, or every stage when nothing
    changed. `error` names what a start would refuse. 404 for another user's
    recording.
    """
    # vts-6ybt. The docstring is the OpenAPI description (300 characters).
    from vts.services.reprocess import prepare_options, preview_for_dialog

    repo = Repo(session)
    user_id = uuid.UUID(user.id)
    recording = await recording_for_user_or_404(repo, user_id, recording_id)
    # An unfinished run is edited in place: its own options are what the
    # dialog shows and what a change is measured against.
    unfinished = await repo.unfinished_run_for_recording(user_id, recording_id)
    prepared = await prepare_options(
        repo, user_id, recording, payload.options.model_dump(), run=unfinished,
    )
    preview = await preview_for_dialog(
        repo, recording, user_id, prepared.options, run=unfinished,
        lock_token=payload.lock_token,
    )
    if prepared.delivery_error is not None:
        # The start refuses a destination first (422, as POST /api/tasks words it).
        return preview.model_copy(update={
            "error": prepared.delivery_error, "error_code": prepared.delivery_error_code,
        })
    return preview


@router.post("/api/recordings/{recording_id}/seen")
async def mark_recording_seen(
    recording_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> dict[str, datetime | None]:
    """The owner opened the recording: it stops being New. Idempotent: the
    first stamp stays. Not marked under as_user (the owner has not seen it),
    while still processing, or while the newest run is in Processing (failed
    included); the current value is returned. 404 for another user's."""
    repo = Repo(session)
    recording = await recording_for_user_or_404(repo, uuid.UUID(user.id), recording_id)
    if user.requested_by == user.acting_as:
        await repo.mark_recording_seen(recording)
        await session.commit()
    return {"seen_at": recording.seen_at}


@router.get("/api/recordings/{recording_id}/speakers", response_model=RecordingSpeakersOut)
async def get_recording_speakers(
    recording_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> dict[str, Any]:
    """Names, display labels, shares, noise and order of a recording's voices.
    Works after the originating task has been deleted."""
    repo = Repo(session)
    recording = await recording_for_user_or_404(repo, uuid.UUID(user.id), recording_id)
    return await recording_speakers_view(repo, uuid.UUID(user.id), recording)


@router.get("/api/recordings/{recording_id}/media", include_in_schema=False)
async def get_recording_media(
    recording_id: uuid.UUID,
    request: Request,
    u: uuid.UUID | None = None,
    exp: int | None = None,
    sig: str | None = None,
    session: AsyncSession = Depends(get_session_dep),
    settings: Settings = Depends(get_settings_dep),
) -> FileResponse:
    """A recording's media: normal session auth, or a signed link (vts-vtma.3).

    Without `u`, `exp` and `sig` the caller is resolved like any other API
    request (session, bearer token, admin `as_user`) and gets their own
    recording; this is what the SPA recording page plays.

    With any of them present the signed path applies, exactly as for the MCP
    player view: that view plays from the host's sandboxed iframe, which
    carries neither our cookie nor a bearer token, so the link authorises
    itself. It is signed for this recording and user, valid for minutes, and
    issued only by the app_media_url tool after the normal per-user check.
    Ownership is still checked against `u`, so a link is useless for another
    user's recording even with a valid signature. No session is consulted on
    this path, and a partial set of parameters is a refusal, not a fallback.

    Every refusal is the same 404, so a probe cannot tell a bad signature from
    a missing recording.
    """
    from vts.services.media_kind import media_content_type
    from vts.services.media_urls import media_signing_key, verify_media_signature

    not_found = HTTPException(status_code=404, detail="Media not available")
    if u is None and exp is None and sig is None:
        user = await resolve_user_from_request(request, session, settings)
        owner_id = uuid.UUID(user.id)
        # One URL for every user, and a browser cache is not keyed by cookie:
        # after a logout on a shared browser, the next user must not replay
        # this media from cache (vts-omnn). Range requests still work.
        cache_control = "private, no-store"
    else:
        if u is None or exp is None or sig is None:
            raise not_found
        if not verify_media_signature(media_signing_key(settings), recording_id, u, exp, sig):
            raise not_found
        owner_id = u
        # A signed URL is unique per user and expiry, so caching it is safe.
        cache_control = "private, max-age=600"
    recording = await Repo(session).get_recording_for_user(owner_id, recording_id)
    if recording is None:
        raise not_found
    media_file = _find_media_file(recording.artifact_dir)
    if media_file is None:
        raise not_found
    return FileResponse(
        path=str(media_file),
        media_type=media_content_type(media_file),
        # Personal media; nothing shared in between should keep it.
        headers={"Cache-Control": cache_control},
    )


@router.get("/api/recordings/{recording_id}/speaker-previews/{speaker_label}/{index}/audio", include_in_schema=False)
async def get_recording_speaker_preview(
    recording_id: uuid.UUID,
    speaker_label: str,
    index: int,
    u: uuid.UUID,
    exp: int,
    sig: str,
    request: Request,
    session: AsyncSession = Depends(get_session_dep),
    settings: Settings = Depends(get_settings_dep),
) -> FileResponse:
    """A voice's preview clip through a signed link (vts-vtma.6), for the MCP
    speaker view — same reasoning as get_recording_media: the host's iframe
    carries no session. The signature covers this exact path, so a link opens
    one clip of one voice and nothing else; every refusal is the same 404.
    """
    from vts.services.media_urls import media_signing_key, verify_path_signature
    from vts.services.speaker_resolution import preview_clip_path

    not_found = HTTPException(status_code=404, detail="Clip not available")
    if not verify_path_signature(media_signing_key(settings), request.url.path, u, exp, sig):
        raise not_found
    recording = await Repo(session).get_recording_for_user(u, recording_id)
    if recording is None:
        raise not_found
    clip = preview_clip_path(recording.artifact_dir, speaker_label, index)
    if clip is None:
        raise not_found
    return FileResponse(path=str(clip), media_type="audio/wav",
                        headers={"Cache-Control": "private, max-age=600"})


@router.patch("/api/recordings/{recording_id}", response_model=RecordingOut)
async def rename_recording_endpoint(
    recording_id: uuid.UUID,
    display_name: str | None = Body(default=None, embed=True),
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> RecordingOut:
    """Give a recording a name of its own.

    Marks it as chosen, so neither a task rename nor the next pipeline run
    replaces it. Sending an empty name clears that and restores the derived
    one — the way back, without which naming a recording once would cut it off
    from its task for good.
    """
    repo = Repo(session)
    recording = await recording_for_user_or_404(repo, uuid.UUID(user.id), recording_id)
    await rename_recording(session, recording, display_name)
    await session.commit()
    return await _serialize_one(repo, recording)


@router.delete("/api/recordings/{recording_id}")
async def delete_recording_endpoint(
    recording_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> dict[str, str]:
    """Delete a recording and everything it holds: every run, the files, the
    ASR segments, the transcript chunks, the speaker bindings and the tags.
    PERMANENT. 404 for another user's recording. `DELETE /api/tasks` deletes
    one run and keeps the recording.
    """
    # vts-6ybt. The docstring is the OpenAPI description, capped at 300
    # characters for ChatGPT Actions.
    repo = Repo(session)
    recording = await recording_for_user_or_404(repo, uuid.UUID(user.id), recording_id)
    await delete_recording_and_files(
        session,
        recording,
        bus=RedisBus(redis, settings),
        requested_by=user.requested_by,
        acting_as=user.acting_as,
        via="http",
    )
    return {"status": "deleted"}


@router.post("/api/recordings/{recording_id}/archive")
async def archive_recording_endpoint(
    recording_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> dict[str, str]:
    """Archive a recording: delete its media and keep its text and results.
    It stays in the library and can no longer be reprocessed. 409 while a run
    of it is in progress or another recording shares its files; 404 for another
    user's recording.
    """
    # vts-6ybt. The docstring is the OpenAPI description, capped at 300
    # characters for ChatGPT Actions.
    repo = Repo(session)
    recording = await recording_for_user_or_404(repo, uuid.UUID(user.id), recording_id)
    await lock_for_archive(session, repo, [recording])
    # A delete that held the locks first has taken the recording with it.
    if await session.get(Recording, recording_id, populate_existing=True) is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    result = await archive_recording(session, repo, recording)
    if result.status == "in_progress":
        raise HTTPException(
            status_code=409, detail="A run of this recording is still in progress."
        )
    if result.status == "shared":
        raise HTTPException(
            status_code=409,
            detail=(
                "Another recording or task uses this recording's files; "
                "archiving would delete its media."
            ),
        )
    if result.status == "unsettled":
        # A code the page has a sentence for (`reprocess.error.*`).
        raise HTTPException(status_code=409, detail=result.reason)
    await session.commit()
    await strip_archived(session, repo, recording_ids=[recording_id])
    # Every run the archive moved leaves Processing: say so, so a list open in
    # another tab follows (the page that archived re-reads by itself).
    await announce_archived(RedisBus(redis, settings), result.moved)
    return {"status": "archived"}


@router.put("/api/recordings/{recording_id}/tags", response_model=list[TagOut])
async def set_recording_tags_endpoint(
    recording_id: uuid.UUID,
    payload: TagNamesIn,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> list[TagOut]:
    """Replace the recording's tags with `names` (the full set); missing
    tags are created. Returns the tags after the change."""
    names = tag_names_or_422(payload.names)
    repo = Repo(session)
    recording = await recording_for_user_or_404(repo, uuid.UUID(user.id), recording_id)
    tags = await repo.set_recording_tags(recording, names)
    await session.commit()
    return tag_outs(tags)


@router.get("/api/search", response_model=SearchResultOut)
async def search_corpus_endpoint(
    q: str,
    limit: int = 20,
    offset: int = 0,
    threshold: float | None = None,
    recording_id: uuid.UUID | None = None,
    person: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    settings=Depends(get_settings_dep),
) -> SearchResultOut:
    """Search the transcript corpus (vts-uurt).

    Returns nothing when nothing clears the relevance threshold, rather than
    the nearest passages. The threshold is echoed back so an empty result can
    be read correctly.
    """
    try:
        hits, effective, total = await search_corpus(
            session, uuid.UUID(user.id), q, settings,
            threshold=threshold, limit=limit, offset=offset,
            recording_id=recording_id, person=person,
            created_from=created_from, created_to=created_to,
        )
    except ValueError as exc:
        # An unreachable offset is the caller's to fix, and the exception
        # already says how (narrow the query). Validating `offset` in the
        # signature instead would need the candidate ceiling duplicated here,
        # away from the code that enforces it. The MCP tool answers the same
        # refusal as a ToolError (vts-2c86).
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return SearchResultOut(
        query=q,
        threshold=effective,
        total=total,
        returned=len(hits),
        offset=max(0, int(offset)),
        truncated=(max(0, int(offset)) + len(hits)) < total,
        hits=[
            SearchHitOut(
                chunk_id=h.chunk_id, recording_id=h.recording_id, source_task_id=h.source_task_id, title=h.title,
                text=h.text, start_sec=h.start_sec, end_sec=h.end_sec,
                speakers=h.speakers, score=h.score,
            )
            for h in hits
        ],
    )


@router.get(
    "/api/recordings/{recording_id}/transcript",
    response_model=RecordingTranscriptOut,
)
async def get_recording_transcript_endpoint(
    recording_id: uuid.UUID,
    variant: str = "raw",
    around_sec: float | None = None,
    window_sec: float = 60.0,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> RecordingTranscriptOut:
    """A recording's transcript. With `around_sec`, only the passage around
    that second. Works after the originating task has been deleted."""
    # The docstring becomes the OpenAPI operation description, capped at 300
    # chars for ChatGPT Actions (tests/test_openapi_spec.py), so the rationale
    # lives here: a recording keeps its own artifacts, which is what makes this
    # answer when a task-addressed read would 404. The window is what expanding a
    # search hit needs — showing one quote in context should not mean loading a
    # two-hour transcript.
    repo = Repo(session)
    recording = await recording_for_user_or_404(repo, uuid.UUID(user.id), recording_id)

    kind = variant if variant in {"raw", "redacted", "summary"} else "raw"
    try:
        if around_sec is not None:
            entries = recording_transcript_entries(
                recording, around_sec=around_sec, window_sec=window_sec
            )
            return RecordingTranscriptOut(
                recording_id=recording.id,
                title=recording.title,
                variant=kind,
                around_sec=around_sec,
                entries=[
                    TranscriptEntryOut(
                        start_sec=float(e.get("start") or 0.0),
                        end_sec=float(e.get("end") or 0.0),
                        text=str(e.get("text") or ""),
                        speaker=(str(e["speaker"]) if e.get("speaker") else None),
                    )
                    for e in entries
                ],
            )
        return RecordingTranscriptOut(
            recording_id=recording.id,
            title=recording.title,
            variant=kind,
            content=read_recording_transcript(
                recording, kind, vendor_prompt=await repo.vendor_prompt_id(recording.user_id),
            ),
        )
    except RecordingArtifactMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ------------------------------------------------------------------ content
#
# The recording's content in the shapes the task routes have always served
# (vts-lzad). Both sets call the same responders in _helpers/recording_content,
# so a task route and its recording twin answer identically.


@router.get(
    "/api/recordings/{recording_id}/text/{variant}",
    responses={
        200: {
            "description": (
                "Text body. With Accept: application/json or ?offset/limit, a "
                "TextSliceOut JSON; with a Range header, 206 Partial Content."
            ),
            "content": {
                "text/plain": {"schema": {"type": "string"}},
                "text/markdown": {"schema": {"type": "string"}},
                "application/json": {"schema": {"$ref": "#/components/schemas/TextSliceOut"}},
            },
        },
        206: {"description": "Partial text (Range request)"},
        404: {"description": "Recording not found, or the text is not ready"},
    },
)
async def get_recording_text(
    recording_id: uuid.UUID,
    variant: TextVariant,
    request: Request,
    offset: int | None = None,
    limit: int | None = None,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> Response:
    """A recording's raw transcript, processed transcript (`redacted`) or
    summary as text, sliceable like the task routes. Works after the
    originating task has been deleted."""
    repo = Repo(session)
    recording = await recording_for_user_or_404(repo, uuid.UUID(user.id), recording_id)
    return serve_recording_text(
        recording, variant, request=request, offset=offset, limit=limit,
        vendor_prompt=await repo.vendor_prompt_id(recording.user_id),
    )


@router.get("/api/recordings/{recording_id}/entries", include_in_schema=False)
async def get_recording_entries(
    recording_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> dict[str, Any]:
    """The player's two-level transcript (blocks with clickable sentences)."""
    recording = await recording_for_user_or_404(Repo(session), uuid.UUID(user.id), recording_id)
    return await recording_entries(recording, session)


@router.get(
    "/api/recordings/{recording_id}/subtitles",
    responses={
        200: {
            "description": "The transcript as a WebVTT track, speakers as voice tags.",
            "content": {"text/vtt": {"schema": {"type": "string"}}},
        },
        404: {"description": "Recording not found"},
    },
)
async def get_recording_subtitles(
    recording_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> Response:
    """The transcript as WebVTT subtitles with resolved speaker names; a
    header-only track when there is no transcript."""
    recording = await recording_for_user_or_404(Repo(session), uuid.UUID(user.id), recording_id)
    return await recording_subtitles(recording, session)


@router.get(
    "/api/recordings/{recording_id}/results/{source}/{ref}",
    response_class=PlainTextResponse,
    responses={404: {"description": "Recording or result not found"}},
)
async def get_recording_result(
    recording_id: uuid.UUID,
    source: str,
    ref: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> PlainTextResponse:
    """The text of one prompt result, e.g. `system/summary` or `user/<id>`,
    as listed in the recording's `prompt_results`."""
    repo = Repo(session)
    recording = await recording_for_user_or_404(repo, uuid.UUID(user.id), recording_id)
    return recording_result(
        recording, source, ref, vendor_prompt=await repo.vendor_prompt_id(recording.user_id),
    )
