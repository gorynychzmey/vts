"""MCP tools over tasks: submit, list, status, transcript, prompt results."""

from __future__ import annotations

import logging
import shutil
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import HTTPException
from fastmcp import FastMCP
from redis.asyncio import Redis

from vts.services.redis_client import make_redis

from vts.core.config import get_settings
from vts.api._helpers.recordings import (
    AnnouncedRun,
    announce_deleted,
    delete_recording_and_files,
    cancel_and_delete_run,
)
from vts.db.repo import Repo
from vts.db.session import get_db_session_factory
from vts.mcp.auth import mcp_authenticate
from vts.mcp.annotations import DESTRUCTIVE, READ_ONLY, SUBMIT
from vts.mcp.schemas import (
    PromptResult,
    SubmitVideoResult,
    TaskPage,
    TaskStatusResult,
    TranscriptResult,
    WaitResult,
    TaskStatusLiteral,
)
from vts.mcp.tools import (
    get_prompt_result,
    get_status,
    get_transcript,
    list_tasks,
    submit_video,
    wait_for_task,
)
from vts.services.redis_bus import RedisBus


logger = logging.getLogger(__name__)


def register(mcp: FastMCP) -> None:
    """Register this domain's tools on `mcp`."""
    @mcp.tool(name="submit_video", annotations=SUBMIT)
    async def _submit_video(
        url: str,
        language: str | None = None,
        audio_only: bool = False,
        transcript: bool = True,
        diarize: bool = False,
        speaker_no_manual_stop: bool = False,
        prompts: list[dict] | None = None,
        preset: dict | None = None,
        delivery: list[dict] | None = None,
        tags: list[str] | None = None,
    ) -> SubmitVideoResult:
        """Submit a video URL for processing. Returns task_id immediately.

        Args:
            url: Video URL (yt-dlp supported sources).
            language: Optional ISO language code (e.g. "en", "ru") to skip
                language autodetection. Default: autodetect.
            audio_only: Download audio track only, skip video. Default: False.
            transcript: Run ASR transcription. Default: True. Set False to
                skip transcription entirely (audio/video download only).
            diarize: Run speaker diarization and attribute transcript lines to
                speakers. Default: False (costs a full extra pass over the
                audio). Requires transcript=True (rejected with 422 otherwise).
            speaker_no_manual_stop: Do not pause for a person to say who the
                unrecognized voices are; they stay numbered. Default: False
                (the task waits for the review). Requires diarize=True.
            prompts: Prompts to run against the transcript, each a ref like
                {"source": "system", "id": "summary"} or
                {"source": "user", "id": "<prompt-uuid>"}. Defaults to the
                single system "summary" prompt. Non-empty prompts require
                transcript=True (rejected with 422 otherwise).
            preset: Optional preset ref like {"source": "system", "id": "default"}
                or {"source": "user", "id": "<preset-uuid>"} supplying default
                pipeline options. The preset fills any field you leave at its
                default; explicit params above override the preset.
            delivery: Optional destinations for the result, each
                {"deliver_to": "<target id>", "variant": "<artifact>"}.
                Targets are managed with the delivery-target tools; reference
                them by ID (from list_delivery_targets), not by name, so that
                renaming a target never breaks a queued task. `variant` picks
                which artifact to send: "raw" is the ASR transcript,
                "redacted" the segment-prompt-polished transcript, "summary"
                the final summary, and a prompt ref like "user:<prompt-uuid>"
                the rendered output of that prompt — which then has to be
                among `prompts`, or the delivery would wait on an artifact
                nothing produces. Omitting `variant` uses the target's
                configured default. An unknown target id, or one whose adapter
                plugin is not currently installed, is rejected with 422.
            tags: Optional tag names to put on the recording this task
                produces, created when they do not exist yet. Names are
                trimmed, compared case-insensitively and at most 64
                characters; an invalid name is rejected with 422 before
                anything is created.
        """
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, settings = await mcp_authenticate(session)
            repo = Repo(session)
            redis = make_redis(settings.redis_url)
            try:
                bus = RedisBus(redis, settings)
                result = await submit_video(
                    url=url, user=user, repo=repo, bus=bus,
                    artifacts_root=settings.artifacts_root,
                    language=language,
                    audio_only=audio_only,
                    transcript=transcript,
                    diarize=diarize,
                    speaker_no_manual_stop=speaker_no_manual_stop,
                    prompts=prompts,
                    preset=preset,
                    delivery=delivery,
                    tags=tags,
                )
                await session.commit()
                return result
            finally:
                await redis.aclose()

    @mcp.tool(name="list_tasks", annotations=READ_ONLY)
    async def _list_tasks(
        status: TaskStatusLiteral | None = None,
        limit: int = 20,
        cursor: str | None = None,
        q: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        source_type: Literal["file", "url"] | None = None,
        diarized: bool | None = None,
        person: str | None = None,
        tags: list[str] | None = None,
        tag_match: Literal["all", "any"] = "all",
    ) -> TaskPage:
        """List the calling user's tasks, newest first, in pages.

        Returns up to `limit` tasks (max 100) plus `next_cursor` and `has_more`.
        To fetch the next page, call again with `cursor` set to the
        `next_cursor` from the previous response. When `has_more` is false (or
        `next_cursor` is null) there are no more tasks.

        Filters, all optional and combinable:
            status: only tasks in this pipeline state.
            q: free text matched against the task's title AND its URL, so a
                remembered fragment of either finds the task.
            created_from / created_to: bound the creation time, inclusive.
            source_type: "file" for uploads, "url" for links.
            diarized: True for tasks whose recording has identified voices,
                False for those without. Voices are identified per
                recording, so every run of the recording matches, a rerun
                included.
            person: a name (any part of it, case-insensitive) — every run
                of the recordings where that person was identified by voice.
            tags: tag names; tasks whose recording carries all of them
                (`tag_match="all"`, the default) or at least one
                (`tag_match="any"`). Case-insensitive; with "all" an unknown
                name matches nothing. Use `list_tags` to see the names.
        Keep filters identical across pages of one walk — changing a filter
        changes the set the cursor points into.

        Each task carries `people`: the names identified in its recording
        (the same for every run of it), empty when voices were never
        resolved. Use `list_people` to see who is known.
        Each task also carries `tags`, the names on its recording.
        """
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            return await list_tasks(
                user=user, repo=Repo(session),
                status=status, limit=limit, cursor=cursor,
                q=q, created_from=created_from, created_to=created_to,
                source_type=source_type, diarized=diarized, person=person,
                tags=tags, tag_match=tag_match,
            )

    @mcp.tool(name="delete_task", annotations=DESTRUCTIVE)
    async def _delete_task(task_id: uuid.UUID) -> dict[str, Any]:
        """Delete a task's recording and everything in it: every run of it,
        its files, and its transcript.

        PERMANENT and NOT recoverable. A task is one processing run of a
        recording; this deletes the RECORDING the task belongs to — every run
        of it (not only the one named), the media, the transcript and its text
        in the search corpus, the speaker bindings and the tags. Deleting a job
        must not leave the conversation behind.

        Ask the person before calling this. Do not call it to tidy up, to free
        space, or because a task looks finished or failed: only when they have
        asked for that specific recording to be deleted. If they want the media
        gone but the text kept, that is Archive on the recording's page in the
        web app, not this.
        """
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, settings = await mcp_authenticate(session)
            repo = Repo(session)
            task = await repo.get_task_for_user(uuid.UUID(user.id), task_id)
            if task is None:
                raise HTTPException(status_code=404, detail="Task not found")
            title = task.source_title or task.source_url
            redis = make_redis(settings.redis_url)
            try:
                bus = RedisBus(redis, settings)
                recording = await repo.recording_for_task(task.id)
                if recording is not None:
                    # "Delete everything": the recording's delete cancels every
                    # run, writes the audit line, and removes the files only
                    # when no other recording claims the directory.
                    await delete_recording_and_files(
                        session,
                        recording,
                        bus=bus,
                        requested_by=user.requested_by,
                        acting_as=user.acting_as,
                        via="mcp",
                    )
                    return {"deleted": True, "task_id": str(task_id), "title": title}
                # A legacy task from before recordings: deleting the run is
                # deleting everything there is. The same audit line the HTTP
                # path writes, and for the same reason: a 2026-08-24 incident
                # could not be reconstructed because an irreversible delete
                # left only "DELETE /api/tasks 200 OK". Through MCP there is
                # not even that.
                logger.info(
                    "task.delete via=mcp requested_by=%s acting_as=%s task_id=%s",
                    user.requested_by,
                    user.acting_as,
                    task.id,
                )
                # Cancel before deleting: otherwise the rows and the directory
                # go out from under a worker that is still running the task.
                # Under the run's lock: the worker settles a run it has
                # cancelled under it, and must find this one gone.
                await repo.lock_task(task.id)
                try:
                    await bus.request_cancel(task.id)
                except Exception:  # noqa: BLE001 - cancellation is best-effort
                    logger.warning(
                        "task.delete could not cancel task_id=%s before deleting; "
                        "a worker may still be running it",
                        task.id,
                        exc_info=True,
                    )
                # The helper decides whether the directory may go BEFORE the
                # rows do, while the claims are still visible: another
                # recording may point at this same directory, and the tool
                # must not be the cheaper way to lose data.
                deleted = [AnnouncedRun.of(task)]
                artifact = await cancel_and_delete_run(session, repo, task, settings=settings)
                await session.commit()
                # A list open in a browser tab drops the row.
                await announce_deleted(bus, deleted)
            finally:
                await redis.aclose()
            # Files go only after the rows are committed: a crash between the
            # two must not leave a row pointing at a directory that is gone.
            if artifact is not None:
                shutil.rmtree(artifact, ignore_errors=True)
            return {"deleted": True, "task_id": str(task_id), "title": title}

    @mcp.tool(name="get_status", annotations=READ_ONLY)
    async def _get_status(task_id: uuid.UUID) -> TaskStatusResult:
        """Get current pipeline status for one task."""
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            return await get_status(task_id=task_id, user=user, repo=Repo(session))

    @mcp.tool(name="get_transcript", annotations=READ_ONLY)
    async def _get_transcript(
        task_id: uuid.UUID, variant: Literal["raw", "redacted"] = "raw"
    ) -> TranscriptResult:
        """Fetch the transcript text of a run. variant=raw is the ASR output, variant=redacted is the processed version.

        Deprecated: use `get_recording_transcript`, which also works once the
        task was deleted and can return only the passage around a moment. Kept
        for clients that hold nothing but a task id.
        """
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            return await get_transcript(task_id=task_id, variant=variant, user=user, repo=Repo(session))

    @mcp.tool(name="get_prompt_result", annotations=READ_ONLY)
    async def _get_prompt_result(task_id: uuid.UUID, ref: str = "summary") -> PromptResult:
        """Fetch the rendered text for one prompt result of a task.

        ref is "summary" (the default: the markdown summary) or a "source:id"
        string for another prompt, e.g. "user:<prompt-uuid>".

        Deprecated: use `get_recording_prompt_result`, which also works once
        the task was deleted. Kept for clients that hold nothing but a task id.
        """
        session_factory = get_db_session_factory()
        async with session_factory() as session:
            user, _settings = await mcp_authenticate(session)
            return await get_prompt_result(task_id=task_id, ref=ref, user=user, repo=Repo(session))

    @mcp.tool(name="wait_for_task", annotations=READ_ONLY)
    async def _wait_for_task(
        task_id: uuid.UUID,
        until: Literal["transcript", "summary", "done"] = "done",
        timeout_seconds: int = 300,
    ) -> WaitResult:
        """Block until the task reaches the target stage or the timeout fires."""
        # We resolve the user first inside a short-lived session, then release it
        # before opening Redis — the wait can block for up to 30 min and we don't
        # want to hold a DB connection that whole time.
        session_factory = get_db_session_factory()
        async with session_factory() as auth_session:
            user, settings = await mcp_authenticate(auth_session)
        redis = make_redis(settings.redis_url)
        try:
            async with session_factory() as session:
                return await wait_for_task(
                    task_id=task_id, until=until, timeout_seconds=timeout_seconds,
                    user=user, repo=Repo(session), redis=redis,
                    events_channel=f"{settings.redis_prefix}events",
                )
        finally:
            await redis.aclose()
