"""Serving a task's produced artifacts: transcript, summary, log, media.

The content routes (transcript, summary, redacted, entries, subtitles) are
adapters since vts-lzad: the recording owns the content, so each resolves the
task's recording and calls the responder in `_helpers/recording_content.py`
that `/api/recordings/{id}/...` uses too. The task-only routes (log, media)
read the task's directory as before. `_serve_text` lives with the responders
and is imported back for the log. `/player/{id}` only redirects to the
recording page (vts-0ze3).

Split out of `vts.api.main.create_app()` — see docs/plans/main-py-split.md.

No `tags=` on the router: `_install_custom_openapi()` in `vts.api.main`
derives the OpenAPI tag from the URL prefix, and an explicit tag overrides it.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from vts.api._helpers.base import _find_media_file
from vts.api._helpers.recording_content import (  # noqa: F401 — re-exported
    _MAX_TEXT_SLICE_CHARS,
    _parse_range_header,
    _serve_text,
    recording_entries,
    recording_for_task_or_404,
    recording_subtitles,
    serve_recording_text,
)
from vts.api.deps import get_current_user, get_session_dep
from vts.db.repo import Repo
from vts.services.auth import AuthenticatedUser
from vts.services.media_kind import media_content_type
from vts.services.storage import task_log_path

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get(
    "/api/tasks/{task_id}/transcript",
    responses={
        200: {
            "description": (
                "Raw transcript. Default response is text/plain (full body). "
                "With Accept: application/json or ?offset/limit query, returns a "
                "TextSliceOut JSON. With a `Range: bytes=START-END` header, returns "
                "206 Partial Content. See docs/API.md for the rationale."
            ),
            "content": {
                "text/plain": {"schema": {"type": "string"}},
                "application/json": {"schema": {"$ref": "#/components/schemas/TextSliceOut"}},
            },
        },
        206: {"description": "Partial transcript (Range request)"},
        404: {"description": "Task or transcript artifact not found"},
    },
)
async def get_transcript(
    task_id: uuid.UUID,
    request: Request,
    offset: int | None = None,
    limit: int | None = None,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> Response:
    recording = await recording_for_task_or_404(Repo(session), uuid.UUID(user.id), task_id)
    return serve_recording_text(recording, "raw", request=request, offset=offset, limit=limit)


@router.get(
    "/api/tasks/{task_id}/transcript-entries",
    include_in_schema=False,
)
async def get_transcript_entries(
    task_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> dict[str, Any]:
    """Two-level transcript, addressed by task: blocks (ASR segment /
    speaker turn) each carrying a resolved speaker `label` and a list of
    clickable `sentences` with their own timecodes (vts-at8, vts-u6w).
    Returns {"blocks": []} (200, not 404) when the transcript isn't ready
    yet, so the page can poll on transcript_updated without special-casing
    the not-ready state. A task with no recording (legacy row) is a 404."""
    recording = await recording_for_task_or_404(Repo(session), uuid.UUID(user.id), task_id)
    return await recording_entries(recording, session)


@router.get(
    "/api/tasks/{task_id}/subtitles",
    responses={
        200: {
            "description": (
                "The transcript as a WebVTT subtitle track (vts-fkyq). WebVTT "
                "rather than SRT because it carries the speaker natively as a "
                "voice tag; undiarized transcripts simply get no tag."
            ),
            "content": {"text/vtt": {"schema": {"type": "string"}}},
        },
        404: {"description": "Task not found"},
    },
)
async def get_subtitles(
    task_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> Response:
    """The transcript as a WebVTT subtitle track, derived from the same blocks
    the player uses. Returns a header-only track when the transcript is
    not ready yet."""
    # Derived on demand rather than persisted: speaker names live in the
    # registry and can be renamed, and deriving the track keeps it correct
    # after a rename instead of freezing a stale name into a file.
    #
    # Not-ready yields 200 with an empty track, not 404, so a caller can show an
    # empty subtitle view without special-casing it — matching how
    # /transcript-entries returns an empty block list.
    recording = await recording_for_task_or_404(Repo(session), uuid.UUID(user.id), task_id)
    return await recording_subtitles(recording, session)


@router.get(
    "/api/tasks/{task_id}/summary",
    responses={
        200: {
            "description": (
                "Markdown summary. Default response is text/markdown (full body). "
                "With Accept: application/json or ?offset/limit, returns TextSliceOut. "
                "With Range header, returns 206 Partial Content."
            ),
            "content": {
                "text/markdown": {"schema": {"type": "string"}},
                "application/json": {"schema": {"$ref": "#/components/schemas/TextSliceOut"}},
            },
        },
        206: {"description": "Partial summary (Range request)"},
        404: {"description": "Task or summary artifact not found"},
    },
)
async def get_summary(
    task_id: uuid.UUID,
    request: Request,
    offset: int | None = None,
    limit: int | None = None,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> Response:
    repo = Repo(session)
    user_id = uuid.UUID(user.id)
    recording = await recording_for_task_or_404(repo, user_id, task_id)
    return serve_recording_text(
        recording, "summary", request=request, offset=offset, limit=limit,
        vendor_prompt=await repo.vendor_prompt_id(user_id),
    )


@router.get(
    "/api/tasks/{task_id}/redacted",
    responses={
        200: {
            "description": (
                "Redacted plain-text transcript. Supports the same paginated "
                "modes as /transcript (Accept: application/json or Range header)."
            ),
            "content": {
                "text/plain": {"schema": {"type": "string"}},
                "application/json": {"schema": {"$ref": "#/components/schemas/TextSliceOut"}},
            },
        },
        206: {"description": "Partial redacted transcript (Range request)"},
        404: {"description": "Task or redacted transcript not found"},
    },
)
async def get_redacted_transcript(
    task_id: uuid.UUID,
    request: Request,
    offset: int | None = None,
    limit: int | None = None,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> Response:
    recording = await recording_for_task_or_404(Repo(session), uuid.UUID(user.id), task_id)
    return serve_recording_text(recording, "redacted", request=request, offset=offset, limit=limit)


@router.get(
    "/api/tasks/{task_id}/log",
    responses={
        200: {
            "description": (
                "Plain-text task log. Empty body if the task has no log yet. "
                "Supports the same paginated modes as /transcript."
            ),
            "content": {
                "text/plain": {"schema": {"type": "string"}},
                "application/json": {"schema": {"$ref": "#/components/schemas/TextSliceOut"}},
            },
        },
        206: {"description": "Partial log (Range request)"},
        404: {"description": "Task not found"},
    },
)
async def get_log(
    task_id: uuid.UUID,
    request: Request,
    offset: int | None = None,
    limit: int | None = None,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> Response:
    repo = Repo(session)
    task = await repo.get_task_for_user(uuid.UUID(user.id), task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    path = task_log_path(Path(task.artifact_dir) / "logs", task.id, task.options)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    return _serve_text(
        text,
        "text/plain; charset=utf-8",
        request=request,
        offset=offset,
        limit=limit,
    )


@router.get("/api/tasks/{task_id}/media")
async def get_media(
    task_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> FileResponse:
    repo = Repo(session)
    task = await repo.get_task_for_user(uuid.UUID(user.id), task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    media_file = _find_media_file(task.artifact_dir)
    if media_file is None:
        raise HTTPException(status_code=404, detail="Media file not available")
    return FileResponse(
        path=str(media_file),
        filename=media_file.name,
        media_type=media_content_type(media_file),
        # One URL for every user, and a browser cache is not keyed by cookie
        # (vts-o8u0), as in get_recording_media.
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/player/{item_id}", include_in_schema=False)
async def media_player(item_id: uuid.UUID, request: Request) -> RedirectResponse:
    """The old player address, kept for links already out there: bookmarks,
    MCP search results and shared citations (vts-0ze3).

    The recording page at /r/{id} replaced the server-rendered player and
    resolves the same ids (a task id first, then a recording id), so this only
    sends the browser there with the query string as it came (`?t=`,
    `as_user`). The fragment (`#t=`) never reaches the server; browsers carry
    it across a redirect themselves.

    Nothing is looked up: the page resolves the id and says "not found" itself,
    and without a user dependency a logged-out visitor reaches /r/{id}, whose
    login redirect keeps the whole address.
    """
    target = f"/r/{item_id}"
    if request.url.query:
        target += "?" + request.url.query
    return RedirectResponse(url=target, status_code=302)
