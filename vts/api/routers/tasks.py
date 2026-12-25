"""Task lifecycle: create, list, inspect, mutate, and the live event stream.

The core of the API — creating tasks from a URL or an uploaded file, paging
the task list, and the batch transitions (pause / resume / delete / archive). `/api/events` lives here too: it is the SSE channel over
task state.

Split out of `vts.api.main.create_app()` — see docs/plans/main-py-split.md.
Handler bodies are unchanged.

This is the most connected router: it leans on many shared helpers
(`serialize_task`, the queue-position cache, ...).
They live in `vts.api._helpers` rather than here because other routers need
them too — four of them render tasks.

No `tags=` on the router: `_install_custom_openapi()` in `vts.api.main`
derives the OpenAPI tag from the URL prefix, and an explicit tag overrides it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import uuid
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, NamedTuple

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from vts import __version__
from vts.api._helpers.recording_content import recording_for_task_or_404, recording_result
from vts.api._helpers.recordings import AnnouncedRun, ArchiveOutcome, announce_archived, announce_deleted, announce_paused, announce_queued, announce_running, archive_recording, cancel_and_delete_run, finish_requested_delete, lock_for_archive, rename_recording_for_task, strip_archived
from vts.api._helpers.serialization import can_pause_task, can_resume_task, load_recording_tags, serialize_task, serialize_task_compact, tag_outs
from vts.api._helpers.task_input import _ALLOWED_UPLOAD_SUFFIXES, _enqueue_uploaded_task, _get_cached_queue_positions, _get_lane_positions, _normalize_delivery_json, _normalize_prompts_json, normalize_display_name, stage_dependencies_or_422, tag_filter_or_none, tag_names_from_form, tag_names_or_422
from vts.api.deps import (
    get_current_user,
    get_redis,
    get_session_dep,
    get_settings_dep,
)
from vts.api.schemas import (
    BatchResultOut,
    EditLockAcquireIn,
    EditLockOut,
    EditLockReleaseIn,
    EditLockRenewedOut,
    EditLockTokenIn,
    TagNamesIn,
    TagOut,
    TaskCompactOut,
    TaskCreateRequest,
    TaskIdsRequest,
    TaskOut,
    TaskUpdate,
)
from vts.core.config import Settings
from vts.db.models import Task, TaskStatus
from vts.db.repo import Repo
from vts.services import edit_lock
from vts.services import task_status as _ts
from vts.services.auth import AuthenticatedUser
from vts.services.recording_state import was_started_from_a_version
from vts.services.redis_bus import RedisBus, announce_status, task_status_data
from vts.services.redis_outage import OUTAGE_ERRORS, limited, redis_outage
from vts.services.speaker_resolution import unresolved_voices_by_task
from vts.services.storage import task_dir
from vts.services.reprocess import (
    FilesUnsettled,
    ReprocessRefused,
    defers_delete,
    is_being_deleted,
    lock_run_for_delete,
    merge_run_options,
    on_rerun_retry,
    request_delete,
    restores_on_delete,
    undo_failed_retry,
    unfinished_run_guard,
)
from vts.services.task_progress import summary_progress_for_task

logger = logging.getLogger(__name__)

router = APIRouter()

# Task options a preset can supply. Tags and delivery are handled separately:
# tags are names on the recording, and inherited delivery skips validation.
_PRESET_FIELDS = ("language", "audio_only", "transcript", "diarize", "prompts")


async def _apply_preset(
    request: TaskCreateRequest, repo: Repo, user_id: uuid.UUID
) -> tuple[TaskCreateRequest, bool]:
    """The request with its preset expanded (vts-xv26).

    Same expansion as the MCP `submit_video`, with one difference on purpose:
    "the caller set it" means the field was SENT (`model_fields_set`), not that
    its value differs from the default. MCP has only plain keyword arguments
    and cannot tell an explicit `diarize=False` from an omitted one; here
    an explicit default would otherwise silently lose to the preset.

    Returns the merged request and whether its delivery came from the preset.
    Building the merged request (it carries no preset) is where the stage
    dependency rules run: the schema validator skips them while a preset is
    still unexpanded, so they judge the effective options exactly once
    (vts-qfru).
    """
    from pydantic import ValidationError

    from vts.services.preset_expand import expand_preset_options, resolve_preset
    from vts.services.preset_registry import list_system_presets
    from vts.services.tags import preset_tag_ids

    assert request.preset is not None
    source, ref_id = request.preset.source, request.preset.id
    user_options: dict | None = None
    if source == "user":
        try:
            preset_id = uuid.UUID(ref_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Preset not found") from None
        row = await repo.get_preset(user_id, preset_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Preset not found")
        user_options = row.options
    resolved = resolve_preset(source, ref_id, list_system_presets(), user_options)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Unknown system preset")
    valid_prompt_ids = {str(p.id) for p in await repo.list_prompts(user_id)}
    base = expand_preset_options(resolved, valid_prompt_ids)

    sent = request.model_fields_set
    merged = request.model_dump(exclude={"preset"})
    for field in _PRESET_FIELDS:
        if field not in sent:
            merged[field] = base[field]
    if "speaker_no_manual_stop" not in sent:
        merged["speaker_no_manual_stop"] = (
            bool(merged["diarize"]) and base["speaker_no_manual_stop"]
        )
    delivery_from_preset = "delivery" not in sent
    if delivery_from_preset:
        merged["delivery"] = base["delivery"]
    if "tags" not in sent and user_options is not None:
        # A user preset holds tag ids; only those still the user's own apply.
        tags = await repo.tags_by_ids(user_id, preset_tag_ids(user_options))
        merged["tags"] = [t.name for t in tags]
    try:
        return TaskCreateRequest(**merged), delivery_from_preset
    except ValidationError as exc:
        detail = "; ".join(str(e.get("msg", "")).removeprefix("Value error, ") for e in exc.errors())
        raise HTTPException(status_code=422, detail=detail) from None


@router.post("/api/tasks", response_model=TaskOut)
async def create_task(
    request: TaskCreateRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> TaskOut:
    from vts.services.delivery_submit import (
        DeliveryValidationError,
        validate_delivery_refs,
    )

    repo = Repo(session)
    effective_user_id = uuid.UUID(user.id)
    delivery_from_preset = False
    if request.preset is not None:
        request, delivery_from_preset = await _apply_preset(request, repo, effective_user_id)
    tag_names = tag_names_or_422(request.tags)
    options = request.model_dump()
    options.pop("url", None)
    # Tags belong to the recording, not to the task's options.
    options.pop("tags", None)
    options.pop("preset", None)
    if not delivery_from_preset:
        # Explicit submit: an unknown target or an unavailable adapter is an
        # error the caller should see now, before any work is done. Delivery
        # inherited from a preset is not gated that way, as on the MCP path: a
        # temporarily missing plugin parks the delivery instead of failing the
        # task.
        try:
            options["delivery"] = await validate_delivery_refs(
                repo, effective_user_id, options.get("delivery")
            )
        except DeliveryValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    task_id = uuid.uuid4()
    artifact = task_dir(settings.artifacts_root, user.username, task_id)
    artifact.mkdir(parents=True, exist_ok=True)
    task = await repo.create_task(
        user_id=effective_user_id,
        source_url=request.url,
        options=options,
        artifact_dir=str(artifact),
        task_id=task_id,
    )
    recording = await repo.recording_for_task(task.id)
    tags = await repo.set_recording_tags(recording, tag_names) if tag_names else []
    await session.commit()
    bus = RedisBus(redis, settings)
    await bus.notify_queued()
    await bus.publish_event(
        user_id=str(task.user_id),
        task_id=str(task.id),
        event="task_status",
        data=task_status_data(task.status.value, task.recording_id),
    )
    set_committed_value(task, "steps", [])
    queue_positions = await _get_cached_queue_positions(redis, repo, settings.redis_prefix)
    lane_positions = await _get_lane_positions(redis, settings.redis_prefix)
    asr_progress = await repo.get_asr_progress_for_tasks([task.id])
    summary_progress = {task.id: summary_progress_for_task(task)}
    return serialize_task(
        task, queue_positions, asr_progress, summary_progress, lane_positions, recording,
        tags=tags, vendor_prompt=await repo.vendor_prompt_id(task.user_id),
    )


@router.get("/api/tasks/{task_id}/results/{source}/{ref}", include_in_schema=False)
async def get_prompt_result(
    task_id: uuid.UUID,
    source: str,
    ref: str,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> PlainTextResponse:
    # An adapter since vts-lzad: the recording owns the results.
    repo = Repo(session)
    user_id = uuid.UUID(user.id)
    recording = await recording_for_task_or_404(repo, user_id, task_id)
    return recording_result(
        recording, source, ref, vendor_prompt=await repo.vendor_prompt_id(user_id),
    )


@router.post("/api/tasks/upload", response_model=TaskOut)
async def upload_task(
    file: UploadFile = File(...),
    language: str | None = Form(default=None),
    display_name: str | None = Form(default=None),
    # Accepted and ignored: existing clients (stale tabs, scripts) still post
    # it. Rejecting would break them for a flag that never did anything here.
    audio_only: bool = Form(default=False),  # noqa: ARG001
    transcript: bool = Form(default=True),
    diarize: bool = Form(default=False),
    speaker_no_manual_stop: bool = Form(default=False),
    prompts: str | None = Form(default=None),
    delivery: str | None = Form(default=None),
    # JSON list of tag names, encoded like `prompts` (vts-qwcj).
    tags: str | None = Form(default=None),
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> TaskOut:
    normalized_prompts = _normalize_prompts_json(prompts)
    tag_names = tag_names_from_form(tags)
    normalized_delivery = _normalize_delivery_json(delivery)
    stage_dependencies_or_422(
        transcript=transcript, diarize=diarize,
        speaker_no_manual_stop=speaker_no_manual_stop,
        prompts=normalized_prompts, delivery=normalized_delivery,
    )
    original_filename = file.filename or "upload"
    suffix = Path(original_filename).suffix.lower()
    if suffix not in _ALLOWED_UPLOAD_SUFFIXES:
        raise HTTPException(status_code=422, detail=f"Unsupported file type: {suffix or '(none)'}")

    from vts.services.delivery_submit import (
        DeliveryValidationError,
        validate_delivery_refs,
    )

    repo = Repo(session)
    effective_user_id = uuid.UUID(user.id)
    # Same rule as the URL path: an explicit submit naming an unknown
    # target or an unavailable adapter fails now, before the bytes are
    # written, rather than at delivery time.
    try:
        normalized_delivery = await validate_delivery_refs(
            repo, effective_user_id, normalized_delivery
        )
    except DeliveryValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    task_id = uuid.uuid4()
    artifact = task_dir(settings.artifacts_root, user.username, task_id)
    artifact.mkdir(parents=True, exist_ok=True)
    media_dir = artifact / "media"
    media_dir.mkdir(exist_ok=True)

    safe_name = "audio.original" + suffix
    dest = media_dir / safe_name
    content = await file.read()
    await asyncio.to_thread(dest.write_bytes, content)

    source_url = f"file://{Path(original_filename).name}"
    options = {
        "language": language or None,
        # See /api/uploads/init: file:// tasks are never downloaded, so the
        # yt-dlp audio_only hint is normalized away rather than trusted.
        "audio_only": False,
        "transcript": transcript,
        # Persist explicitly, even when false: diarize_enabled() treats a
        # missing key as "unset" and falls back to the server default, so
        # dropping it here silently overrode the user's choice (vts-552).
        "diarize": diarize,
        "speaker_no_manual_stop": speaker_no_manual_stop,
        "prompts": normalized_prompts,
        "delivery": normalized_delivery,
    }
    task = await repo.create_task(
        user_id=effective_user_id,
        source_url=source_url,
        options=options,
        artifact_dir=str(artifact),
        task_id=task_id,
        source_title=normalize_display_name(display_name),
    )
    if tag_names:
        await repo.set_recording_tags(await repo.recording_for_task(task.id), tag_names)
    await session.commit()
    return await _enqueue_uploaded_task(task, repo, redis, settings)


@router.get(
    "/api/tasks",
    response_model=list[TaskOut] | list[TaskCompactOut],
)
async def list_tasks(
    limit: int | None = None,
    offset: int = 0,
    compact: bool = False,
    before_ts: datetime | None = None,
    before_id: uuid.UUID | None = None,
    after_ts: datetime | None = None,
    after_id: uuid.UUID | None = None,
    order: str = "desc",
    q: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    source_type: str | None = None,
    tag: list[str] | None = Query(default=None),
    tag_match: Literal["all", "any"] = "all",
    view: Literal["all", "processing"] = "all",
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> list[TaskOut] | list[TaskCompactOut]:
    """List the user's tasks, newest first. Page with `limit`/`offset` or the
    `before_*`/`after_*` cursors plus `order`; `compact=true` for slim records.
    Filter with `q`, `created_from`/`created_to`, `source_type` (`file`|`url`),
    `tag` (repeatable) and `tag_match`; `view=processing` for in-progress runs."""
    if limit is not None and limit < 0:
        raise HTTPException(status_code=422, detail="limit must be non-negative")
    if offset < 0:
        raise HTTPException(status_code=422, detail="offset must be non-negative")
    if limit is not None and limit > 500:
        raise HTTPException(status_code=422, detail="limit must be <= 500")
    if order not in ("asc", "desc"):
        raise HTTPException(status_code=422, detail="order must be 'asc' or 'desc'")
    if source_type is not None and source_type not in ("file", "url"):
        raise HTTPException(
            status_code=422, detail="source_type must be 'file' or 'url'"
        )
    if created_from is not None and created_to is not None and created_from > created_to:
        # Rejected rather than returning an empty list: an inverted range
        # is a caller mistake, and silently returning nothing looks like
        # "you have no tasks".
        raise HTTPException(
            status_code=422, detail="created_from must not be after created_to"
        )
    if (before_ts is None) != (before_id is None):
        raise HTTPException(status_code=422, detail="before_ts and before_id must be supplied together")
    if (after_ts is None) != (after_id is None):
        raise HTTPException(status_code=422, detail="after_ts and after_id must be supplied together")
    before = (before_ts, before_id) if before_ts is not None else None
    after = (after_ts, after_id) if after_ts is not None else None
    if before is not None and after is not None and not (after < before):
        raise HTTPException(status_code=422, detail="after cursor must be older than before cursor")
    repo = Repo(session)
    filters = {
        "q": q,
        "created_from": created_from,
        "created_to": created_to,
        "source_type": source_type,
        "tags": tag_filter_or_none(tag),
        "tag_match": tag_match,
    }
    # tag_match alone narrows nothing, so it is not part of the "filtered" test.
    filtering = any(
        v is not None and v != "" for k, v in filters.items() if k != "tag_match"
    )
    if before is not None or after is not None or filtering or view == "processing":
        # A filtered request goes through the cursor query even without a
        # cursor: it is the only one that knows the filters, and it
        # degrades to "newest first, limited" when no cursor is given —
        # which is exactly what the legacy branch did.
        tasks = await repo.list_tasks_page(
            uuid.UUID(user.id),
            before=before,
            after=after,
            order=order,
            limit=limit if limit is not None else settings.tasks_page_size,
            processing=view == "processing",
            **filters,
        )
    else:
        tasks = await repo.list_tasks_for_user(
            uuid.UUID(user.id), limit=limit, offset=offset,
        )
    queue_positions = await _get_cached_queue_positions(redis, repo, settings.redis_prefix)
    lane_positions = await _get_lane_positions(redis, settings.redis_prefix)
    task_ids = [task.id for task in tasks]
    asr_progress = await repo.get_asr_progress_for_tasks(task_ids)
    summary_progress = {task.id: summary_progress_for_task(task) for task in tasks}
    recordings = await repo.recordings_for_tasks(task_ids)
    vendor_prompt = await repo.vendor_prompt_id(uuid.UUID(user.id))
    # One query for the page's tags, keyed by recording id.
    tags_by_recording = await repo.tags_for_recordings([r.id for r in recordings.values()])

    def _tags(task: Task) -> list:
        recording = recordings.get(task.id)
        return tags_by_recording.get(recording.id, []) if recording else []

    unresolved = await unresolved_voices_by_task(
        repo, uuid.UUID(user.id), tasks, recordings
    )

    if compact:
        compact_rows = [
            serialize_task_compact(
                task, queue_positions, asr_progress, summary_progress, lane_positions,
                recordings.get(task.id), tags=_tags(task), vendor_prompt=vendor_prompt,
            )
            for task in tasks
        ]
        for row in compact_rows:
            row.unresolved_voices = unresolved.get(row.id)
        return compact_rows
    rows = [
        serialize_task(
            task, queue_positions, asr_progress, summary_progress, lane_positions,
            recordings.get(task.id), tags=_tags(task), vendor_prompt=vendor_prompt,
        )
        for task in tasks
    ]
    for row in rows:
        row.unresolved_voices = unresolved.get(row.id)
    return rows


@router.get("/api/tasks/queue-positions", include_in_schema=False)
async def get_queue_positions(
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> JSONResponse:
    repo = Repo(session)
    positions = await _get_cached_queue_positions(redis, repo, settings.redis_prefix)
    # Places are counted over everyone's queue; the answer names the caller's
    # own tasks only.
    own = await repo.get_tasks_for_user(uuid.UUID(user.id), list(positions))
    return JSONResponse({str(task.id): positions[task.id] for task in own})


@router.get("/api/tasks/count", include_in_schema=False)
async def count_tasks(
    q: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    source_type: str | None = None,
    tag: list[str] | None = Query(default=None),
    tag_match: Literal["all", "any"] = "all",
    view: Literal["all", "processing"] = "all",
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> JSONResponse:
    """How many tasks match the current filters, ignoring pagination.

    The list endpoint returns one PAGE, so the UI cannot derive this by counting
    what it rendered — with infinite scroll that would show "8" until you
    scrolled. Same filter arguments as `/api/tasks`, validated the same way, so
    a request the list rejects is not silently counted here instead.

    MUST stay above `/api/tasks/{task_id}`: that route would otherwise match
    "count" and fail parsing it as a UUID (the same ordering constraint the
    queue-positions route above has).
    """
    if source_type is not None and source_type not in ("file", "url"):
        raise HTTPException(
            status_code=422, detail="source_type must be 'file' or 'url'"
        )
    if created_from is not None and created_to is not None and created_from > created_to:
        raise HTTPException(
            status_code=422, detail="created_from must not be after created_to"
        )
    repo = Repo(session)
    total = await repo.count_tasks_page(
        uuid.UUID(user.id),
        q=q,
        created_from=created_from,
        created_to=created_to,
        source_type=source_type,
        tags=tag_filter_or_none(tag),
        tag_match=tag_match,
        processing=view == "processing",
    )
    return JSONResponse({"total": total})


@router.get("/api/tasks/{task_id}", response_model=TaskOut)
async def get_task(
    task_id: uuid.UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> TaskOut:
    repo = Repo(session)
    task = await _task_or_404(repo, user, task_id)
    queue_positions = await _get_cached_queue_positions(redis, repo, settings.redis_prefix)
    lane_positions = await _get_lane_positions(redis, settings.redis_prefix)
    asr_progress = await repo.get_asr_progress_for_tasks([task.id])
    summary_progress = {task.id: summary_progress_for_task(task)}
    recording = await repo.recording_for_task(task.id)
    out = serialize_task(
        task, queue_positions, asr_progress, summary_progress, lane_positions, recording,
        tags=await load_recording_tags(repo, recording),
        vendor_prompt=await repo.vendor_prompt_id(task.user_id),
    )
    out.unresolved_voices = (
        await unresolved_voices_by_task(
            repo, uuid.UUID(user.id), [task], {task.id: recording} if recording else {}
        )
    ).get(task.id)
    return out


@router.patch("/api/tasks/{task_id}", response_model=TaskOut)
async def update_task(
    task_id: uuid.UUID,
    payload: TaskUpdate,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> TaskOut:
    repo = Repo(session)
    task = await _task_or_404(repo, user, task_id)
    task.source_title = normalize_display_name(payload.display_name)
    # Carry it through to the recording, which is what the library shows — but
    # only if nobody has named the recording itself (vts-lib2).
    await rename_recording_for_task(session, task)
    await session.commit()
    queue_positions = await _get_cached_queue_positions(redis, repo, settings.redis_prefix)
    lane_positions = await _get_lane_positions(redis, settings.redis_prefix)
    asr_progress = await repo.get_asr_progress_for_tasks([task.id])
    summary_progress = {task.id: summary_progress_for_task(task)}
    recording = await repo.recording_for_task(task.id)
    out = serialize_task(
        task, queue_positions, asr_progress, summary_progress, lane_positions, recording,
        tags=await load_recording_tags(repo, recording),
        vendor_prompt=await repo.vendor_prompt_id(task.user_id),
    )
    out.unresolved_voices = (
        await unresolved_voices_by_task(
            repo, uuid.UUID(user.id), [task], {task.id: recording} if recording else {}
        )
    ).get(task.id)
    return out


@router.put("/api/tasks/{task_id}/tags", response_model=list[TagOut])
async def set_task_tags(
    task_id: uuid.UUID,
    payload: TagNamesIn,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> list[TagOut]:
    """Replace the tags of the task's recording with `names`; missing tags
    are created. Same as PUT /api/recordings/{id}/tags."""
    names = tag_names_or_422(payload.names)
    repo = Repo(session)
    recording = await recording_for_task_or_404(repo, uuid.UUID(user.id), task_id)
    tags = await repo.set_recording_tags(recording, names)
    await session.commit()
    return tag_outs(tags)


@router.post("/api/tasks/pause", response_model=BatchResultOut)
async def pause_tasks(
    request: TaskIdsRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> BatchResultOut:
    repo = Repo(session)
    bus = RedisBus(redis, settings)
    tasks = await repo.get_tasks_for_user(uuid.UUID(user.id), request.task_ids)
    task_map = {task.id: task for task in tasks}
    results: dict[str, str] = {}
    announced: list[AnnouncedRun] = []
    # Locked one at a time, in id order, as resume does.
    for task_id in sorted(request.task_ids, key=str):
        tid = str(task_id)
        task = task_map.get(task_id)
        if task is None:
            results[tid] = "not_found"
            continue
        # Decided on the row locked and read afresh: a queued run locked here
        # cannot be dequeued (the worker skips locked rows), so it is paused
        # without the bus's flag. Only a run a worker holds gets the flag,
        # which the worker clears when it honours the pause; a flag on a run
        # no worker holds would never be cleared, and a pending pause is what
        # makes a delete wait for the worker (vts-6ybt).
        if await repo.lock_task(task.id) is None:
            results[tid] = "not_found"
            continue
        if not can_pause_task(task.status):
            results[tid] = f"cannot_pause:{task.status.value}"
            continue
        was_queued = task.status == TaskStatus.queued
        await repo.set_task_status(task, TaskStatus.paused)
        if not was_queued:
            await bus.request_pause(task_id)
        results[tid] = "paused"
        announced.append(AnnouncedRun.of(task))
    await session.commit()
    # A list or page open elsewhere learns it at once, not when the worker
    # honours the pause (vts-6ybt).
    await announce_paused(bus, announced)
    return BatchResultOut(results=results)


@router.post("/api/tasks/resume", response_model=BatchResultOut)
async def resume_tasks(
    request: TaskIdsRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> BatchResultOut:
    repo = Repo(session)
    owned = {task.id for task in await repo.get_tasks_for_user(uuid.UUID(user.id), request.task_ids)}
    results: dict[str, str] = {}
    queued: list[AnnouncedRun] = []
    running: list[AnnouncedRun] = []
    bus = RedisBus(redis, settings)
    # Runs whose pause a worker had still to honour when it was withdrawn.
    pauses_withdrawn: set[uuid.UUID] = set()
    # One run at a time, in id order, each in a transaction of its own: a
    # Retry swaps the recording's files at once, so what it did must be
    # committed before the next run can fail (vts-6ybt). A failure is that
    # run's result, and the runs queued before it stay queued and are told.
    for task_id in sorted(set(request.task_ids), key=str):
        tid = str(task_id)
        if task_id not in owned:
            results[tid] = "not_found"
            continue
        try:
            results[tid], run = await _resume_run(
                session, repo, bus, task_id, settings=settings, pauses_withdrawn=pauses_withdrawn,
            )
        except ReprocessRefused as exc:
            # Refused by the database at the commit, the files may have been
            # replaced already.
            await _settle_failed_resume(
                session, bus, task_id, pause_withdrawn=task_id in pauses_withdrawn,
            )
            results[tid] = f"cannot_resume:{exc.reason}"
            continue
        except Exception:  # noqa: BLE001 - reported as this run's result
            logger.exception("resuming task_id=%s failed", task_id)
            resumed, run = await _settle_failed_resume(
                session, bus, task_id, pause_withdrawn=task_id in pauses_withdrawn,
            )
            results[tid] = "queued" if resumed else "error"
        if run is None:
            continue
        (running if task_id in pauses_withdrawn else queued).append(run)
    if queued or running:
        try:
            await bus.notify_queued()
        except Exception:  # noqa: BLE001 - committed; the worker also looks by itself
            logger.warning("could not wake the worker after a resume", exc_info=True)
    # Announced at once: a Retry of a parked rerun has just put the run's
    # partial results back, and the Library row must not keep saying the
    # reprocessing failed until a worker picks the run up (vts-6ybt).
    await announce_queued(bus, queued)
    await announce_running(bus, running)
    return BatchResultOut(results=results)


async def _resume_run(
    session: AsyncSession, repo: Repo, bus: RedisBus, task_id: uuid.UUID, *, settings: Settings,
    pauses_withdrawn: set[uuid.UUID],
) -> tuple[str, AnnouncedRun | None]:
    """Queue one run again, and COMMIT. Returns its result ("queued" for any
    run that goes on), and the run to announce then.

    A paused run whose pause flag is still up is held by a worker, which has
    not honoured the pause yet: the flag is withdrawn and the run is `running`
    again, not `queued`. Queued, it would read as nobody's, and an edit or a
    delete would be applied under the worker (vts-6ybt). It is added to
    `pauses_withdrawn` before the flag goes: it is announced as running, and
    `_settle_failed_resume` needs to know.

    The flag is read under the run's lock, and a worker honours a pause under
    the same lock, so the two cannot cross. A flag no worker is behind (a
    failed resume raised it again, a worker died) makes this write `running`
    on a run nobody has; the worker pool queues such a run within seconds
    (`WorkerPool.settle_unheld`)."""
    # Read afresh under a lock: a run whose delete was requested is not
    # queued again, and its pending requests stay (vts-6ybt).
    task = await repo.lock_task(task_id)
    result = "queued"
    if task is None:
        result = "not_found"
    elif (task.options or {}).get("delete_requested"):
        result = "cannot_resume:being_deleted"
    elif not can_resume_task(task.status):
        result = f"cannot_resume:{task.status.value}"
    if task is None or result != "queued":
        await session.commit()
        return result, None
    # A failed rerun gets its partial results back and the recording follows
    # it again (vts-6ybt). A restore that raises leaves the run unqueued, so
    # it never runs over the previous version.
    await on_rerun_retry(session, task, settings=settings)
    was_paused = task.status == TaskStatus.paused
    # Resumed by the user: no dialog's release may unpause it later.
    task.paused_for_edit = False
    run = AnnouncedRun.of(task)
    # Every resumable status is already unfinished, so the run was the
    # recording's one unfinished run before and stays it; guarded so a
    # violation could only ever read as a refusal, never as an error.
    held = was_paused and await bus.is_pause_requested(task_id)
    if held:
        pauses_withdrawn.add(task_id)
    async with unfinished_run_guard(session):
        await repo.set_task_status(task, TaskStatus.running if held else TaskStatus.queued)
        # Clearing the pause flag alone is not enough. `admit` checks the
        # cancel flag first and diverts the task straight to `canceled`
        # without ever starting it, logging only "skipping canceled task
        # before start" — so a resume of a task that carries a stale cancel
        # flag reads to the user as a silent delete. Resume means "run this
        # task as it is", so it withdraws every pending request against it
        # (vts-gouq).
        #
        # Last before the commit, under the run's lock: from the commit on a
        # worker may take the run, and a flag that could not be cleared would
        # cancel it unseen. So a Redis error fails this resume, uncommitted.
        # Should the commit fail instead, the pause is requested again
        # (`_settle_failed_resume`): a worker may still be on the paused run's
        # step, and stops for the flag alone. A withdrawn cancel stays
        # withdrawn: only a delete requests one, and a run being deleted is
        # refused above, so one found here is stale.
        await bus.clear_cancel_request(task_id)
        await bus.clear_pause_request(task_id)
        await session.commit()
    return result, run


async def _settle_failed_resume(
    session: AsyncSession, bus: RedisBus, task_id: uuid.UUID, *, pause_withdrawn: bool,
) -> tuple[bool, AnnouncedRun | None]:
    """`_resume_run` raised. Puts the recording's files back where its rows
    are (`undo_failed_retry`), and with `pause_withdrawn` the pause request of
    a run that is still paused. Returns whether the run is resumed all the same
    (the commit itself raised, after the server had committed), and the run
    to announce: with `pause_withdrawn` it goes on running, else it is queued;
    none when a worker has taken it since and announced it."""
    try:
        run = await undo_failed_retry(session, task_id)
    except Exception:  # noqa: BLE001 - the run stays failed; the next Retry restores again
        logger.exception("settling the failed resume of task_id=%s", task_id)
        await session.rollback()
        return False, None
    if run is None:
        return False, None
    if pause_withdrawn:
        await _request_pause_again(session, bus, task_id)
    active = _ts.is_active(TaskStatus(run.status))
    if run.status == TaskStatus.queued or (active and pause_withdrawn):
        return True, AnnouncedRun.of(run)
    return active, None


async def _request_pause_again(session: AsyncSession, bus: RedisBus, task_id: uuid.UUID) -> None:
    """Raise the pause flag a failed resume withdrew, if the run still reads
    paused: the worker stops for the flag alone, and it is what tells a delete
    or an edit that the worker still holds the run. Under the run's lock, so
    that no other resume comes in between. Should the worker have let go
    meanwhile, the flag has nobody to clear it: the worker pool withdraws it
    (`WorkerPool.settle_unheld`)."""
    try:
        run = await Repo(session).lock_task(task_id)
        if run is not None and run.status == TaskStatus.paused:
            await bus.request_pause(task_id)
        await session.commit()
    except Exception:  # noqa: BLE001 - logged, the resume has failed already
        logger.exception("could not request the pause of task_id=%s again", task_id)
        await session.rollback()


async def _task_or_404(repo: Repo, user: AuthenticatedUser, task_id: uuid.UUID) -> Task:
    task = await repo.get_task_for_user(uuid.UUID(user.id), task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.post("/api/tasks/{task_id}/edit-lock", response_model=EditLockOut)
async def acquire_edit_lock(
    task_id: uuid.UUID,
    payload: EditLockAcquireIn | None = None,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> EditLockOut:
    """Lock an unfinished run for the reprocess dialog; the same `token`
    again renews the lock. 409 `being_edited` while another dialog holds it,
    `not_editable` for a finished run, `being_deleted` for a run whose
    delete was requested."""
    # vts-6ybt. The docstring is the OpenAPI description (300 characters).
    task = await _task_or_404(Repo(session), user, task_id)
    try:
        lock = await edit_lock.acquire(
            session, RedisBus(redis, settings), task, now=edit_lock.current_time(),
            token=payload.token if payload is not None else None,
        )
    except ReprocessRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.reason) from exc
    await session.commit()
    return EditLockOut(
        token=lock.token, expires_at=lock.expires_at, mode=lock.mode,
        options=lock.options, base=lock.base,
        pending_start_stage=lock.pending.start_stage if lock.pending else None,
        resend=lock.pending.resend if lock.pending else None,
    )


@router.put("/api/tasks/{task_id}/edit-lock", response_model=EditLockRenewedOut)
async def renew_edit_lock(
    task_id: uuid.UUID,
    payload: EditLockTokenIn,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
) -> EditLockRenewedOut:
    """The dialog's heartbeat. 409 `lock_lost` for a wrong or expired token."""
    task = await _task_or_404(Repo(session), user, task_id)
    try:
        expires_at = await edit_lock.heartbeat(
            session, task, payload.token, now=edit_lock.current_time(),
        )
    except ReprocessRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.reason) from exc
    await session.commit()
    return EditLockRenewedOut(expires_at=expires_at)


@router.delete("/api/tasks/{task_id}/edit-lock", status_code=204)
async def release_edit_lock(
    task_id: uuid.UUID,
    payload: EditLockReleaseIn,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> Response:
    """The dialog closes. Without changes, a run paused for the dialog is
    queued again. 409 `lock_lost` when the token is not the run's lock."""
    task = await _task_or_404(Repo(session), user, task_id)
    try:
        await edit_lock.release(
            session, RedisBus(redis, settings), task, payload.token, changed=payload.changed,
        )
    except ReprocessRefused as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.reason) from exc
    return Response(status_code=204)


async def _defers_delete(bus: RedisBus, run: Any) -> bool:
    """`defers_delete`, with the pause flag read only for a paused rerun."""
    pause_requested = (
        run.status == TaskStatus.paused and was_started_from_a_version(run.options)
        and await bus.is_pause_requested(run.id)
    )
    return defers_delete(run, pause_requested=pause_requested)


@router.delete("/api/tasks", response_model=BatchResultOut)
async def delete_tasks(
    request: TaskIdsRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> BatchResultOut:
    """Forgets one run per id; the recording stays with its files and search
    chunks (use DELETE /api/recordings/{id} to delete everything)."""
    repo = Repo(session)
    tasks = await repo.get_tasks_for_user(uuid.UUID(user.id), request.task_ids)
    task_map = {task.id: task for task in tasks}
    results: dict[str, str] = {}
    bus = RedisBus(redis, settings)
    artifacts_to_remove: list[Path] = []
    tasks_to_delete: list = []
    deferred: list = []
    refused: list = []
    failure: Exception | None = None
    # Reruns no worker holds whose delete puts files back. That cannot be part
    # of the commit, so their mark is committed first: if the process ends in
    # between, the run is not resumed over the previous version's files, and
    # the next delete, or the worker's start, finishes it (vts-isid).
    restoring: list = []
    # What those runs waited for, should the delete be refused.
    waited: dict[uuid.UUID, _Waited] = {}
    for task_id in request.task_ids:
        tid = str(task_id)
        task = task_map.get(task_id)
        if task is None:
            results[tid] = "not_found"
            continue
        tasks_to_delete.append(task)
        results[tid] = "deleted"
    # Locked in id order, whatever order the request names them, as resume
    # does: two batches over the same runs cannot deadlock.
    tasks_to_delete.sort(key=lambda t: str(t.id))
    if tasks_to_delete:
        # Audit, not debug output (vts-om71). Deleting drops the row AND
        # rmtree's the artifacts, so the access log's bare
        #   "DELETE /api/tasks HTTP/1.1" 200 OK
        # was the only trace an irreversible operation left behind — no actor
        # and no ids. Both identities go in: `acting_as` alone cannot tell a
        # user deleting their own tasks from an admin impersonating them,
        # which is exactly what a 2026-08-24 incident could not reconstruct.
        logger.info(
            "task.delete requested_by=%s acting_as=%s count=%d task_ids=%s",
            user.requested_by,
            user.acting_as,
            len(tasks_to_delete),
            ",".join(str(t.id) for t in tasks_to_delete),
        )
        # A rerun a worker is processing is restored to the recording's
        # previous version when it goes, and the worker may still be writing
        # the files the restore puts back. Its delete is only requested here
        # and finished by the worker (vts-6ybt). The decision is taken on the
        # run locked and read afresh, and taken again right before a
        # synchronous delete: the worker may start a queued run between the
        # two. A rerun's cancel is requested only after the commit, so the
        # worker can never let go of it before its mark is visible.
        for task in tasks_to_delete:
            locked = await lock_run_for_delete(session, task)
            if locked is not None and await _defers_delete(bus, locked):
                await request_delete(session, task)
                deferred.append(task)
        if deferred:
            await session.commit()
        # All of them before any recording is written, and before a worker is
        # asked to let go: it settles a run it has cancelled under the run's
        # lock, and must find it gone rather than queue it again.
        doomed: list = []
        for task in tasks_to_delete:
            if task in deferred:
                continue
            locked = await lock_run_for_delete(session, task)
            if locked is not None and await _defers_delete(bus, locked):
                await request_delete(session, task)
                deferred.append(task)
            elif locked is not None and restores_on_delete(locked):
                await request_delete(session, task)
                # The status of a run whose delete has not happened: the pages
                # offer to delete it again, and no worker takes it. A canceled
                # run stays as it is: no worker takes that one either, and a
                # newer run may be the recording's one unfinished run already
                # (uq_tasks_one_unfinished_run).
                if _ts.in_processing(locked.status) and locked.status != TaskStatus.failed:
                    waited[locked.id] = _Waited(
                        TaskStatus(locked.status), locked.awaiting_step, locked.error_message,
                    )
                    await repo.set_task_status(locked, TaskStatus.failed)
                restoring.append(task)
            else:
                doomed.append(task)
        await asyncio.gather(
            *[bus.request_cancel(t.id) for t in doomed if not was_started_from_a_version(t.options)],
        )
        for task in doomed:
            # One run goes; its recording stays with its files and segments,
            # unless the run left nothing behind (vts-6ybt). Deleting
            # everything is DELETE /api/recordings/{id}. The directory comes
            # back only when it may go, and goes after the commit.
            try:
                artifact = await cancel_and_delete_run(session, repo, task, settings=settings)
            except FilesUnsettled as exc:
                # Before anything of this run was written: it stays as it is.
                refused.append(task)
                failure = failure or exc
                continue
            if artifact is not None:
                artifacts_to_remove.append(artifact)
        for task in deferred:
            results[str(task.id)] = "deleting"
        tasks_to_delete = [
            t for t in tasks_to_delete
            if t not in deferred and t not in restoring and t not in refused
        ]
    # Read before the commit expires the deleted rows' attributes.
    deleted = [AnnouncedRun.of(t) for t in tasks_to_delete]
    # Those deleted below get theirs once they are gone: should their delete be
    # refused, they may go on by the time the cancel is up.
    rerun_ids = [t.id for t in [*tasks_to_delete, *deferred] if was_started_from_a_version(t.options)]
    held_ids = {t.id for t in deferred}
    restoring_runs = [(t.id, AnnouncedRun.of(t), TaskStatus(t.status)) for t in restoring]
    kept_ids = [t.id for t in refused]
    paused_deferred = [(t.id, AnnouncedRun.of(t)) for t in deferred if t.status == TaskStatus.paused]
    await session.commit()
    # Committed: a rerun's mark (or its deletion) is visible before the
    # worker is asked to let go of it.
    asked = await asyncio.gather(
        *[bus.request_cancel(run_id) for run_id in rerun_ids], return_exceptions=True,
    )
    for run_id, answer in zip(rerun_ids, asked, strict=True):
        if not isinstance(answer, BaseException):
            continue
        logger.error("could not ask for the cancel of rerun %s", run_id, exc_info=answer)
        # Only a run a worker holds needs it. The others are deleted already.
        if run_id in held_ids and isinstance(answer, Exception):
            failure = failure or answer
    # A paused run's worker may have honoured the pause and let go of it
    # before the mark was committed, and found no mark then. Its flag is gone
    # in that case: no worker holds the run, so the delete is finished here.
    # Finishing twice is harmless: the second finds no marked run.
    for run_id, announced in paused_deferred:
        try:
            held = await bus.is_pause_requested(run_id)
        except Exception as exc:  # noqa: BLE001 - raised below, once the others are done
            failure = failure or exc
            continue
        if not held:
            restoring_runs.append((run_id, announced, TaskStatus.paused))
    for run_id, announced, status in restoring_runs:
        marked = True
        try:
            done = await finish_requested_delete(session, run_id, settings=settings)
            # None: another request finished it meanwhile, and announced it; or
            # that one was refused, took the mark off, and the run is there.
            marked = done is not None
            if not marked and await _still_there(session, run_id):
                raise FilesUnsettled()
        except FilesUnsettled as exc:
            # The marks on its versions still say what to put back, so it may
            # go on as before: it is no run whose delete is under way.
            await session.rollback()
            now = await _withdraw_delete(
                session, bus, run_id, waited.get(run_id), marked=marked,
            )
            step = {"awaiting_step": now.step} if now is not None and now.step else {}
            await announce_status(
                bus, announced, (now.status if now is not None else status).value,
                action="a refused delete", **step,
            )
            if now is None:
                kept_ids.append(run_id)
            failure = failure or exc
            continue
        except Exception as exc:  # noqa: BLE001 - raised below, once the others are done
            logger.exception("deleting rerun %s failed", run_id)
            await session.rollback()
            await announce_status(
                bus, announced, status.value, action="a failed delete",
            )
            failure = failure or exc
            continue
        results[str(run_id)] = "deleted"
        if done is not None:
            deleted.append(done)
        # No worker should hold it, but one may, unseen, when Redis has lost
        # the flag of its pause: its step would write over what came back.
        try:
            await bus.request_cancel(run_id)
        except Exception:  # noqa: BLE001 - it is deleted
            logger.warning("could not ask for the cancel of %s", run_id, exc_info=True)
    # The list in another tab (or the page that sent this) drops each row.
    await announce_deleted(bus, deleted)
    await asyncio.gather(
        *[asyncio.to_thread(shutil.rmtree, artifact, True) for artifact in artifacts_to_remove]
    )
    for run_id in kept_ids:
        # Asked for above; left up, it would cancel the run when it goes on.
        try:
            await bus.clear_cancel_request(run_id)
        except Exception:  # noqa: BLE001 - a Resume withdraws it as well
            logger.warning("could not withdraw the cancel of %s", run_id, exc_info=True)
    if isinstance(failure, FilesUnsettled):
        raise HTTPException(status_code=failure.status_code, detail="delete_unsettled") from failure
    if failure is not None:
        raise failure
    return BatchResultOut(results=results)


class _Waited(NamedTuple):
    """How a run that no worker holds stood before its delete made it failed."""

    status: TaskStatus
    step: str | None
    error_message: str | None


async def _still_there(session: AsyncSession, run_id: uuid.UUID) -> bool:
    """Commits."""
    found = await session.scalar(select(Task.id).where(Task.id == run_id))
    await session.commit()
    return found is not None


async def _withdraw_delete(
    session: AsyncSession, bus: RedisBus, run_id: uuid.UUID, before: _Waited | None,
    *, marked: bool,
) -> _Waited | None:
    """A delete was refused: take its mark off the run, which can then be
    resumed again, and let it stand as `before` it. Returns how it stands now.
    Commits. Should that fail (None), the mark stays, and the next delete or
    the worker's start finishes it.

    Without `marked`, another delete that was refused took the mark off
    already. It could not know how the run stood when this one had made it
    failed. A mark found then is a later delete's, which goes on with it.

    The recording's state needs nothing: neither a rerun's failure nor its
    pause changes it. The cancel flag goes first, under the run's lock: from
    the commit on a worker may take a queued run, and would cancel it. While
    it cannot be withdrawn the run stays failed; its Resume tries again."""
    queued = False
    try:
        run = await Repo(session).lock_task(run_id)
        if run is None:
            await session.commit()
            return None
        if marked or not is_being_deleted(run):
            await merge_run_options(session, run_id, drop=("delete_requested",))
            try:
                await bus.clear_cancel_request(run_id)
            except Exception:  # noqa: BLE001 - logged, see above
                logger.warning("could not withdraw the cancel of %s", run_id, exc_info=True)
            else:
                if before is not None and run.status == TaskStatus.failed:
                    # No newer run can have started: a failed one holds the
                    # recording's place for its one unfinished run, too.
                    await Repo(session).set_task_status(
                        run, before.status, error_message=before.error_message,
                    )
                    run.awaiting_step = before.step
                    queued = before.status is TaskStatus.queued
        now = _Waited(TaskStatus(run.status), run.awaiting_step, run.error_message)
        await session.commit()
    except Exception:  # noqa: BLE001 - logged, the delete is refused in any case
        logger.exception("could not withdraw the delete of rerun %s", run_id)
        await session.rollback()
        return None
    if queued:
        try:
            await bus.notify_queued()
        except Exception:  # noqa: BLE001 - the worker polls
            logger.warning("a refused delete could not wake the worker", exc_info=True)
    return now


@router.post("/api/tasks/archive", response_model=BatchResultOut)
async def archive_tasks(
    request: TaskIdsRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session_dep),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> BatchResultOut:
    repo = Repo(session)
    results: dict[str, str] = {}
    # In the order named, once each.
    requested = list(dict.fromkeys(request.task_ids))
    user_id = uuid.UUID(user.id)
    owned = {task.id: task for task in await repo.get_tasks_for_user(user_id, requested)}
    # Archive is a recording action (vts-6ybt): a run with a recording
    # archives the whole recording, so its media goes once and for every run.
    # Only a legacy task without one goes by itself.
    found = await repo.recordings_for_tasks(list(owned))
    recordings = {task_id: found.get(task_id) for task_id in owned}
    # Everything the batch decides on is locked before anything is decided,
    # and no file goes before the commit (vts-uz3u).
    await lock_for_archive(
        session, repo, [rec for rec in recordings.values() if rec is not None],
        tasks=[task for task_id, task in owned.items() if recordings[task_id] is None],
    )
    # Without a run deleted while this waited for its lock.
    owned = {task.id: task for task in await repo.get_tasks_for_user(user_id, requested)}
    # As they are under the lock, before the batch moves any of them: a second
    # run of a recording the batch has archived answers `archived` like the
    # first (vts-0pcz).
    statuses = {task_id: TaskStatus(task.status) for task_id, task in owned.items()}
    outcomes: dict[uuid.UUID, ArchiveOutcome] = {}
    # Every run moved, announced once after the commit as the recording route
    # does.
    moved: list[AnnouncedRun] = []
    alone: list[uuid.UUID] = []
    for task_id in requested:
        tid = str(task_id)
        if task_id not in owned:
            results[tid] = "not_found"
            continue
        if not _ts.can_archive(statuses[task_id]):
            results[tid] = f"cannot_archive:{statuses[task_id].value}"
            continue
        recording = recordings[task_id]
        if recording is None:
            task = owned[task_id]
            await repo.set_task_status(task, TaskStatus.archived)
            moved.append(AnnouncedRun.of(task))
            alone.append(task_id)
            results[tid] = "archived"
            continue
        outcome = outcomes.get(recording.id)
        if outcome is None:
            outcome = outcomes[recording.id] = await archive_recording(session, repo, recording)
            moved.extend(outcome.moved)
        if outcome.blocking is not None:
            results[tid] = f"cannot_archive:{outcome.blocking.value}"
        elif outcome.status == "shared":
            results[tid] = "cannot_archive:shared"
        elif outcome.reason is not None:
            results[tid] = f"cannot_archive:{outcome.reason}"
        else:
            results[tid] = "archived"
    await session.commit()
    await strip_archived(
        session, repo,
        recording_ids=[rec_id for rec_id, done in outcomes.items() if done.status == "archived"],
        task_ids=alone,
    )
    await announce_archived(RedisBus(redis, settings), moved)
    return BatchResultOut(results=results)


async def _client_gone(request: Request) -> bool:
    """Resolve once the connection is gone.

    `is_disconnected()` answers immediately, so it is polled rather than
    awaited. One second is a compromise: fast enough that a graceful stop
    is not held up noticeably, slow enough to stay cheap for an idle
    stream that may live for hours.
    """
    while True:
        if await request.is_disconnected():
            return True
        await asyncio.sleep(1.0)


@router.get("/api/events", include_in_schema=False)
async def get_events(
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_settings_dep),
) -> StreamingResponse:
    async def event_generator() -> Any:
        yield f"event: server_version\ndata: {json.dumps({'version': __version__}, ensure_ascii=True)}\n\n"
        # Set by the lifespan on the way out. This stream would otherwise
        # outlive the shutdown and hold uvicorn open (vts-9er).
        # `request.app` rather than a closed-over `app`: this handler now lives
        # in a router, and the flag is still set by the lifespan on the way out
        # (vts-9er) — losing it would let this stream outlive shutdown again.
        shutting_down: asyncio.Event | None = getattr(
            request.app.state, "shutting_down", None
        )
        pubsub = redis.pubsub()
        channel = f"{settings.redis_prefix}events"
        try:
            try:
                await limited(pubsub.subscribe(channel))
            except OUTAGE_ERRORS as exc:
                # The browser connects again when the stream ends, and then
                # re-reads what it may have missed.
                redis_outage.failed(exc)
                return
            redis_outage.answered()
            while True:
                if shutting_down is not None and shutting_down.is_set():
                    # Second line of defence, and the one that gets a word
                    # in: the client reconnects at once instead of waiting
                    # out its own error backoff.
                    yield "event: server_shutdown\ndata: {}\n\n"
                    return

                read = asyncio.ensure_future(
                    pubsub.get_message(ignore_subscribe_messages=True, timeout=30.0)
                )
                waiters: set[asyncio.Future] = {read}
                stop: asyncio.Future | None = None
                if shutting_down is not None:
                    stop = asyncio.ensure_future(shutting_down.wait())
                    waiters.add(stop)
                # Poll for disconnection alongside the read: without it the
                # loop would sit in the 30s pubsub wait and only notice the
                # closed connection afterwards, which is most of what a
                # graceful shutdown is waiting on.
                gone = asyncio.ensure_future(_client_gone(request))
                waiters.add(gone)
                # Race the read against the shutdown rather than polling on
                # a short timeout: the loop keeps waking on its original
                # ~30s cadence, but a shutdown is noticed immediately.
                try:
                    await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                except BaseException:
                    # The client hung up while we were parked here, so the
                    # cancellation lands inside the wait. `read` is an
                    # independent task, not a child of this one: nothing
                    # cancels it on our way out, and it later fails with a
                    # redis ConnectionError that no one retrieves — recurring
                    # log noise plus a leaked future per disconnect
                    # (vts-9tr3). The two below are handled in `finally`
                    # because they are cancelled on every normal pass too.
                    read.cancel()
                    raise
                finally:
                    if stop is not None and not stop.done():
                        stop.cancel()
                    if not gone.done():
                        gone.cancel()

                if gone.done() and not gone.cancelled() and gone.result():
                    # Client (or uvicorn, on its behalf) hung up.
                    read.cancel()
                    with suppress(asyncio.CancelledError):
                        await read
                    return

                if not read.done():
                    # Shutdown won the race: drop the pending read and let
                    # the check at the top of the loop emit the farewell.
                    read.cancel()
                    with suppress(asyncio.CancelledError):
                        await read
                    continue

                message = read.result()
                if not message:
                    yield "event: ping\ndata: {}\n\n"
                    continue
                data = json.loads(message["data"].decode("utf-8"))
                if data.get("user_id") != user.id:
                    continue
                yield f"event: {data.get('event', 'message')}\ndata: {json.dumps(data, ensure_ascii=True)}\n\n"
        finally:
            # Ends the subscription with its connection. Unsubscribing first
            # would connect once more where subscribing has failed.
            await pubsub.close()

    return StreamingResponse(event_generator(), media_type="text/event-stream")
