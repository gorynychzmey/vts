"""Re-processing a recording as a new run (vts-6ybt).

A finished recording is processed again by a new run of the same recording
that starts from a chosen stage. Before the run replaces anything, the
recording's current results are copied into a version; the files of the start
stage and every later one are removed; the steps of the earlier stages are
inserted as completed, so the worker skips them; and the recording follows
the new run.
"""
from __future__ import annotations

import logging
import shutil
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from vts.api._helpers.artifact_store import (
    clear_from_stage,
    recording_label_language,
    restore_held,
    stage_output_files,
)
from vts.api._helpers.base import _find_media_file, _is_path_within
from vts.api.schemas import ReprocessPreview, ReprocessStageOut, stage_dependency_error
from vts.db.models import (
    MatchDecision,
    RecordingState,
    Step,
    StepStatus,
    Task,
    TaskStatus,
    TranscriptChunk,
    utcnow,
)
from vts.db.repo import Repo
from vts.pipeline.types import build_dag_steps
from vts.pipeline.steps.transcription import normalize_language
from vts.services.prompt_registry import ref_key, unknown_prompt_error
from vts.services.recording_versions import VERSIONS_DIR, snapshot_version
from vts.services.reprocess_stages import (
    Stage,
    changed_prompt_refs,
    first_changed_stage,
    selectable_stages,
    stage_of_step,
)
from vts.services.task_progress import selected_prompt_refs

logger = logging.getLogger(__name__)

UNFINISHED_RUN_INDEX = "uq_tasks_one_unfinished_run"
KEPT_STEP_MESSAGE = "kept from the previous version"
_HOLD_PREFIX = ".reprocess-hold-"

_PATH_COLUMNS = ("transcript_path", "summary_path", "redacted_path")

# What a run is made from rather than how: written once when the task is
# created (the multi-file upload's finalize, vts/api/routers/uploads.py) and
# read by the steps as input (extract_audio joins the parts by this list) and
# by the About panel. A new run of the recording processes the same input, so
# these carry over from the base run; the settings come from the request.
RUN_INPUT_KEYS = ("source_files", "source_files_order", "source_files_kind")


class ReprocessRefused(Exception):
    """A reprocess that cannot start. `reason` is the API's `detail`."""

    def __init__(self, status_code: int, reason: str) -> None:
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


class RunInProgress(ReprocessRefused):
    """The recording already has an unfinished run.

    Raised when starting or re-queuing a run hits `uq_tasks_one_unfinished_run`:
    a recording has at most one run that is queued, running, waiting, paused,
    awaiting input or failed, because two would write into the same artifact
    directory.
    """

    def __init__(self) -> None:
        super().__init__(409, "run_in_progress")


def is_unfinished_run_conflict(exc: BaseException) -> bool:
    """Whether `exc` is the database refusing a second unfinished run."""
    return isinstance(exc, IntegrityError) and UNFINISHED_RUN_INDEX in str(exc)


@asynccontextmanager
async def unfinished_run_guard(session: AsyncSession) -> AsyncIterator[None]:
    """Turn the one-unfinished-run violation inside the block into RunInProgress.

    For every path that queues a run: a new one, or an existing one re-queued
    (restart, resume, continue after naming voices) while a newer run of the
    same recording is unfinished. The session is rolled back first, so nothing
    the block changed survives. Any other IntegrityError passes through.
    """
    try:
        yield
    except IntegrityError as exc:
        if not is_unfinished_run_conflict(exc):
            raise
        await session.rollback()
        raise RunInProgress() from exc


def _dependency_error(options: dict) -> str | None:
    delivery = options.get("delivery") if isinstance(options.get("delivery"), list) else []
    return stage_dependency_error(
        transcript=bool(options.get("transcript", True)),
        diarize=bool(options.get("diarize", False)),
        speaker_no_manual_stop=bool(options.get("speaker_no_manual_stop", False)),
        prompts=[ref_key(r["source"], r["id"]) for r in selected_prompt_refs(options)],
        delivery_variants=[d.get("variant") for d in delivery if isinstance(d, dict)],
    )


def _known_language(recording: Any, base_options: dict) -> str | None:
    """The language the recording was transcribed in, if anything still says.

    The recording's own language, the detection marker in its outputs, then
    the detection its base run recorded.
    """
    return recording_label_language(recording) or normalize_language(
        base_options.get("detected_language")
    )


def _language_limit(recording: Any, options: dict, base_options: dict) -> Stage | None:
    """The latest stage a run may start from for want of a language, or None.

    A run that keeps the transcription skips detect_language, which needs the
    language. Without one it would detect again, from segment files merge
    already removed, and fail; so it must start at Transcription at the latest.
    """
    if not bool(options.get("transcript", True)):
        return None
    if normalize_language(options.get("language")):
        return None
    if _known_language(recording, base_options):
        return None
    return Stage.transcription


def preview_reprocess(
    recording: Any, options: dict, base_options: dict | None = None
) -> ReprocessPreview:
    """What "Start from…" offers for `options` against the recording's order.

    `base_options` are the options of the run the recording's results came
    from (`base_run_options`).
    """
    first = first_changed_stage(recording.options, options)
    selectable = set(selectable_stages(first))
    limit = _language_limit(recording, options, base_options or {})
    if limit is not None:
        selectable = {stage for stage in selectable if stage <= limit}
    return ReprocessPreview(
        first_changed=first,
        stages=[ReprocessStageOut(stage=s, selectable=s in selectable) for s in Stage],
        error=_dependency_error(options),
    )


async def base_run_options(repo: Repo, recording: Any) -> dict:
    """The options of the run the recording's results came from: its source
    run, else its latest. Empty when no run is left."""
    run = None
    if recording.source_task_id is not None:
        run = await repo.session.get(Task, recording.source_task_id)
    if run is None:
        run = await repo.latest_task_for_recording(recording.user_id, recording.id)
    options = run.options if run is not None else None
    return dict(options) if isinstance(options, dict) else {}


def _prompts_to_compute(
    recording: Any, options: dict, start_stage: Stage, first: Stage | None
) -> tuple[set[str], set[str]]:
    """`(to_clear, removed)` prompt refs for a run from `start_stage`.

    From Prompts after a prompt change, only the added prompts are computed.
    From Prompts without one ("Start from: Prompts" to redo the results), every
    selected prompt is. A removed prompt's result is cleared either way: it is
    kept in the version.
    """
    to_compute, removed = changed_prompt_refs(recording.options, options)
    if start_stage == Stage.prompts and first != Stage.prompts:
        to_compute = {ref_key(r["source"], r["id"]) for r in selected_prompt_refs(options)}
    return to_compute | removed, removed


def _keeps_result(
    entry: dict, root: Path, cleared: set[str], start_stage: Stage,
    to_clear: set[str], removed: set[str],
) -> bool:
    """Whether a prompt-result entry outlives the start of a run.

    Gone: entries whose file is cleared, removed prompts, and entries with no
    file (a failed or pending result) of a prompt the run computes again.
    """
    ref = ref_key(str(entry.get("source")), str(entry.get("id")))
    if ref in removed or _relpath(root, entry.get("path")) in cleared:
        return False
    if not entry.get("path") and (start_stage < Stage.prompts or ref in to_clear):
        return False
    return True


def _relpath(root: Path, raw: str | None) -> str | None:
    if not raw:
        return None
    path = Path(raw)
    if not _is_path_within(root.resolve(), path):
        return None
    return path.resolve().relative_to(root.resolve()).as_posix()


def _run_options(
    recording: Any, options: dict, base_options: dict, start_stage: Stage, resend: bool
) -> dict:
    run_options = {**options, "start_stage": start_stage.value, "resend": bool(resend)}
    for key in RUN_INPUT_KEYS:
        if key in base_options:
            run_options[key] = base_options[key]
    run_options.pop("detected_language", None)
    run_options.pop("detected_language_confidence", None)
    if start_stage > Stage.transcription:
        # detect_language is kept, and its `already_done` reads this: without
        # it the step would detect again, from segment files merge removed.
        language = _known_language(recording, base_options)
        if language:
            run_options["detected_language"] = language
    return run_options


async def start_reprocess(
    session: AsyncSession,
    bus: Any,
    *,
    user_id: uuid.UUID,
    recording_id: uuid.UUID,
    options: dict,
    start_stage: Stage,
    resend: bool,
) -> Task:
    """Start a new run of a finished recording from `start_stage`.

    `options` are the run's settings as they will be stored (delivery already
    validated). Raises ReprocessRefused: 404 for another user's recording, 409
    `archived` / `no_media`, 422 for a broken stage dependency or a start
    after the first changed stage, and RunInProgress (409) while the recording
    has an unfinished run.

    Order: the run row goes in first, so the unique index decides between two
    concurrent starts before anything is copied. Then the version, every
    database write, and only then the files are cleared, right before the
    commit. A failure after the snapshot rolls back, copies any cleared file
    back from the version and removes the version.
    """
    repo = Repo(session)
    recording = await repo.get_recording_for_user(user_id, recording_id)
    if recording is None:
        raise ReprocessRefused(404, "Recording not found")
    if recording.archived_at is not None:
        raise ReprocessRefused(409, "archived")
    if _find_media_file(recording.artifact_dir) is None:
        raise ReprocessRefused(409, "no_media")
    error = _dependency_error(options)
    if error is not None:
        raise ReprocessRefused(422, error)
    first = first_changed_stage(recording.options, options)
    if first is not None and start_stage > first:
        raise ReprocessRefused(422, "stage_after_change")
    unknown = await unknown_prompt_error(repo, user_id, selected_prompt_refs(options))
    if unknown is not None:
        raise ReprocessRefused(422, unknown)
    base_options = await base_run_options(repo, recording)
    limit = _language_limit(recording, options, base_options)
    if limit is not None and start_stage > limit:
        raise ReprocessRefused(422, "language_unknown")
    to_clear, removed_prompts = _prompts_to_compute(recording, options, start_stage, first)
    run_options = _run_options(recording, options, base_options, start_stage, resend)

    async with unfinished_run_guard(session):
        run = await repo.create_task_for_recording(recording, run_options, user_id=user_id)

    root = Path(recording.artifact_dir)
    # Cleared files wait here until the commit: a failure moves them back
    # while this transaction still holds the run's row, so no second start
    # can see the directory half-cleared.
    hold = root / f"{_HOLD_PREFIX}{run.id}"
    version_dir: Path | None = None
    try:
        version_id = await snapshot_version(
            session, recording, reason="reprocess",
            include_asr=start_stage <= Stage.transcription,
        )
        version_dir = root / VERSIONS_DIR / version_id
        run.options = {**run_options, "base_version": version_id}

        planned = stage_output_files(root, start_stage, prompts_to_compute=to_clear)
        cleared = set(planned)
        for column in _PATH_COLUMNS:
            if _relpath(root, getattr(recording, column)) in cleared:
                setattr(recording, column, None)
        recording.prompt_results = [
            dict(entry) for entry in (recording.prompt_results or [])
            if isinstance(entry, dict)
            and _keeps_result(entry, root, cleared, start_stage, to_clear, removed_prompts)
        ]
        if start_stage <= Stage.transcription:
            await repo.clear_asr_for_recording(recording.id)
        if start_stage <= Stage.diarization:
            # The bindings are in the version; matching makes new ones.
            await session.execute(
                delete(MatchDecision).where(MatchDecision.recording_id == recording.id)
            )
        if "outputs/transcript.json" in cleared:
            # Search must not answer from a transcript the page no longer shows.
            await session.execute(
                delete(TranscriptChunk).where(TranscriptChunk.recording_id == recording.id)
            )
        now = utcnow()
        for name in build_dag_steps(run.options):
            if stage_of_step(name) < start_stage:
                session.add(Step(
                    task_id=run.id, name=name, status=StepStatus.completed,
                    message=KEPT_STEP_MESSAGE, finished_at=now,
                ))
        recording.source_task_id = run.id
        recording.state = RecordingState.processing
        await session.flush()

        clear_from_stage(root, start_stage, prompts_to_compute=to_clear, hold=hold)
        await session.commit()
    except BaseException:
        restore_held(root, hold)
        await session.rollback()
        if version_dir is not None:
            shutil.rmtree(version_dir, ignore_errors=True)
        raise
    # Committed: the held files are in the version or derived from the source.
    shutil.rmtree(hold, ignore_errors=True)

    await bus.notify_queued()
    await bus.publish_event(
        user_id=str(recording.user_id),
        task_id=str(run.id),
        event="task_status",
        data={"status": TaskStatus.queued.value},
    )
    return run
