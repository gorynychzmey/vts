"""Re-processing a recording as a new run (vts-6ybt).

A finished recording is processed again by a new run of the same recording
that starts from a chosen stage. Before the run replaces anything, the
recording's current results are copied into a version; the files of the start
stage and every later one are removed; the steps of the earlier stages are
inserted as completed, so the worker skips them; and the recording follows
the new run.
"""
from __future__ import annotations

import asyncio
import copy
import functools
import hashlib
import json
import logging
import shutil
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

from sqlalchemy import delete, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from vts.api._helpers.artifact_store import (
    clear_from_stage,
    recording_label_language,
    stage_output_files,
    stage_version_files,
)
from vts.api._helpers.base import _find_media_file, _is_path_within
from vts.api.schemas import ReprocessPreview, ReprocessStageOut, StageRefusal, stage_dependency_refusal
from vts.db.models import (
    Recording,
    AsrSegment,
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
from vts.pipeline.steps.base import run_in_thread
from vts.pipeline.steps.transcription import normalize_language
from vts.services.prompt_registry import ref_key, unknown_prompt_error
from vts.services.delivery_submit import DeliveryValidationError, validate_delivery_refs
from vts.services.recording_meta import ORDER_OPTION_KEYS, RUN_INPUT_KEYS
from vts.services.recording_state import EDIT_ID_KEY, is_parked_rerun_options, is_rerun_options
from vts.services.redis_bus import AnnouncedRun, announce_status, task_status_data
from vts.services import task_status
from vts.services.recording_versions import (
    PATH_COLUMNS,
    VERSION_LOST,
    VERSIONS_DIR,
    annotate_version,
    is_gone,
    is_unpublished_version_dir,
    is_version_dir,
    publish_version_dir,
    pending_version_dir,
    publish_version,
    restore_version,
    restore_version_files,
    settle_version,
    settle_version_dir,
    snapshot_version,
    version_manifest,
    version_number,
)
from vts.services.speaker_registry import AUTOMATIC_OUTCOMES
from vts.services.reprocess_stages import (
    Stage,
    changed_prompt_refs,
    diarizes,
    first_changed_stage,
    selectable_stages,
    stage_of_step,
)
from vts.services.task_progress import selected_prompt_refs
from vts.services.voice_names_undo import settle_transcript, undo_copies

logger = logging.getLogger(__name__)

UNFINISHED_RUN_INDEX = "uq_tasks_one_unfinished_run"
KEPT_STEP_MESSAGE = "kept from the previous version"

# Statuses in which a WorkerPool coroutine is actually holding the run, i.e. the
# run is in `WorkerPool._active` and `reap` will eventually see it. Whatever
# must not touch a run's files under a step still writing them waits for the
# worker in these.
#
# `waiting` belongs here because it is a *running* run that lost its GPU slot
# (running->waiting->running, see pipeline/context.py mark_waiting): the
# coroutine is alive and still writing artefacts, so it races exactly like
# `running` does.
#
# `paused` deliberately does NOT belong here. A paused run has been removed
# from `_active`, so nothing would ever reap it; a paused run is held only
# while its pause is still pending (see `holds_edit_for_worker`).
WORKER_HELD_STATUSES = (TaskStatus.running, TaskStatus.waiting)


class ReprocessRefused(Exception):
    """A reprocess that cannot start. `reason` is the API's `detail`: a code,
    or a sentence shared with POST /api/tasks, which then has its own `code`."""

    def __init__(self, status_code: int, reason: str, *, code: str | None = None) -> None:
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason
        self.code = code


class UnknownPrompt(ReprocessRefused):
    """The settings name a prompt the user cannot run. The API's `detail` is
    the code `unknown_prompt`, which the dialog translates; `text` names the
    prompt, for the MCP tools."""

    def __init__(self, text: str) -> None:
        super().__init__(422, "unknown_prompt")
        self.text = text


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
    (resume, retry, continue after naming voices) while a newer run of the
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


def _dependency_refusal(options: dict) -> StageRefusal | None:
    delivery = options.get("delivery") if isinstance(options.get("delivery"), list) else []
    return stage_dependency_refusal(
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


def _media_gone(recording: Any) -> bool:
    return _find_media_file(recording.artifact_dir) is None


def _has_saved_text(recording: Any) -> bool:
    """Whether a run may start after the stages that need media: everything
    they make is on disk, so the worker skips their steps."""
    outputs = Path(recording.artifact_dir or "") / "outputs"
    needed = ["transcript.json", "transcript.txt"]
    if diarizes(recording.options):
        needed.append("diarization.json")
    return bool(recording.artifact_dir) and all((outputs / name).is_file() for name in needed)


def _first_stage_from_text(recording: Any, order: Any) -> Stage:
    """The first stage that needs no media. Matching reads the voice prints
    diarization kept; a run that has none would only drop the automatic
    bindings, and nothing could match them again."""
    prints = Path(recording.artifact_dir or "") / "outputs" / "diarization.json"
    return Stage.speaker_matching if diarizes(order) and prints.is_file() else Stage.clean_text


def _text_limit(recording: Any, run: Task | None = None) -> Stage | None:
    """The earliest stage of a new run, or of an edit of `run`, when the media
    is gone; None while there is media.

    An edit is limited once there is a transcript to lose. Before that a first
    run without media has only not downloaded it yet."""
    if not _media_gone(recording):
        return None
    if run is None:
        return _first_stage_from_text(recording, recording.options)
    transcript = Path(recording.artifact_dir or "") / "outputs" / "transcript.json"
    if not (run.options or {}).get("start_stage") and not transcript.is_file():
        return None
    return _first_stage_from_text(recording, run.options)


def _check_text_limit(limit: Stage | None, first: Stage | None, start_stage: Stage) -> None:
    """Refuse what needs the media of a recording that has none left."""
    if limit is not None and min(first or start_stage, start_stage) < limit:
        raise ReprocessRefused(422, "needs_media")


def preview_reprocess(
    recording: Any, options: dict, base_options: dict | None = None,
    order_options: dict | None = None, *, in_place: bool | None = None,
    text_limit: Stage | None = None,
) -> ReprocessPreview:
    """What "Start from…" offers for `options` against the recording's order,
    or against `order_options` when given.

    `in_place` marks an edit of an unfinished run (`order_options` are then
    the run's own options); by default, any `order_options` mean one.
    `base_options` are the options of the run the recording's results came
    from (`base_run_options`). With `text_limit` (`_text_limit`) the
    media is gone, and only that stage and the later ones are offered.
    """
    if in_place is None:
        in_place = order_options is not None
    order = order_options if order_options is not None else recording.options
    first = first_changed_stage(order, options)
    selectable = set(selectable_stages(first))
    # An edit in place keeps the run's own detection, or still runs it: no
    # stage is out of reach for want of a language (`check_edit` agrees).
    limit = (
        _language_limit(recording, options, base_options or {})
        if not in_place else None
    )
    if limit is not None:
        selectable = {stage for stage in selectable if stage <= limit}
    if text_limit is not None:
        selectable = {s for s in selectable if s >= text_limit}
        if not in_place and not _has_saved_text(recording):
            selectable = set()
    refusal = _dependency_refusal(options)
    return ReprocessPreview(
        first_changed=first,
        stages=[ReprocessStageOut(stage=s, selectable=s in selectable) for s in Stage],
        media_gone=text_limit is not None,
        error=refusal.text if refusal is not None else None,
        error_code=refusal.code if refusal is not None else None,
    )


async def preview_new_run(
    repo: Repo, recording: Any, user_id: uuid.UUID, options: dict,
) -> ReprocessPreview:
    """What a new run with `options` (`prepare_options`) may start from,
    compared with the recording's order as `check_start` compares them. The
    dialog and the MCP dry run show this same answer."""
    return preview_reprocess(
        recording, await comparable_order(repo, user_id, options),
        await base_run_options(repo, recording),
        order_options=await comparable_order(repo, user_id, recording.options),
        in_place=False, text_limit=_text_limit(recording),
    )


async def preview_for_dialog(
    repo: Repo, recording: Any, user_id: uuid.UUID, options: dict, *,
    run: Task | None, lock_token: uuid.UUID | None,
) -> ReprocessPreview:
    """The reprocess dialog's preview: what "Start from…" offers, and in
    `error` the first refusal a start with these settings would meet, as the
    start's own code (`archived`, `no_media`, `needs_media`, `unknown_prompt`,
    `lock_required`, `lock_lost`, `being_deleted`, `not_editable`, or a
    broken setting dependency as POST /api/tasks words it, whose code is in
    `error_code`).

    `run` is the recording's unfinished run, which the dialog edits in place
    (compared with the options it will have, `expected_options`); without one
    the dialog starts a new run.
    `options` are aligned with the order already (`align_options`). Checked
    as a start from the first stage would be (without media, the first one
    that works from the text), so no stage limit refuses; the stages a limit
    keeps out are shown unselectable instead. A
    pending pause (409 `pausing`) is not reported: it lifts on its own,
    within seconds, and the preview is not asked again until the form
    changes.
    """
    refusal: str | None = None
    code: str | None = None
    if run is None:
        preview = await preview_new_run(repo, recording, user_id, options)
        if lock_token is not None:
            # The dialog thought it was editing a run that has finished.
            refusal = "not_editable"
        else:
            earliest = _text_limit(recording) or Stage.download
            try:
                await check_start(repo, recording, user_id, options, earliest)
            except ReprocessRefused as exc:
                refusal, code = exc.reason, exc.code
    else:
        from vts.services import edit_lock

        preview = preview_reprocess(
            recording, await comparable_order(repo, user_id, options),
            order_options=await comparable_order(repo, user_id, expected_options(run)),
            in_place=True, text_limit=_text_limit(recording, run),
        )
        if lock_token is None:
            refusal = "lock_required"
        elif is_being_deleted(run):
            refusal = "being_deleted"
        elif run.status not in edit_lock.EDITABLE_STATUSES:
            refusal = "not_editable"
        elif run.edit_lock_token is None or run.edit_lock_token != lock_token:
            refusal = "lock_lost"
        else:
            earliest = _text_limit(recording, run) or Stage.download
            try:
                await check_edit(
                    repo, recording, run, user_id, options, earliest,
                    base=expected_options(run),
                )
            except ReprocessRefused as exc:
                refusal, code = exc.reason, exc.code
    if refusal is None:
        return preview
    return preview.model_copy(update={"error": refusal, "error_code": code})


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


async def _delivery_target_exists(repo: Repo, user_id: uuid.UUID, ref: Any) -> bool:
    try:
        target_id = uuid.UUID(str(ref))
    except ValueError:
        return False
    return await repo.get_delivery_target(user_id, target_id) is not None


async def comparable_order(repo: Repo, user_id: uuid.UUID, order: Any) -> Any:
    """`order` as the dialog can show it, for judging what changed; applied
    to both sides of a comparison.

    Refs to prompts and delivery targets that no longer exist are left out:
    the dialog cannot show them, so their absence from its settings is not a
    change. The vendor prompt's two refs (see `align_options`) read as one.
    A missing order stays missing (it reads as the defaults)."""
    if not isinstance(order, dict):
        return order
    out = dict(order)
    vendor = await repo.vendor_prompt_id(user_id)
    vendor_key = ref_key("user", str(vendor)) if vendor is not None else None
    refs = selected_prompt_refs(order)
    kept: list[dict] = []
    for ref in refs:
        if await unknown_prompt_error(repo, user_id, [ref]) is not None:
            continue
        if ref_key(ref["source"], ref["id"]) == vendor_key:
            ref = {"source": "system", "id": "summary"}
        if ref not in kept:
            kept.append(ref)
    if kept != refs:
        out["prompts"] = kept
    delivery = order.get("delivery")
    if isinstance(delivery, list):
        out["delivery"] = [
            entry for entry in delivery
            if isinstance(entry, dict)
            and await _delivery_target_exists(repo, user_id, entry.get("deliver_to"))
        ]
    return out


_HISTORICAL_SUMMARY = ref_key("system", "summary")


async def align_options(repo: Repo, user_id: uuid.UUID, order: Any, options: dict) -> dict:
    """`options` spelt the way `order` spells the same things.

    The vendor prompt has two refs: the historical {system, summary} (every
    preset, older orders, the legacy default) and its row's own uuid with
    `is_system` (what the form ticks). Both run the same prompt, but the step
    and the stored result are keyed by the ref, so a run must name it as the
    order it continues does. A delivery entry without a variant keeps the
    variant the order gave that target (the form shows targets only).
    Returns a new dict; `options` is not changed.
    """
    out = dict(options)
    vendor = await repo.vendor_prompt_id(user_id)
    prompts = options.get("prompts")
    if vendor is not None and isinstance(prompts, list):
        row = ref_key("user", str(vendor))
        named = _prompt_keys(order)
        swap: dict[str, dict] = {}
        if _HISTORICAL_SUMMARY in named and row not in named:
            swap[row] = {"source": "system", "id": "summary"}
        elif row in named and _HISTORICAL_SUMMARY not in named:
            swap[_HISTORICAL_SUMMARY] = {"source": "user", "id": str(vendor)}
        aligned: list[dict] = []
        for ref in prompts:
            if not isinstance(ref, dict):
                aligned.append(ref)
                continue
            ref = dict(swap.get(ref_key(str(ref.get("source")), str(ref.get("id"))), ref))
            if ref not in aligned:
                aligned.append(ref)
        out["prompts"] = aligned
    delivery = options.get("delivery")
    order_delivery = order.get("delivery") if isinstance(order, dict) else None
    if isinstance(delivery, list) and isinstance(order_delivery, list):
        variants = {
            str(entry.get("deliver_to")): entry["variant"]
            for entry in order_delivery
            if isinstance(entry, dict) and entry.get("variant")
        }
        out["delivery"] = [
            {**entry, "variant": variants[str(entry.get("deliver_to"))]}
            if isinstance(entry, dict) and not entry.get("variant")
            and str(entry.get("deliver_to")) in variants
            else entry
            for entry in delivery
        ]
    return out


@dataclass(frozen=True)
class PreparedOptions:
    """Requested settings, ready for a preview or a start (`prepare_options`)."""

    options: dict
    # Inherited delivery targets that no longer exist, left out of `options`.
    dropped_delivery: list[str]
    # Why the delivery given cannot be honoured; the start refuses with it.
    delivery_error: str | None = None
    delivery_error_code: str | None = None


async def prepare_options(
    repo: Repo, user_id: uuid.UUID, recording: Any, requested: dict, *,
    run: Task | None = None, inherited_delivery: bool = False,
) -> PreparedOptions:
    """The one way from requested settings (`TaskOptionsIn`, dumped) to the
    options a reprocess is previewed and started with; for the web API and MCP.

    Delivery is validated as POST /api/tasks validates it. With
    `inherited_delivery` the caller did not ask for it: it is the recording's
    own, so the targets that no longer exist are dropped and named rather
    than refused, and one whose adapter is not loaded right now stays (its
    delivery parks in `waiting_adapter` until the plugin is back). Then the
    settings are spelt as the order they continue spells them
    (`align_options`): the options the unfinished `run` will have
    (`expected_options`) when it is edited in place, else the recording's.
    """
    options = dict(requested)
    dropped: list[str] = []
    error: str | None = None
    code: str | None = None
    if inherited_delivery:
        kept: list[dict] = []
        for entry in options.get("delivery") or []:
            if not await _delivery_target_exists(repo, user_id, entry.get("deliver_to")):
                dropped.append(str(entry.get("deliver_to")))
                continue
            kept_entry = {"deliver_to": str(uuid.UUID(str(entry["deliver_to"])))}
            if entry.get("variant"):
                kept_entry["variant"] = str(entry["variant"])
            kept.append(kept_entry)
        options["delivery"] = kept
    else:
        try:
            options["delivery"] = await validate_delivery_refs(
                repo, user_id, options.get("delivery")
            )
        except DeliveryValidationError as exc:
            error, code = str(exc), exc.code
    order = expected_options(run) if run is not None else recording.options
    return PreparedOptions(
        options=await align_options(repo, user_id, order, options),
        dropped_delivery=dropped, delivery_error=error, delivery_error_code=code,
    )


def _prompt_keys(options: Any) -> set[str]:
    refs = selected_prompt_refs(options if isinstance(options, dict) else {})
    return {ref_key(ref["source"], ref["id"]) for ref in refs}


def _prompts_to_compute(
    order_options: Any, options: dict, start_stage: Stage, first: Stage | None,
    gone: set[str] = frozenset(),
) -> tuple[set[str], set[str]]:
    """`(to_clear, removed)` prompt refs for a run from `start_stage`, the
    settings compared with `order_options` (the recording's order for a new
    run, the run's own options for an edit in place).

    From Prompts after a prompt change, only the added prompts are computed.
    From Prompts without one ("Start from: Prompts" to redo the results), every
    selected prompt is. A removed prompt's result is cleared either way: it is
    kept in the version. "Removed" means removed in the dialog: a prompt
    deleted from the library (`gone`, `_gone_prompts`) is neither computed
    nor removed, and its result stays (Ruling Q).
    """
    to_compute, removed = changed_prompt_refs(order_options, options)
    if start_stage == Stage.prompts and first != Stage.prompts:
        to_compute = {ref_key(r["source"], r["id"]) for r in selected_prompt_refs(options)}
    removed = removed - gone
    return (to_compute | removed) - gone, removed


def _stage_spec(start_stage: Stage, to_clear: set[str], keep: set[str]) -> dict:
    """A version's `stage`: which files a run from `start_stage` replaces."""
    spec: dict = {"start_stage": start_stage.value, "prompts": sorted(to_clear)}
    if keep:
        spec["keep_prompts"] = sorted(keep)
    return spec


async def _gone_prompts(repo: Repo, user_id: uuid.UUID, recording: Any, order: Any) -> set[str]:
    """The prompts, as "source:id", that the order or the recording's results
    name and the user's library no longer has (deleted since). Their results
    outlive a rerun: nothing could compute them again (Ruling Q)."""
    refs = list(selected_prompt_refs(order if isinstance(order, dict) else {}))
    refs += [
        {"source": str(entry.get("source")), "id": str(entry.get("id"))}
        for entry in (recording.prompt_results or []) if isinstance(entry, dict)
    ]
    gone: set[str] = set()
    for ref in refs:
        key = ref_key(ref["source"], ref["id"])
        if key not in gone and await unknown_prompt_error(repo, user_id, [ref]) is not None:
            gone.add(key)
    return gone


def _keeps_result(
    entry: dict, root: Path, cleared: set[str], start_stage: Stage,
    to_clear: set[str], removed: set[str], keep: set[str] = frozenset(),
) -> bool:
    """Whether a prompt-result entry outlives the start of a run.

    Kept always: the results of prompts in `keep` (deleted from the library,
    Ruling Q). Gone: entries whose file is cleared, removed prompts, and
    entries with no file (a failed or pending result) of a prompt the run
    computes again.
    """
    ref = ref_key(str(entry.get("source")), str(entry.get("id")))
    if ref in keep:
        return True
    if ref in removed or _relpath(root, entry.get("path")) in cleared:
        return False
    if not entry.get("path") and (start_stage < Stage.prompts or ref in to_clear):
        return False
    return True


def _move_back(root: Path, version_dir: Path, relpaths: list[str]) -> bool:
    """Move the files a failed start already moved into its version back.

    Idempotent. Returns whether every one of them is back in place."""
    for rel in relpaths:
        source = version_dir / rel
        target = root / rel
        if source.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            source.rename(target)
    return all(not (version_dir / rel).exists() for rel in relpaths)


def _undo_start(root: Path, version_dirs: list[Path], planned: list[str]) -> None:
    """A start failed before its commit: move the cleared files back from its
    version (built or published) and remove the version, only when every
    file is back; otherwise keep it, so nothing is lost, and say so."""
    for directory in version_dirs:
        if not directory.is_dir():
            continue
        if _move_back(root, directory, planned):
            shutil.rmtree(directory, ignore_errors=True)
        else:
            logger.error(
                "a failed reprocess start could not move every file back from %s; "
                "the version is kept", directory,
            )


async def _settle_uncertain_start(
    session: AsyncSession, recording_id: uuid.UUID, root: Path, version_dir: Path,
) -> None:
    """A start's commit raised: keep its version when the run committed,
    undo the start when it did not, as `recover_interrupted_starts` would.
    Best-effort: when the database cannot answer now, the version is left
    pending for the start-up sweep, which decides the same way."""
    try:
        await session.rollback()
        await _recover_interrupted_start(session, recording_id, root, version_dir)
        await session.commit()
    except Exception:  # noqa: BLE001 - the sweep finishes it
        logger.exception(
            "could not tell whether the start of %s committed; %s is left to the "
            "start-up sweep", recording_id, version_dir.name,
        )
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001 - logged above
            pass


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
    # The same input as before, key by key: the base run's, else the copy the
    # recording keeps (no run left, or a run that predates the key).
    kept = recording.options if isinstance(recording.options, dict) else {}
    for key in RUN_INPUT_KEYS:
        if key in base_options:
            run_options[key] = base_options[key]
        elif key in kept:
            run_options[key] = kept[key]
    run_options.pop("detected_language", None)
    run_options.pop("detected_language_confidence", None)
    if start_stage > Stage.transcription:
        # detect_language is kept, and its `already_done` reads this: without
        # it the step would detect again, from segment files merge removed.
        language = _known_language(recording, base_options)
        if language:
            run_options["detected_language"] = language
    return run_options


def _cleared_bindings(recording_id: uuid.UUID, start_stage: Stage) -> tuple | None:
    """Which speaker bindings a start clears, as conditions; None for none.

    Diarization makes new voices, so every binding goes. Speaker matching
    keeps the voices: what the user decided about them stays, and what the
    pipeline decided goes, so matching decides again (a person added to the
    registry since is recognised)."""
    if start_stage > Stage.speaker_matching:
        return None
    of_recording = MatchDecision.recording_id == recording_id
    if start_stage <= Stage.diarization:
        return (of_recording,)
    return (of_recording, MatchDecision.outcome.in_(AUTOMATIC_OUTCOMES))


async def clear_results_from_stage(
    session: AsyncSession, recording: Any, start_stage: Stage, *, planned: list[str],
    to_clear: set[str], removed: set[str], hold: Path | None = None,
    keep: set[str] = frozenset(),
) -> None:
    """Clear what a run from `start_stage` computes again: rows, then files.

    The one clearing for a new run (`start_reprocess`) and an edit in place
    (`apply_edit`). `planned` are the files to clear, as `stage_output_files`
    listed them when the caller versioned them; `to_clear` / `removed` are
    the prompt refs from `_prompts_to_compute`. The rows: path columns of
    cleared files, prompt-result entries that do not outlive the start, the
    ASR segments from Transcription, the speaker bindings from Diarization
    (`_cleared_bindings`: from Speaker matching only the automatic ones),
    the search chunks of a cleared transcript. Every row write is flushed
    before a file is touched, so a refused write leaves the files alone.
    With `hold`, the files are moved there rather than deleted. The caller
    has versioned all of it first, and commits.
    """
    root = Path(recording.artifact_dir)
    cleared = set(planned)
    for column in PATH_COLUMNS:
        if _relpath(root, getattr(recording, column)) in cleared:
            setattr(recording, column, None)
    recording.prompt_results = [
        dict(entry) for entry in (recording.prompt_results or [])
        if isinstance(entry, dict)
        and _keeps_result(entry, root, cleared, start_stage, to_clear, removed, keep)
    ]
    if start_stage <= Stage.transcription:
        await Repo(session).clear_asr_for_recording(recording.id)
    bindings = _cleared_bindings(recording.id, start_stage)
    if bindings is not None:
        # They are in the version; matching makes new ones.
        await session.execute(delete(MatchDecision).where(*bindings))
    if "outputs/transcript.json" in cleared:
        # Search must not answer from a transcript the page no longer shows.
        await session.execute(
            delete(TranscriptChunk).where(TranscriptChunk.recording_id == recording.id)
        )
    await session.flush()
    clear_from_stage(
        root, start_stage, prompts_to_compute=to_clear, hold=hold, planned=planned,
        keep_prompts=keep,
    )


def check_recording_state(recording: Any) -> None:
    """Refuse a recording that cannot be reprocessed whatever the settings:
    archived, or without media and without the text to work from."""
    if recording.archived_at is not None:
        raise ReprocessRefused(409, "archived")
    if _media_gone(recording) and not _has_saved_text(recording):
        raise ReprocessRefused(409, "no_media")


async def check_start(
    repo: Repo, recording: Any, user_id: uuid.UUID, options: dict, start_stage: Stage,
) -> tuple[Stage | None, dict]:
    """Every refusal a start can meet before it writes anything, in the order
    `start_reprocess` applies them. Returns `(first_changed, base_options)`.

    A dry run calls this too, so it refuses exactly what a start would. The
    unfinished-run refusal is not here: the database index decides that one.
    """
    check_recording_state(recording)
    broken = _dependency_refusal(options)
    if broken is not None:
        raise ReprocessRefused(422, broken.text, code=broken.code)
    first = first_changed_stage(
        await comparable_order(repo, user_id, recording.options),
        await comparable_order(repo, user_id, options),
    )
    text_limit = _text_limit(recording)
    _check_text_limit(text_limit, first, start_stage)
    if first is not None and start_stage > first:
        raise ReprocessRefused(422, "stage_after_change")
    unknown = await unknown_prompt_error(repo, user_id, selected_prompt_refs(options))
    if unknown is not None:
        raise UnknownPrompt(unknown)
    base_options = await base_run_options(repo, recording)
    limit = _language_limit(recording, options, base_options)
    if limit is not None and start_stage > limit:
        # The language could only come from the media.
        if text_limit is not None:
            raise ReprocessRefused(409, "no_media")
        raise ReprocessRefused(422, "language_unknown")
    return first, base_options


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

    `options` are the run's settings as they will be stored
    (`prepare_options`). Raises ReprocessRefused: 404 for another user's recording, 409
    `archived` / `no_media`, 422 for a broken stage dependency, a start
    after the first changed stage or one that needs media that is gone, and RunInProgress (409) while the recording
    has an unfinished run.

    Order: the run row goes in first, so the unique index decides between two
    concurrent starts before anything is copied. Then the version, every
    database write, and only then the files are cleared, right before the
    commit. A failure after the snapshot rolls back, copies any cleared file
    back from the version and removes the version. A commit that raises may
    have committed: then the run's existence decides (`_settle_uncertain_start`).
    """
    repo = Repo(session)
    recording = await repo.get_recording_for_user(user_id, recording_id)
    if recording is None:
        raise ReprocessRefused(404, "Recording not found")
    first, base_options = await check_start(repo, recording, user_id, options, start_stage)
    gone = await _gone_prompts(repo, user_id, recording, recording.options)
    to_clear, removed_prompts = _prompts_to_compute(
        recording.options, options, start_stage, first, gone,
    )
    run_options = _run_options(recording, options, base_options, start_stage, resend)

    # The run goes in before the recording's row is locked: the insert may
    # wait on the one-unfinished-run index behind a worker that has written
    # its run's status and is about to write the recording. Holding the
    # recording while waiting would deadlock with it; this way the index
    # decides first (409 when the other run stays unfinished).
    async with unfinished_run_guard(session):
        run = await repo.create_task_for_recording(recording, run_options, user_id=user_id)
    # The recording's row is held from here to the commit, from before the
    # version directory exists: the start-up recovery
    # (`recover_interrupted_starts`) skips a recording whose start is in
    # flight, rather than mistake its moved files for a crash's.
    # Read afresh with the lock: an archive that committed while this start
    # waited (behind it, on the insert's key lock) is seen below.
    await repo.lock_recording(recording.id)

    root = Path(recording.artifact_dir)
    # The files the run clears are moved into its base version rather than
    # copied: no second copy of the media. They are moved into the version
    # while it is still being built, and the version is published after:
    # a published version always holds every file its manifest lists. A
    # failure before the commit moves them back while this transaction still
    # holds the run's and the recording's rows, so no second start can see
    # the directory half-cleared. A crash leaves the manifest's `run_id` and
    # `moved_in` for the start-up recovery.
    planned = stage_output_files(
        root, start_stage, prompts_to_compute=to_clear, keep_prompts=gone,
    )
    version_dirs: list[Path] = []
    committing = False
    try:
        # Checked again on the locked row, inside the try so the run goes.
        check_recording_state(recording)
        _check_text_limit(_text_limit(recording), first, start_stage)
        try:
            # The version must hold the recording's own transcript.
            await settle_transcript(session, recording.artifact_dir)
        except (OSError, ValueError) as exc:
            raise FilesUnsettled() from exc
        version_id = await snapshot_version(
            session, recording, reason="reprocess",
            include_asr=start_stage <= Stage.transcription,
            stage_spec=_stage_spec(start_stage, to_clear, gone),
            moved_in=frozenset(planned), run_id=run.id, publish=False,
        )
        pending = pending_version_dir(recording, version_id)
        version_dirs = [pending, root / VERSIONS_DIR / version_id]
        run.options = {**run_options, "base_version": version_id}

        now = utcnow()
        for name in build_dag_steps(run.options):
            if stage_of_step(name) < start_stage:
                session.add(Step(
                    task_id=run.id, name=name, status=StepStatus.completed,
                    message=KEPT_STEP_MESSAGE, finished_at=now,
                ))
        recording.source_task_id = run.id
        recording.state = RecordingState.processing
        await clear_results_from_stage(
            session, recording, start_stage, planned=planned, to_clear=to_clear,
            removed=removed_prompts, hold=pending, keep=gone,
        )
        publish_version(recording, version_id)
        committing = True
        await session.commit()
    except BaseException:
        if committing:
            # The commit itself raised: the server may have committed it
            # all the same, and then the version holds the only copy of what
            # the run replaced (its ASR rows and bindings are nowhere else).
            # Whether the run exists decides, as the start-up sweep does.
            await _settle_uncertain_start(session, recording.id, root, version_dirs[-1])
            raise
        _undo_start(root, version_dirs, planned)
        await session.rollback()
        raise
    # Committed: the moved files are the version's for good.
    try:
        await run_in_thread(settle_version, _dir_only(recording), version_id)
    except OSError:
        logger.warning("could not settle version %s of %s", version_id, recording.id, exc_info=True)

    await bus.notify_queued()
    await bus.publish_event(
        user_id=str(recording.user_id),
        task_id=str(run.id),
        event="task_status",
        data=task_status_data(TaskStatus.queued.value, recording.id),
    )
    return run


# --- the end of a rerun ------------------------------------------------------
#
# A rerun carries these markers in its options:
#
# - `base_version`: the version holding the recording as it was before the run
#   (set by `start_reprocess`). Its manifest's `stage` names the run's start,
#   so every later version of the run holds the same set of files;
# - `partial_version`: the version holding what the run had computed when it
#   failed. Set by `on_rerun_failed`, consumed (removed) by `on_rerun_retry`;
# - `base_restored`: the recording shows `base_version` again, not this run.
#   Set with the restore, removed by `on_rerun_retry`;
# - `rerun_completed`: the run completed. From then on it is an ordinary run
#   (`is_rerun_options`), whatever happens to it later;
# - `delete_requested`: the user deleted the run while a worker held it. The
#   worker deletes it once it lets go of it (`finish_requested_delete`).
#
# Any run may carry `pause_withdrawn` (PAUSE_WITHDRAWN_KEY): its voices were
# named while Redis was away, so a pause from before the wait for the names may
# still be up there, and means nothing any more (vts-3we4). Set as the run is
# queued, removed as a worker starts it. In between only a run that is
# `running` or `waiting` gets a pause flag, and with it reads `paused`: so a
# flag on one with the mark that does not read `paused` is the old one.
#
# While `base_restored` is set the run is "parked": failed, its results in a
# version, the recording back as it was. The run is not the recording's
# current run then, so nothing it does may write the recording.
#
# Every hook locks the run's row and reads its status and options afresh: the
# worker's failure hook and a Retry from the API can meet on the same run.


PAUSE_WITHDRAWN_KEY = "pause_withdrawn"


def is_rerun(run: Any) -> bool:
    """Whether `run` is a reprocessing run that has not completed."""
    return is_rerun_options(run.options)


def is_parked(run: Any) -> bool:
    """Whether `run` is a failed rerun whose recording shows its base again."""
    return is_parked_rerun_options(run.options)


async def _lock_run(session: AsyncSession, run_id: uuid.UUID) -> Task | None:
    """The run's row, locked until this session's next commit, read afresh."""
    return await Repo(session).lock_task(run_id)


async def lock_run_for_delete(session: AsyncSession, run: Task) -> Task | None:
    """Lock a run about to be deleted and read it afresh, whatever its kind:
    the task row first, then its recording's, is the order every writer takes
    (a Retry, an archive, a worker finishing the run). Deleting writes the
    recording before the run goes, so an unlocked run would deadlock with
    them. Returns the run, or None when it is gone."""
    return await _lock_run(session, run.id)


async def merge_run_options(
    session: AsyncSession, run_id: uuid.UUID, *, drop: tuple[str, ...] = (), **changes: Any,
) -> Task | None:
    """Merge `changes` into the run's options as they are now, under a lock.

    For any writer that holds an older copy of the run: writing that copy
    back would drop a marker written since (a delete request, a failure's
    versions). The caller commits.
    """
    return await Repo(session).merge_task_options(run_id, changes, drop=drop)


class RunBeingDeleted(ReprocessRefused):
    """The run's delete was requested; it cannot be queued again."""

    def __init__(self) -> None:
        super().__init__(409, "being_deleted")


def is_being_parked(run: Any) -> bool:
    """Whether a failed rerun's results are in its partial version while the
    recording does not show its base yet: `on_rerun_failed` is between its two
    steps, or stopped there. The files may be a mix of both by now."""
    return (
        TaskStatus(run.status) is TaskStatus.failed and is_rerun(run) and not is_parked(run)
        and bool(run.options.get("partial_version"))
    )


def is_being_deleted(run: Any) -> bool:
    options = run.options if isinstance(run.options, dict) else {}
    return bool(options.get("delete_requested"))


async def _fresh_recording(session: AsyncSession, run_id: uuid.UUID) -> Any:
    recording = await Repo(session).recording_for_task(run_id)
    if recording is not None:
        await session.refresh(recording)
    return recording


def _base_stage_spec(recording: Any, options: dict) -> dict | None:
    """The `stage` of the run's base version: which files its versions hold."""
    try:
        spec = version_manifest(recording, options["base_version"]).get("stage")
    except (OSError, ValueError, KeyError):
        return None
    return spec if isinstance(spec, dict) else None


async def _snapshot_for_run(
    session: AsyncSession, recording: Any, options: dict, *, reason: str, include_asr: bool,
) -> str:
    return await snapshot_version(
        session, recording, reason=reason, include_asr=include_asr,
        stage_spec=_base_stage_spec(recording, options),
    )


async def _settle_base_version(run: Any, options: Any) -> None:
    """Settle the run's base version, should settling it after the start
    have failed. Once the run completes or is deleted, a pending flag would
    let a later recovery sweep (which no longer finds the run) move the
    version's files out. Best-effort: a failure is logged."""
    version_id = options.get("base_version") if isinstance(options, dict) else None
    if not version_id or not getattr(run, "artifact_dir", None):
        return
    try:
        await run_in_thread(settle_version, _dir_only(run), version_id)
    except FileNotFoundError:
        # A completed run's base goes once it is old enough
        # (`versions_retention`); an unfinished one must have its base.
        if is_rerun(run):
            logger.warning("version %s of run %s is missing", version_id, run.id)
    except (OSError, ValueError):
        logger.warning("could not settle version %s of run %s", version_id, run.id, exc_info=True)


async def on_rerun_completed(session: AsyncSession, run: Task) -> None:
    """A rerun completed: its results are new, so the recording is New again.

    Marks the run `rerun_completed` on its freshly locked row, so it never
    restores anything later and a mark written meanwhile (a delete request)
    survives. The state goes to complete through the usual status sync, and
    the base version stays on disk. The caller commits.
    """
    if not is_rerun(run):
        return
    merged = await merge_run_options(
        session, run.id, drop=("partial_version", "base_restored"), rerun_completed=True,
    )
    await _settle_base_version(run, merged.options if merged is not None else run.options)
    recording = await Repo(session).recording_for_task(run.id)
    if recording is not None:
        Repo.mark_recording_new(recording)
    await session.flush()


def _awaits_restore(locked: Task | None) -> bool:
    """Whether a run, read under its lock, is a failed rerun whose base is not
    restored yet, and not being deleted."""
    return (
        locked is not None
        and TaskStatus(locked.status) is TaskStatus.failed
        and is_rerun(locked)
        and not is_parked(locked)
        and not locked.options.get("delete_requested")
    )


async def on_rerun_failed(session: AsyncSession, run: Task, *, settings: Any = None) -> None:
    """A rerun failed: park its results in a version, show the base again.

    Two steps, each committed here, so a crash between them is finished by
    `recover_failed_reruns` and never repeated:

    1. snapshot the run's partial results (ASR included) as
       `partial-<run id>` and record `options.partial_version`; skipped when
       it is already recorded;
    2. restore `base_version` and record `options.base_restored`.

    Each step locks the run and goes ahead only while it is still a failed,
    unparked rerun: a Retry that landed first has queued it again, and its
    results must stay. A run whose delete is pending is left to the delete.
    If the snapshot fails, the base is not restored: the run's results stay
    in place, so a Retry still continues from them.
    """
    run_id = run.id

    locked = await _lock_run(session, run_id)
    if not _awaits_restore(locked):
        await session.commit()
        return
    recording = await _fresh_recording(session, run_id)
    if recording is None:
        await session.commit()
        return
    # What is kept as the run's results must be the run's.
    await settle_edit_files(session, locked)
    if not locked.options.get("partial_version"):
        options = dict(locked.options)
        partial = await _snapshot_for_run(
            session, recording, options, reason=f"partial-{run_id}", include_asr=True,
        )
        locked.options = {**options, "partial_version": partial}
        await session.commit()
        locked = await _lock_run(session, run_id)
        if not _awaits_restore(locked):
            await session.commit()
            return
        await session.refresh(recording)
    options = dict(locked.options)
    # From here on a mark means "a Retry of the parked run": one left from
    # before says nothing about the files the base's restore puts in place.
    await run_in_thread(_clear_swap_marks, _dir_only(recording), run_id, options)
    await restore_version(session, recording, options["base_version"], settings=settings)
    locked.options = {**options, "base_restored": True}
    await session.commit()


async def settle_state_after_failed_hook(session: AsyncSession, run_id: uuid.UUID) -> None:
    """`on_rerun_failed` raised: the recording must not stay "processing"
    until the worker's next start finishes the restore. It takes the state
    its base version had (`incomplete` when that version cannot be read).
    Only for a run still failed, unparked and not being deleted, read under
    its lock: a Retry that won keeps the recording processing. The caller
    has rolled back; this commits."""
    locked = await _lock_run(session, run_id)
    if not _awaits_restore(locked):
        await session.commit()
        return
    recording = await _fresh_recording(session, run_id)
    if recording is None or recording.state != RecordingState.processing:
        await session.commit()
        return
    try:
        state = RecordingState(
            version_manifest(recording, locked.options["base_version"])["state"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        state = RecordingState.incomplete
    recording.state = state
    await session.commit()


async def recover_failed_reruns(session: AsyncSession, *, settings: Any = None) -> list[uuid.UUID]:
    """Finish `on_rerun_failed` for every failed rerun it did not finish.

    For the worker's start: a worker that died between a rerun's `failed`
    status and its restore left the recording showing the partial results.
    Returns the ids of the runs it finished. A run that still fails to restore
    is logged and left for the next start.
    """
    candidates = (await session.scalars(
        select(Task.id)
        .where(
            Task.status == TaskStatus.failed,
            Task.options["base_version"].as_string().isnot(None),
            Task.options["base_restored"].as_string().is_(None),
            Task.options["rerun_completed"].as_string().is_(None),
        )
        .order_by(Task.created_at)
    )).all()
    await session.commit()
    finished: list[uuid.UUID] = []
    for run_id in candidates:
        try:
            run = await session.get(Task, run_id)
            if run is None:
                continue
            await on_rerun_failed(session, run, settings=settings)
            run = await session.get(Task, run_id)
        except Exception:  # noqa: BLE001 - one run must not stop the others
            await session.rollback()
            logger.exception("restoring the recording of failed rerun %s failed", run_id)
            continue
        if run is not None and is_parked(run):
            finished.append(run_id)
    return finished


# --- files that are not the ones the rows describe -----------------------------
#
# Files cannot be part of a commit, so three things a run does replace the
# recording's files before the rows are committed, or after. What lies there if
# the process ends in between, or putting it back fails, is a mix of two
# versions. Each leaves what is needed to finish it, whoever comes next:
#
# - an edit in place (`apply_edit`) keeps the files in an `edit-<run id>`
#   version and marks it (`EDIT_SWAP`) before it touches the first one;
# - a Retry of a parked run (`on_rerun_retry`) keeps them in a `retry-<run id>`
#   version and marks that (`SWAPPED_FOR`);
# - a failure (`on_rerun_failed`) and a delete (`on_rerun_deleted`) commit
#   what they are about to do first (`partial_version`, `delete_requested`):
#   until it is done, only a Retry, an edit or a delete may go on, and each
#   starts by putting a whole version in place.
#
# `settle_edit_files` undoes the first two. The marks are a stack of at most
# two: an edit of a parked run begins with a Retry, so its mark lies on top.
# The top one is undone and its mark removed before the next is looked at, so
# that a settle which stops anywhere leaves a state it could have started
# from, and the next one goes on from there. An undo reads only versions,
# whose files never change, so doing it twice gives the same files.
#
# Nothing is marked twice: whoever is about to make a mark settles first, and
# does not go on when that fails.


# In the manifest of a `retry-<run id>` version: the partial version whose files
# the Retry was about to put in place of the ones this version holds. Only a
# Retry of a parked run writes it: for one whose base was never restored there
# is nothing to go back to, and the failure hook, finished later, restores the
# base over whatever lies there. A Retry that commits consumes that partial
# version (a later failure makes another), so the entry naming the run's
# current one means a Retry that did not commit.
SWAPPED_FOR = "swapped_for"


# In the manifest of an `edit-<run id>` version: the id of the edit that was
# about to clear or replace the files this version holds. Written before the
# first of them is touched. While it is there they may be another version's,
# and the run must not go on over them. The edit committed when the run carries
# its id (`EDIT_ID_KEY`): then the files are the run's, and the mark, which the
# next settle removes, means nothing. It is not removed after the commit: by
# then the run may be another process's.
EDIT_SWAP = "edit_swap"


class VersionUnreadable(ValueError):
    """A version that may hold a mark cannot be read: whether the files are
    the run's own is not known."""


class FilesUnsettled(ReprocessRefused):
    """The recording's files could not be made the ones its rows describe, and
    what was asked for would build on them, or lose the right ones."""

    def __init__(self) -> None:
        super().__init__(409, "files_unsettled")


class EditWaiting(ReprocessRefused):
    """An edit of the run is stored and not applied yet."""

    def __init__(self) -> None:
        super().__init__(409, "edit_waiting")


def _dir_only(owner: Any) -> SimpleNamespace:
    """What finding a recording's versions needs of it, for a thread."""
    return SimpleNamespace(artifact_dir=owner.artifact_dir)


def _versions_away(recording: Any) -> bool:
    """Whether the directory of the recording's versions is not there at all.
    While a rerun of it has not completed, its base version lies there, and
    nothing removes the directory: then the disk is away (not mounted, or an
    empty mount), and nothing can be said about any version. Only one missing
    next to the others is lost. Blocking."""
    return is_gone(Path(recording.artifact_dir) / VERSIONS_DIR)


def _versions_made_for(
    recording: Any, run_id: uuid.UUID, options: dict, kind: str, *, lost_ok: bool = False,
) -> list[tuple[str, dict]]:
    """The run's versions made for a `kind` of step ("edit", "retry"):
    (version id, manifest), in the order they were made. `options` are the
    run's. Blocking.

    A version older than the run's base is not looked at: a mark on one is an
    edit's that committed and made the new base, so it means nothing, and an
    old damaged version stops nobody. Nor is the run's partial version, which
    is made for a failure: only an edit's or a Retry's own copy is marked.

    Raises VersionUnreadable for a damaged one among the others, unless
    `lost_ok`: it may hold a mark. Not for one older than a partial version or
    a Retry's copy of the run: either is made only after a settle that could
    read every older version and left no mark (vts-63dt). An edit's own copy
    says nothing: it follows a Retry's without a settle in between. And,
    whatever `lost_ok`, when a rerun's versions are away (`_versions_away`)."""
    if is_rerun_options(options) and _versions_away(recording):
        raise VersionUnreadable(f"the versions of {recording.artifact_dir} are not there")
    root = Path(recording.artifact_dir) / VERSIONS_DIR
    if not root.is_dir():
        return []
    base, partial = options.get("base_version"), options.get("partial_version")
    oldest = version_number(base) if base else 0
    settled_before = version_number(partial) if partial else 0
    settled = {f"partial-{run_id}", f"retry-{run_id}"}
    found: list[tuple[str, dict]] = []
    damaged: list[tuple[str, ValueError]] = []
    for directory in sorted(root.iterdir()):
        if not is_version_dir(directory) or version_number(directory.name) <= oldest:
            continue
        if directory.name == partial:
            continue
        try:
            manifest = version_manifest(recording, directory.name)
        except FileNotFoundError:
            # What is left of a version whose removal stopped half way.
            continue
        except ValueError as exc:
            if version_number(directory.name) > settled_before:
                damaged.append((directory.name, exc))
            continue
        if manifest.get("reason") in settled:
            damaged.clear()
        if manifest.get("reason") == f"{kind}-{run_id}":
            found.append((directory.name, manifest))
    for name, exc in damaged:
        if not lost_ok:
            raise VersionUnreadable(f"version {name} cannot be read") from exc
        logger.error("version %s of %s cannot be read", name, root, exc_info=exc)
    return found


def _retry_versions(
    recording: Any, run_id: uuid.UUID, options: dict, *, lost_ok: bool = False,
) -> list[tuple[str, dict]]:
    return _versions_made_for(recording, run_id, options, "retry", lost_ok=lost_ok)


def _marked_edits(
    recording: Any, run_id: uuid.UUID, options: dict, *, lost_ok: bool = False,
) -> list[tuple[str, str]]:
    """The run's edits whose mark is there: (version id, edit id). Blocking."""
    return [
        (version_id, str(manifest[EDIT_SWAP]))
        for version_id, manifest in _versions_made_for(
            recording, run_id, options, "edit", lost_ok=lost_ok,
        )
        if manifest.get(EDIT_SWAP)
    ]


def _clear_swap_marks(recording: Any, run_id: uuid.UUID, options: dict) -> None:
    for version_id, manifest in _retry_versions(recording, run_id, options):
        if manifest.get(SWAPPED_FOR) is not None:
            annotate_version(recording, version_id, **{SWAPPED_FOR: None})


def _undo_retry_swap(
    recording: Any, run_id: uuid.UUID, options: dict, *, lost_ok: bool = False,
) -> None:
    """Put back the files a Retry of the parked run replaced without
    committing, exactly as they were: the base version's, stage media
    included, then the Retry's own copy over them, which holds what the user
    changed while the run was parked. Nothing is touched when no Retry got
    that far (`SWAPPED_FOR`). `options` are the parked run's. Blocking, see
    `restore_version_files`."""
    partial = options.get("partial_version")
    if not partial:
        return
    for version_id, manifest in _retry_versions(recording, run_id, options, lost_ok=lost_ok):
        if manifest.get(SWAPPED_FOR) == partial:
            restore_version_files(recording, options["base_version"], lost_ok=lost_ok)
            restore_version_files(recording, version_id, lost_ok=lost_ok)
            annotate_version(recording, version_id, **{SWAPPED_FOR: None})
            logger.warning(
                "put back the files of run %s from %s: a Retry of it did not commit",
                run_id, version_id,
            )
            return
    if lost_ok and _unreadable_since(recording, run_id, options):
        # One of those may have been the Retry's copy, whose mark is lost with
        # it. The base is what the recording showed, but for changes since.
        restore_version_files(recording, options["base_version"], lost_ok=True)


def _unreadable_since(recording: Any, run_id: uuid.UUID, options: dict) -> bool:
    """Whether a version that may be the run's cannot be read."""
    try:
        _versions_made_for(recording, run_id, options, "")
    except VersionUnreadable:
        return True
    return False


def _put_back_files(
    recording: Any, run_id: uuid.UUID, options: dict, marked: list[tuple[str, str]], *,
    lost_ok: bool = False,
) -> None:
    """Make the files the ones the run's rows describe (`settle_edit_files`).
    Each swap is undone, then its mark removed, then the one below it: were a
    mark to stay while the swap below is undone, doing this again would put
    the upper one's files back over the right ones. Blocking."""
    for version_id, edit_id in reversed(marked):
        if edit_id != options.get(EDIT_ID_KEY):
            restore_version_files(recording, version_id, lost_ok=lost_ok)
            logger.warning(
                "put back the files of run %s from %s: an edit of it did not commit",
                run_id, version_id,
            )
        annotate_version(recording, version_id, **{EDIT_SWAP: None})
    if is_parked_rerun_options(options):
        _undo_retry_swap(recording, run_id, options, lost_ok=lost_ok)


async def _is_newest_run(repo: Repo, recording: Any, run: Task) -> bool:
    """The recording's files are its newest run's; an older one's marks mean
    nothing."""
    newest = await repo.latest_task_for_recording(recording.user_id, recording.id)
    return newest is not None and newest.id == run.id


async def settle_names(session: AsyncSession, run: Task, *, lost_ok: bool = False) -> None:
    """Put back the transcript that naming voices replaced without committing
    (`voice_names_undo`, also for `lost_ok`). Whatever run it is, finished ones
    included: the names are the recording's. The caller has locked the run."""
    recording = await Repo(session).recording_for_task(run.id)
    # A legacy task without a recording holds the transcript itself.
    owner = recording or run
    if not owner.artifact_dir or (recording is not None and recording.archived_at is not None):
        return
    if not await run_in_thread(undo_copies, owner.artifact_dir):
        return
    if recording is None or await Repo(session).lock_recording(recording.id) is not None:
        await settle_transcript(session, owner.artifact_dir, lost_ok=lost_ok)


async def settle_edit_files(session: AsyncSession, run: Task, *, lost_ok: bool = False) -> None:
    """Put back what an edit or a Retry of the run replaced without
    committing, when the process ended in between or putting it back failed
    (`EDIT_SWAP`, `SWAPPED_FOR`): the recording's files are then another
    version's than its rows say.

    For whoever is about to use the files as the run's own, or to keep them as
    they are for good: the worker before the first step, an edit, a Retry, a
    failure, a delete, an archive, naming voices. It raises when they cannot
    be put back, and the caller must not go on. An edit that did commit keeps
    its files; only its mark goes. May be repeated, whatever happened to the
    last call. The caller has locked the run and read it afresh, and commits.

    With `lost_ok` (a delete: the run goes, and must be able to) a damaged
    version gives back what it still has; an error that may pass still raises.

    What naming voices left is settled first (`settle_names`): an edit or a
    Retry settles before it begins, so nothing of theirs lies below it."""
    await settle_names(session, run, lost_ok=lost_ok)
    status = TaskStatus(run.status)
    if not (task_status.in_processing(status) or status is TaskStatus.canceled):
        return
    repo = Repo(session)
    recording = await repo.recording_for_task(run.id)
    if recording is None or not recording.artifact_dir or recording.archived_at is not None:
        return
    # Before any version is read: one that is damaged concerns the newest run
    # only. Again below, under the recording's lock.
    if not await _is_newest_run(repo, recording, run):
        return
    options = dict(run.options or {})
    marked = await run_in_thread(
        _marked_edits, _dir_only(recording), run.id, options, lost_ok=lost_ok,
    )
    if not marked and not is_parked(run):
        return
    recording = await repo.lock_recording(recording.id)
    if recording is None or not await _is_newest_run(repo, recording, run):
        return
    await run_in_thread(
        _put_back_files, _plain_row(recording), run.id, options, marked, lost_ok=lost_ok,
    )


async def settle_parked_reruns(session: AsyncSession) -> None:
    """`settle_edit_files` for every parked rerun, for the worker's start.

    A process that died in the middle of a Retry, or of an edit, left the
    recording showing the failed run's files, and nothing takes such a run up
    by itself. Each run under its own lock and in its own transaction; one
    that cannot be settled is logged and left for the next start, or for
    whoever acts on it. One whose delete is pending is left to the delete."""
    run_ids = (await session.scalars(
        select(Task.id)
        .where(
            Task.status == TaskStatus.failed,
            Task.options["base_version"].as_string().isnot(None),
            Task.options["base_restored"].as_string().isnot(None),
            Task.options["rerun_completed"].as_string().is_(None),
            Task.options["delete_requested"].as_string().is_(None),
        )
        .order_by(Task.created_at)
    )).all()
    await session.commit()
    for run_id in run_ids:
        try:
            run = await _lock_run(session, run_id)
            # Read afresh: a Retry from the API may have taken it meanwhile.
            if run is not None and is_parked(run) and TaskStatus(run.status) is TaskStatus.failed:
                await settle_edit_files(session, run)
            await session.commit()
        except Exception:  # noqa: BLE001 - one run must not stop the others
            await session.rollback()
            logger.exception("the files of parked rerun %s could not be put back", run_id)


async def settle_files_or_refuse(
    session: AsyncSession, run: Task, *, lost_ok: bool = False,
) -> None:
    """`settle_edit_files` for a user's request: FilesUnsettled when it cannot
    be done. The database's errors are raised as they are."""
    try:
        await settle_edit_files(session, run, lost_ok=lost_ok)
    except (OSError, ValueError, KeyError) as exc:
        logger.exception("the files of run %s could not be put back", run.id)
        raise FilesUnsettled() from exc


async def on_rerun_retry(session: AsyncSession, run: Task, *, settings: Any = None) -> None:
    """A failed rerun is queued again: bring its partial results back.

    Retry, and every other path that queues a failed rerun again (a Resume,
    naming voices). Locks the run, which stays locked until the caller commits.
    When `partial_version` is set, the recording's current state is first
    kept as `retry-<run id>` (edits made while the run was failed; its own
    files and rows, no stage media), then the
    partial version is restored; whether the base was restored before or
    not, the restore makes the files and rows the run's own again. Both
    markers go: the run is current again, and a later failure snapshots what
    it has by then. `source_task_id` points at the run. Steps completed before
    the failure keep their files and are skipped. The caller queues the run
    and commits; a restore that raises must leave the run unqueued.
    """
    locked = await _lock_run(session, run.id)
    if locked is not None and is_being_deleted(locked):
        raise RunBeingDeleted()
    if locked is None or not is_rerun(locked) or TaskStatus(locked.status) is not TaskStatus.failed:
        return
    recording = await _fresh_recording(session, run.id)
    if recording is None:
        return
    # An edit or a Retry that died after its swap: their copies, not the files
    # they left, are what the recording's rows describe.
    await settle_edit_files(session, locked)
    options = dict(locked.options)
    partial = options.get("partial_version")
    if partial:
        # The recording's own results and rows only: the stage's media and
        # derived files are in the base version already.
        parked = is_parked(locked)
        kept = await snapshot_version(
            session, recording, reason=f"retry-{run.id}", include_asr=False,
        )
        await restore_version(
            session, recording, partial, settings=settings,
            before_swap=functools.partial(
                annotate_version, _dir_only(recording), kept, **{SWAPPED_FOR: partial},
            ) if parked else None,
        )
    options.pop("partial_version", None)
    options.pop("base_restored", None)
    locked.options = options
    recording.source_task_id = run.id
    await session.flush()


async def undo_failed_retry(session: AsyncSession, run_id: uuid.UUID) -> Task | None:
    """A Retry (`on_rerun_retry` up to its commit) raised: roll it back and,
    when the run still reads as parked, put back the files the Retry may have
    replaced already (`settle_edit_files`). Decided on the
    row read afresh: a commit that raised may have gone through, and then the
    run's own files stay. Commits; returns the run as it is, or None."""
    await session.rollback()
    run = await _lock_run(session, run_id)
    if run is not None and is_parked(run) and TaskStatus(run.status) is TaskStatus.failed:
        await settle_edit_files(session, run)
    await session.commit()
    return run


async def on_rerun_deleted(session: AsyncSession, run: Task, *, settings: Any = None) -> bool:
    """A rerun is about to be deleted: show the recording's base again.

    Called before the run's row goes, with the run's status as it was before
    the delete marked it canceled, and only once no worker holds the run.
    For a rerun that is unfinished or failed, is the newest run and is not
    parked, `base_version` is restored: content, state and `source_task_id`.
    What the run had transcribed is first kept as `deleted-<run id>`, ASR
    included (unless a failure already kept it). A completed rerun changes
    nothing (its results are current). A parked one has its base back
    already, and a first run has none; only the files a Retry or an edit that
    failed to commit replaced are put back (`settle_edit_files`).

    A version that is damaged gives back what it still has, and the run goes:
    trying again would not help. An error that may pass (a full disk) is
    raised, for those last two as FilesUnsettled, and nothing is lost. So is
    a disk that is away, for every rerun (`_versions_away`).

    Returns whether the recording's state was settled here; the caller then
    skips the generic state rule for deleted runs. Whatever the run's state,
    its base version is settled: with the run gone, a pending flag would let
    the recovery sweep take the version's files out.
    """
    await _settle_base_version(run, run.options)
    repo = Repo(session)
    recording = None
    if restores_on_delete(run) and not is_parked(run):
        recording = await repo.recording_for_task(run.id)
        if recording is not None:
            newest = await repo.latest_task_for_recording(recording.user_id, recording.id)
            if newest is None or newest.id != run.id:
                recording = None
    options = dict(run.options or {})
    if recording is None or not await _has_manifest(recording, options["base_version"]):
        # Nothing is restored: the files stay, so they must be the rows'.
        await settle_files_or_refuse(session, run, lost_ok=True)
        if recording is None:
            return False
        # The base is lost. The recording keeps what the run made of it.
        if recording.state == RecordingState.processing:
            recording.state = RecordingState.incomplete
            await session.flush()
        return True
    # Not a condition here, the base replaces them all.
    settled = await _try_settle_edit_files(session, run)
    transcribed = await session.scalar(
        select(AsrSegment.id).where(AsrSegment.task_id == run.id).limit(1)
    )
    if transcribed is not None and settled and not options.get("partial_version"):
        await _snapshot_for_run(
            session, recording, options, reason=f"deleted-{run.id}", include_asr=True,
        )
    await restore_version(
        session, recording, options["base_version"], settings=settings, lost_ok=True,
    )
    return True


async def _has_manifest(recording: Any, version_id: str) -> bool:
    """Whether a version's manifest is there and whole. An error that may pass
    is raised, and FilesUnsettled when the disk is away (`_versions_away`)."""
    owner = _dir_only(recording)
    try:
        await run_in_thread(version_manifest, owner, version_id)
    except VERSION_LOST as exc:
        # Looked at after the failure: the disk may have gone just now.
        if await run_in_thread(_versions_away, owner):
            logger.error("the versions of recording %s are not there", recording.id)
            raise FilesUnsettled() from exc
        logger.exception("version %s of recording %s is lost", version_id, recording.id)
        return False
    return True


async def _try_settle_edit_files(session: AsyncSession, run: Task) -> bool:
    """`settle_edit_files` for a caller that goes on without it. The database's
    errors are raised: nothing goes on after those. A damaged copy of the
    transcript does not count: the files are the run's own all the same."""
    try:
        await settle_names(session, run, lost_ok=True)
        await settle_edit_files(session, run)
    except (OSError, ValueError, KeyError):
        logger.exception("the files of run %s could not be put back", run.id)
        return False
    return True


def defers_delete(run: Any, *, pause_requested: bool = False) -> bool:
    """Whether deleting `run` must wait for the worker that holds it.

    A rerun being processed is restored on delete, and the worker may still
    write the files the restore puts back; so the delete is only requested
    (`request_delete`) and finished once the worker has let go.

    A paused rerun is still held while its pause is pending
    (`pause_requested`, the bus's pause flag): the API sets `paused` at once,
    and the worker lets go only when it honours the pause, which clears the
    flag. A queued run is paused without the flag, so a paused run with the
    flag is one a worker was running.
    """
    if not is_rerun(run):
        return False
    status = TaskStatus(run.status)
    if status in WORKER_HELD_STATUSES:
        return True
    return status is TaskStatus.paused and pause_requested


def restores_on_delete(run: Any) -> bool:
    """Whether deleting `run` may put files of the recording back
    (`on_rerun_deleted`)."""
    status = TaskStatus(run.status)
    return is_rerun(run) and (
        task_status.in_processing(status) or status is TaskStatus.canceled
    )


async def request_delete(session: AsyncSession, run: Task) -> None:
    """Mark a rerun for deletion, on its freshly locked row, before anything
    of it is touched; the caller commits. One a worker holds is then asked to
    be cancelled, and is deleted once the worker has let go."""
    await merge_run_options(session, run.id, delete_requested=True)


async def recover_interrupted_starts(session: AsyncSession) -> int:
    """Undo reprocess starts that died after moving the cleared files.

    A start moves the files its run replaces into the run's base version
    before committing the run. If the process died in between, the files sit
    in a version (or one still being built) whose run was never committed,
    and the recording points at files that are gone. For each such version
    (`reason == "reprocess"`, `pending_move`, no run row with its `run_id`):
    the recording's row is locked with SKIP LOCKED, so a start in flight is
    left alone; the files are moved back; the version goes once every one of
    them is back. A version whose run exists is only settled. For the worker's
    and the API's start. Returns how many starts it undid.

    On the way each recording gets back the transcript that a save of voices'
    names replaced without committing (`_settle_interrupted_naming`).
    """
    rows = (await session.execute(
        select(Recording.id, Recording.artifact_dir).where(Recording.artifact_dir.isnot(None))
    )).all()
    await session.commit()
    undone = 0
    for recording_id, artifact_dir in rows:
        if not artifact_dir:
            continue
        await _settle_interrupted_naming(session, recording_id, artifact_dir)
        root = Path(artifact_dir)
        versions = root / VERSIONS_DIR
        try:
            directories = sorted(versions.iterdir()) if versions.is_dir() else []
        except OSError:
            logger.warning("could not list the versions of recording %s", recording_id, exc_info=True)
            continue
        for directory in directories:
            # One version that cannot be handled (unreadable, a broken
            # manifest, a database error) must not stop the others; nor
            # must a rollback or commit that fails after it.
            try:
                result = await _recover_interrupted_start(session, recording_id, root, directory)
                await session.commit()
                undone += result
            except Exception:  # noqa: BLE001 - logged, the sweep goes on
                logger.exception(
                    "could not check %s of recording %s for an interrupted start",
                    directory.name, recording_id,
                )
                try:
                    await session.rollback()
                except Exception:  # noqa: BLE001 - logged, the sweep goes on
                    logger.exception("rolling back after %s failed", directory.name)
    return undone


async def _settle_interrupted_naming(
    session: AsyncSession, recording_id: uuid.UUID, artifact_dir: str,
) -> None:
    """Nobody may touch the recording again, and its pages show names that are
    not stored. One under way holds the recording's lock, so it is waited for.
    Commits; a failure is logged, and whoever uses the files next tries again."""
    try:
        if not await run_in_thread(undo_copies, artifact_dir):
            return
        recording = await Repo(session).lock_recording(recording_id)
        if recording is not None and recording.archived_at is None:
            await settle_transcript(session, recording.artifact_dir)
        await session.commit()
    except Exception:  # noqa: BLE001 - logged, the sweep goes on
        logger.exception("could not settle the transcript of recording %s", recording_id)
        await session.rollback()


# A temporary version this much older than now is no snapshot in flight.
_ABANDONED_AFTER_S = 3600.0


def _read_manifest(directory: Path) -> dict | None:
    """A version directory's manifest; {} when it has none, None when it
    cannot be read."""
    path = directory / "manifest.json"
    if not path.exists():
        return {}
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return manifest if isinstance(manifest, dict) else None


def _newest_mtime(directory: Path) -> float:
    """The latest change anywhere in the directory: a large file still being
    copied deep inside leaves the directory's own time alone."""
    newest = directory.stat().st_mtime
    for path in directory.rglob("*"):
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            continue
    return newest


def _is_abandoned_tmp(directory: Path, manifest: dict | None) -> bool:
    """A temporary version left by a snapshot that died: over an hour old
    and holding no moved files (no manifest yet, or one that moved nothing
    or whose moved files are gone). A manifest that cannot be read is kept."""
    import time

    if not is_unpublished_version_dir(directory) or manifest is None:
        return False
    # Moved files are the only copy, whatever the flag says.
    moved = [rel for rel in manifest.get("moved_in") or [] if isinstance(rel, str)]
    if any((directory / rel).exists() for rel in moved):
        return False
    try:
        return time.time() - _newest_mtime(directory) > _ABANDONED_AFTER_S
    except OSError:
        return False


def _manifest_run_id(manifest: dict | None) -> uuid.UUID | None:
    """The run a version was made for, when its manifest names one. A
    run_id that is not a UUID raises: a broken manifest is left alone, never
    read as "no run" and undone."""
    raw = manifest.get("run_id") if isinstance(manifest, dict) else None
    return uuid.UUID(str(raw)) if raw else None


def _is_pending_start(manifest: dict | None) -> bool:
    return (
        isinstance(manifest, dict)
        and manifest.get("reason") == "reprocess"
        and bool(manifest.get("pending_move"))
    )


async def _recover_interrupted_start(
    session: AsyncSession, recording_id: uuid.UUID, root: Path, directory: Path,
) -> int:
    """`recover_interrupted_starts` for one version directory. Returns 1 when
    it undid a start. The caller commits or rolls back."""
    manifest = _read_manifest(directory)
    names_run = is_unpublished_version_dir(directory) and _manifest_run_id(manifest) is not None
    if not (_is_pending_start(manifest) or _is_abandoned_tmp(directory, manifest) or names_run):
        return 0
    held = await session.scalar(
        select(Recording.id).where(Recording.id == recording_id)
        .with_for_update(skip_locked=True)
    )
    if held is None:
        return 0
    # Read again under the lock: a start that was in flight may have settled
    # its version meanwhile.
    manifest = _read_manifest(directory)
    run_id = _manifest_run_id(manifest)
    run_exists = run_id is not None and await session.scalar(
        select(Task.id).where(Task.id == run_id)
    ) is not None
    if run_exists and is_unpublished_version_dir(directory):
        # The run committed but the process died before the version was
        # renamed into place: it is the run's base version, holding the only
        # copy of what the start cleared (rows included). Finish the publish.
        published = publish_version_dir(directory)
        if published is not None:
            await run_in_thread(settle_version_dir, published)
            logger.warning(
                "published %s of recording %s, left unpublished by a start that committed",
                published.name, recording_id,
            )
        return 0
    if _is_abandoned_tmp(directory, manifest):
        shutil.rmtree(directory, ignore_errors=True)
        logger.warning(
            "removed %s of recording %s, left by a snapshot that did not finish",
            directory.name, recording_id,
        )
        return 0
    if not _is_pending_start(manifest):
        return 0
    if run_exists:
        await run_in_thread(settle_version_dir, directory)
        return 0
    moved = [rel for rel in manifest.get("moved_in") or [] if isinstance(rel, str)]
    if _move_back(root, directory, moved):
        shutil.rmtree(directory, ignore_errors=True)
        logger.warning(
            "undid an interrupted reprocess start of recording %s (%s)",
            recording_id, directory.name,
        )
        return 1
    logger.error(
        "an interrupted reprocess start of recording %s left files in %s "
        "that could not be moved back", recording_id, directory,
    )
    return 0


# --- editing an unfinished run in place (Stage 3b) -----------------------------
#
# The reprocess dialog on a recording whose run is not finished edits that run
# (spec decision 14). It holds the run's edit lock (`edit_lock`). A run a
# worker holds gets the edit as `pending_edit`, applied by the worker at its
# next step boundary; any other is edited at once. Either way `apply_edit`
# does it: the settings are compared with the run's own options, and
#
# - a start earlier than the run's position (the stage of its first step that
#   is not done) keeps what the run computed from there on in a version
#   (`edit-<run id>`), clears it and runs those steps again;
# - any other start updates the settings for the steps still to come.
#
# Then the run is queued.

# A step in one of these needs no running: what it produces is there, or the
# settings switched it off.
_DONE_STEP = (StepStatus.completed, StepStatus.skipped)


def holds_edit_for_worker(run: Any, *, pause_requested: bool) -> bool:
    """Whether an edit of `run` must wait for the worker's next step boundary.

    Running and waiting runs are the worker's. So is a paused one whose pause
    is still pending (`pause_requested`, the bus's flag): the API sets
    `paused` at once, while the worker finishes its step. `submit_edit`
    refuses that one (Ruling P: 409 `pausing`) rather than store an edit."""
    status = TaskStatus(run.status)
    if status in WORKER_HELD_STATUSES:
        return True
    return status is TaskStatus.paused and pause_requested


def run_position(run: Task) -> Stage | None:
    """The stage of the run's first step, in pipeline order, that is neither
    completed nor skipped; None when every step is. `run.steps` must be
    loaded (`Repo.lock_task` loads them)."""
    status_by_name = {step.name: step.status for step in run.steps}
    for name in build_dag_steps(run.options or {}):
        if status_by_name.get(name) not in _DONE_STEP:
            return stage_of_step(name)
    return None


async def check_edit(
    repo: Repo, recording: Any, run: Task, user_id: uuid.UUID, options: dict, start_stage: Stage,
    *, base: dict | None = None,
) -> Stage | None:
    """Every refusal an edit of `run` can meet before it writes anything.
    Returns the first changed stage, against the run's own options, or
    against `base`: what the dialog shows while an earlier edit waits
    (`expected_options`).

    Missing media does not refuse the edit; it keeps the run from going back
    to a stage that needs it (`_text_limit`)."""
    if recording.archived_at is not None:
        raise ReprocessRefused(409, "archived")
    broken = _dependency_refusal(options)
    if broken is not None:
        raise ReprocessRefused(422, broken.text, code=broken.code)
    first = first_changed_stage(
        await comparable_order(repo, user_id, run.options if base is None else base),
        await comparable_order(repo, user_id, options),
    )
    _check_text_limit(_text_limit(recording, run), first, start_stage)
    if first is not None and start_stage > first:
        raise ReprocessRefused(422, "stage_after_change")
    unknown = await unknown_prompt_error(repo, user_id, selected_prompt_refs(options))
    if unknown is not None:
        raise UnknownPrompt(unknown)
    return first


def _edited_options(
    run_options: dict, options: dict, start_stage: Stage, resend: bool, *, restart: bool,
) -> dict:
    """The run's options with the edit applied. Only the settings and `resend`
    change: the run's input, markers, base version and offsets stay. The
    detected language goes with a restart that transcribes again; a restart
    earlier than the run's own start moves `start_stage` back."""
    edited = dict(run_options)
    for key in ORDER_OPTION_KEYS:
        if key in options:
            edited[key] = copy.deepcopy(options[key])
    edited["resend"] = bool(resend)
    if restart and start_stage <= Stage.transcription:
        edited.pop("detected_language", None)
        edited.pop("detected_language_confidence", None)
    own_start = run_options.get("start_stage")
    if restart and own_start and start_stage < Stage(own_start):
        edited["start_stage"] = start_stage.value
    return edited


def _reset_step(step: Step) -> None:
    step.status = StepStatus.pending
    step.attempt = 0
    step.started_at = None
    step.finished_at = None
    step.message = None


async def _reset_steps(
    session: AsyncSession, run: Task, options: dict, start_stage: Stage | None,
) -> None:
    """Steps of `start_stage` and later go back to pending (none when None);
    step rows the edited settings no longer run (a removed prompt) go. The
    windows' count goes with their step; a prompt's step writes it afresh as
    it starts, and the segments' rows are cleared with the results."""
    wanted = set(build_dag_steps(options))
    for step in list(run.steps):
        if step.name not in wanted:
            await session.delete(step)
        elif start_stage is not None and stage_of_step(step.name) >= start_stage:
            _reset_step(step)
    if start_stage is not None and start_stage <= stage_of_step("summarize_windows"):
        run.summary_progress = None
    await session.flush()


def _base_start(recording: Any, options: dict) -> Stage | None:
    """The stage the run's base version was made for, or None."""
    spec = _base_stage_spec(recording, options)
    raw = (spec or {}).get("start_stage") or options.get("start_stage")
    try:
        return Stage(raw) if raw else None
    except ValueError:
        return None


def _plain_row(recording: Recording) -> SimpleNamespace:
    """The recording's columns as they are now, apart from its session."""
    return SimpleNamespace(**{
        column.key: copy.deepcopy(getattr(recording, column.key))
        for column in inspect(Recording).column_attrs
    })


async def _undo_edit_files(session: AsyncSession, run_id: uuid.UUID, made: list[str]) -> None:
    """An edit failed before its commit and its rows are rolled back: put back
    the files those rows describe (`settle_edit_files`), then remove the
    versions the edit made (`made`), which are copies. Under the run's lock:
    the rollback has let go of it, and a delete, or a worker the run fell to,
    may have settled the files and gone on since. Commits.

    When any of it fails, the marks stay for whoever uses the files next."""
    try:
        run = await Repo(session).lock_task(run_id)
        if run is not None:
            await settle_edit_files(session, run)
            recording = await Repo(session).recording_for_task(run_id)
            if recording is not None and recording.artifact_dir:
                # Not one the run names: another edit may have been built on it.
                named = {run.options.get("base_version"), run.options.get("partial_version")}
                await run_in_thread(
                    _remove_versions, _dir_only(recording),
                    [version_id for version_id in made if version_id not in named],
                )
        await session.commit()
    except Exception:  # noqa: BLE001 - logged, the edit's own failure is raised
        logger.exception("the files of run %s could not be put back after an edit", run_id)
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001 - logged above
            pass


def _remove_versions(recording: Any, version_ids: list[str]) -> None:
    """Blocking."""
    root = Path(recording.artifact_dir) / VERSIONS_DIR
    for version_id in version_ids:
        shutil.rmtree(root / version_id, ignore_errors=True)


async def _clears_anything(
    session: AsyncSession, recording: Any, start_stage: Stage, *,
    to_clear: set[str], removed: set[str], keep: set[str] = frozenset(),
) -> bool:
    """Whether a restart from `start_stage` clears or rewrites anything the
    recording has: files, prompt results, ASR segments or speaker bindings.
    A Delivery-only change of a run that has done every step clears nothing,
    and gets no version."""
    root = Path(recording.artifact_dir)
    if stage_version_files(root, start_stage, prompts_to_compute=to_clear, keep_prompts=keep):
        return True
    for entry in recording.prompt_results or []:
        if isinstance(entry, dict) and not _keeps_result(
            entry, root, set(), start_stage, to_clear, removed, keep,
        ):
            return True
    if start_stage <= Stage.transcription and await session.scalar(
        select(AsrSegment.id).where(AsrSegment.recording_id == recording.id).limit(1)
    ) is not None:
        return True
    bindings = _cleared_bindings(recording.id, start_stage)
    return bindings is not None and await session.scalar(
        select(MatchDecision.id).where(*bindings).limit(1)
    ) is not None


async def _editable_run(
    session: AsyncSession, run_id: uuid.UUID, lock_token: uuid.UUID | None,
) -> Task:
    """The run read afresh under its lock, if an edit may touch it: RunGone,
    RunBeingDeleted (409 `being_deleted`), NotEditable (409 `not_editable`)
    otherwise, and with `lock_token`, LockLost (409 `lock_lost`) unless it
    is the run's lock."""
    from vts.services import edit_lock

    locked = await Repo(session).lock_task(run_id)
    if locked is None:
        raise edit_lock.RunGone()
    if is_being_deleted(locked):
        raise RunBeingDeleted()
    if locked.status not in edit_lock.EDITABLE_STATUSES:
        raise edit_lock.NotEditable()
    if lock_token is not None and (
        locked.edit_lock_token is None or locked.edit_lock_token != lock_token
    ):
        raise edit_lock.LockLost()
    return locked


async def _edit_committed(
    session: AsyncSession, run_id: uuid.UUID, edit_id: str,
) -> bool | None:
    """Whether an edit whose commit raised went through all the same (the
    connection broke after the server had committed), read in a fresh
    transaction. None when the database cannot say, or the run is gone.

    `edit_id` is on the run only if this edit's commit put it there. The
    dialog's lock or the pending edit would not tell: another page may have
    changed either since. The row lock waits for a commit the server is still
    working on.

    A known gap: it is fooled when a second edit of the run (another page's
    dialog) commits between this one's commit and this read, since the run
    then carries the second one's id. This edit is then answered as failed,
    although the second was built on it; the files stay the second one's,
    which has settled this one's mark. That takes a lost commit answer and
    another page's lock and Start within the same moment, so it is accepted."""
    try:
        await session.rollback()
        run = await Repo(session).lock_task(run_id)
        committed = None if run is None else (run.options or {}).get(EDIT_ID_KEY) == edit_id
        await session.commit()
    except Exception:  # noqa: BLE001 - logged
        logger.exception("could not tell whether the edit of run %s committed", run_id)
        return None
    return committed


async def apply_edit(
    session: AsyncSession,
    bus: Any,
    task: Task,
    *,
    options: dict,
    start_stage: Stage,
    resend: bool,
    lock_token: uuid.UUID | None = None,
    settings: Any = None,
    requeue: bool = True,
    edit_id: str | None = None,
) -> None:
    """Apply an edit to an unfinished run, queue it, and COMMIT.

    On the run's row read afresh under its lock (then its recording's): a run
    marked for deletion raises RunBeingDeleted (409 `being_deleted`), a
    finished one NotEditable (409 `not_editable`), and with `lock_token` a
    token that is not the run's lock LockLost. Then the refusals of
    `check_edit`. A failed rerun first gets its partial results back
    (`on_rerun_retry`: Retry continues). Then, against the run's position:

    - a start at or before it (Ruling O: a stage is not atomic, so a
      partly done one runs again whole): what the run has from `start_stage`
      on goes into a version `edit-<run id>` (ASR included from
      Transcription; none when nothing is cleared), those steps go back to
      pending and their rows and files are cleared
      (`clear_results_from_stage`). For a rerun restarting earlier than its
      own start, the recording first goes back to its base version and a new
      base is taken from there: the old one lacks the earlier stage's files;
    - a start after it: only the settings change.

    `pending_edit` is cleared, the run carries `edit_id` (a stored edit's, else
    a new one) and is queued; with `requeue=False` (the
    worker letting go of the run for another reason: a user's pause, a label
    wait, a failure) its status is left to the caller, and nothing is
    announced. With `lock_token` the dialog's lock is released last
    (`edit_lock.release(changed=True)`, which commits); without one (the
    worker applying a pending edit) a lock another dialog holds stays. Last
    before the commit the dialog's Start withdraws the run's pause and cancel
    requests, as Resume does (the worker's path withdraws none: a user's
    command after the Start wins); after it the worker is woken and `queued`
    announced, both best-effort. A failure before the commit, a request that
    could not be withdrawn included, puts the cleared files back and removes
    the versions it made. A commit that raised is judged by
    what the database holds (`_edit_committed`): an edit that went through
    stands, its files stay cleared; one that did not is undone like any other
    failure. When the database cannot say, neither the rows nor the files that
    belong to them are known, and nothing more is touched. The mark on what the
    edit replaced (`EDIT_SWAP`) stays in every case but an undone edit's, and
    the files are settled before anything uses them (`settle_edit_files`), as
    here at the start.
    """
    from vts.services import edit_lock

    repo = Repo(session)
    locked = await _editable_run(session, task.id, lock_token)
    recording = await repo.lock_recording(locked.recording_id)
    if recording is None:
        raise edit_lock.RunGone()
    # Before the snapshot below takes what lies there for the run's results,
    # and before a refusal ends this.
    await settle_edit_files(session, locked)
    await check_edit(repo, recording, locked, locked.user_id, options, start_stage)

    was_status = TaskStatus(locked.status)
    run_id, owner_id, announced = locked.id, locked.user_id, AnnouncedRun.of(locked)
    made: list[str] = []
    edit_id = edit_id or str(uuid.uuid4())
    committing = False
    try:
        if was_status is TaskStatus.failed:
            await on_rerun_retry(session, locked, settings=settings)
        run_options = dict(locked.options)
        first = first_changed_stage(
            await comparable_order(repo, owner_id, run_options),
            await comparable_order(repo, owner_id, options),
        )
        position = run_position(locked)
        restart = position is None or start_stage <= position
        edited = _edited_options(run_options, options, start_stage, resend, restart=restart)
        if restart:
            gone = await _gone_prompts(repo, owner_id, recording, run_options)
            to_clear, removed = _prompts_to_compute(
                run_options, options, start_stage, first, gone,
            )
            stage_spec = _stage_spec(start_stage, to_clear, gone)
            include_asr = start_stage <= Stage.transcription
            base_start = _base_start(recording, run_options) if is_rerun(locked) else None
            rebase = base_start is not None and start_stage < base_start
            if rebase or await _clears_anything(
                session, recording, start_stage, to_clear=to_clear, removed=removed, keep=gone,
            ):
                # What the run has from the start stage on: cleared below, and
                # nothing else holds the run's own results.
                made.append(await snapshot_version(
                    session, recording, reason=f"edit-{run_id}", include_asr=include_asr,
                    stage_spec=stage_spec,
                ))
                await run_in_thread(
                    annotate_version, _dir_only(recording), made[0], **{EDIT_SWAP: edit_id},
                )
            if rebase:
                # The base holds only what the run replaced from its own start;
                # what it kept before that start (ASR included) is held by no
                # version. Back to the base, and the new base taken from there.
                await restore_version(
                    session, recording, run_options["base_version"], settings=settings,
                )
                edited["base_version"] = await snapshot_version(
                    session, recording, reason="reprocess", include_asr=include_asr,
                    stage_spec=stage_spec,
                )
                made.append(edited["base_version"])
                recording.source_task_id = run_id
                recording.state = RecordingState.processing
            await _reset_steps(session, locked, edited, start_stage)
            planned = stage_output_files(
                Path(recording.artifact_dir), start_stage, prompts_to_compute=to_clear,
                keep_prompts=gone,
            )
            await clear_results_from_stage(
                session, recording, start_stage, planned=planned, to_clear=to_clear,
                removed=removed, keep=gone,
            )
        else:
            await _reset_steps(session, locked, edited, None)
        locked.options = {**edited, EDIT_ID_KEY: edit_id}
        locked.pending_edit = None
        locked.paused_for_edit = False
        if requeue and was_status is not TaskStatus.queued:
            async with unfinished_run_guard(session):
                await repo.set_task_status(locked, TaskStatus.queued)
        await session.flush()
        if requeue and lock_token is not None:
            # The dialog's Start means "run this as edited": every request
            # still pending against the run is withdrawn (vts-gouq). Last
            # before the commit, under the run's lock, as Resume does: from
            # the commit on a worker may take the run, and a flag that could
            # not be cleared would cancel or park it unseen. So a Redis error
            # fails the edit, uncommitted.
            await bus.clear_cancel_request(run_id)
            await bus.clear_pause_request(run_id)
        committing = True
        if lock_token is not None:
            # Last: it commits. The wakeup follows below, with the flags gone.
            await edit_lock.release(session, bus, locked, lock_token, changed=True, notify=False)
        else:
            async with unfinished_run_guard(session):
                await session.commit()
    except BaseException as exc:
        committed = (
            await _edit_committed(session, run_id, edit_id) if committing else False
        )
        if committed is not True:
            try:
                await session.rollback()
            except Exception:  # noqa: BLE001 - logged, the edit's failure is raised
                logger.exception("rolling back an edit of run %s", run_id)
            if committed is False:
                await _undo_edit_files(session, run_id, made)
            raise
        if not isinstance(exc, Exception):
            # Interrupted, not failed: the edit stands, the caller stops.
            raise
        logger.warning(
            "the commit of an edit of run %s raised after it went through", run_id, exc_info=True,
        )
    if made:
        logger.info("edit of run %s restarts it from %s", run_id, start_stage.value)
    if not requeue:
        return
    try:
        await bus.notify_queued()
    except Exception:  # noqa: BLE001 - the edit is committed, and the worker polls
        logger.warning("applying an edit could not wake the worker", exc_info=True)
    if was_status is not TaskStatus.queued:
        await announce_status(
            bus, announced, TaskStatus.queued.value, action="applying an edit",
        )


@dataclass(frozen=True)
class PendingEdit:
    """What a Start stores for the worker in `Task.pending_edit`.

    `edit_id` names one that the Start itself is about to apply: the run
    carries it once the edit is applied (`EDIT_ID_KEY`), by whoever did."""

    options: dict
    start_stage: Stage
    resend: bool
    edit_id: str | None = None

    def to_json(self) -> dict:
        stored = {
            "options": copy.deepcopy(self.options),
            "start_stage": self.start_stage.value,
            "resend": bool(self.resend),
        }
        if self.edit_id is not None:
            stored[EDIT_ID_KEY] = self.edit_id
        return stored

    @classmethod
    def from_json(cls, stored: dict) -> PendingEdit:
        return cls(
            options=dict(stored["options"]),
            start_stage=Stage(stored["start_stage"]),
            resend=bool(stored.get("resend", True)),
            edit_id=stored.get(EDIT_ID_KEY),
        )

    @classmethod
    def of(cls, run: Any) -> PendingEdit | None:
        return cls.from_json(run.pending_edit) if run.pending_edit else None


def expected_options(run: Any) -> dict:
    """The options the run will have: its own, with the settings of the edit
    that waits for the worker already in them. What the dialog shows and what
    its changes are measured against: a second Start sent while the first
    waits must add to it, not undo it."""
    options = dict(run.options or {})
    pending = PendingEdit.of(run)
    if pending is not None:
        options.update({
            key: copy.deepcopy(pending.options[key])
            for key in ORDER_OPTION_KEYS if key in pending.options
        })
    return options


def order_fingerprint(options: dict) -> str:
    """Names the settings in `options` (`ORDER_OPTION_KEYS`). The same before
    and after a waiting edit is applied, since the settings are."""
    order = {key: options[key] for key in ORDER_OPTION_KEYS if key in options}
    return hashlib.sha256(json.dumps(order, sort_keys=True).encode()).hexdigest()[:32]


async def submit_edit(
    session: AsyncSession,
    bus: Any,
    run: Task,
    *,
    lock_token: uuid.UUID,
    options: dict,
    start_stage: Stage,
    resend: bool,
    settings: Any = None,
    base: str | None = None,
) -> bool:
    """The dialog's Start on an unfinished run. Returns True when the edit was
    applied (`apply_edit`), False when it was stored as `pending_edit` for
    the worker holding the run, to apply at its next step boundary. While a
    pause is pending (its flag up) it refuses with 409 `pausing` (Ruling P).

    Decided on the run's locked row. The token must be the run's lock
    (LockLost otherwise); a run being deleted or finished is refused as in
    `apply_edit`, and the settings are checked before anything is stored, so
    the worker never meets a refusal the dialog was not told about. A stored
    edit consumes the dialog's lock: the dialog closes, and the run, queued
    by the worker, must not wait for the lock to expire. Commits.

    An edit that still waits is not replaced but added to: the dialog showed
    its settings (`expected_options`), so these options carry them, and the
    start is the earlier of the two; `resend` is this one's. `base` is the
    `order_fingerprint` the dialog was opened on: when the run's settings are
    others by now (the waiting edit was dropped), the start would bring back
    values nobody chose, and is refused with 409 `settings_changed`.

    An edit that fails while it is applied is not applied later either. Should
    the database be away so long that this cannot be seen to, EditStored (409
    `edit_stored`) says that it still will be.
    """
    from vts.services import edit_lock

    repo = Repo(session)
    run_id = run.id
    locked = await _editable_run(session, run_id, lock_token)
    pause_requested = await bus.is_pause_requested(locked.id)
    if pause_requested and TaskStatus(locked.status) is TaskStatus.paused:
        # Ruling P: a pause is pending, the worker is finishing its step
        # (for at most the pause grace). Neither applying under it nor
        # storing over it is right; the dialog tries again in a moment. Only
        # a paused run: a flag left on any other is stale.
        raise ReprocessRefused(409, "pausing")
    expected = expected_options(locked)
    if base is not None and base != order_fingerprint(expected):
        raise ReprocessRefused(409, "settings_changed")
    recording = await repo.recording_for_task(locked.id)
    if recording is None:
        raise edit_lock.RunGone()
    await check_edit(
        repo, recording, locked, locked.user_id, options, start_stage, base=expected,
    )
    waiting = PendingEdit.of(locked)
    if waiting is not None:
        start_stage = min(start_stage, waiting.start_stage)
    if not holds_edit_for_worker(locked, pause_requested=False):
        # Stored first: applying swaps files before its commit. If the process
        # ends in between, the edit is applied again from the start, by the
        # worker's start or at the first step boundary after a Resume (vts-isid).
        edit_id = str(uuid.uuid4())
        stored = PendingEdit(options, start_stage, resend, edit_id).to_json()
        previous = locked.pending_edit
        locked.pending_edit = stored
        await session.commit()
        try:
            locked = await _editable_run(session, run_id, lock_token)
            # A worker's start may have applied it meanwhile: not twice.
            applied = _carries_edit(locked, edit_id)
            if not applied and not holds_edit_for_worker(locked, pause_requested=False):
                await apply_edit(
                    session, bus, locked, options=options, start_stage=start_stage,
                    resend=resend, lock_token=lock_token, settings=settings, edit_id=edit_id,
                )
                return True
        except Exception as exc:
            outcome = await _withdraw_edit(session, run_id, stored, previous)
            if outcome == "unknown":
                raise EditStored() from exc
            if outcome == "withdrawn" or isinstance(exc, RunBeingDeleted):
                raise
            logger.warning(
                "the edit of run %s failed here, but was applied", run_id, exc_info=True,
            )
            applied = True
        if applied:
            await _queue_applied_edit(session, bus, run_id, lock_token, settings=settings)
            return True
        # Taken by a worker meanwhile (its lock had expired): it applies it.
    else:
        stored = PendingEdit(options, start_stage, resend).to_json()
    locked.pending_edit = stored
    locked.edit_lock_token = None
    locked.edit_lock_until = None
    await session.commit()
    return False


class EditStored(ReprocessRefused):
    """The edit could not be applied now, and could not be withdrawn: it is
    applied when the run goes on, or at the worker's next start."""

    def __init__(self) -> None:
        super().__init__(409, "edit_stored")


def _carries_edit(run: Any, edit_id: str) -> bool:
    return (run.options or {}).get(EDIT_ID_KEY) == edit_id


async def _queue_applied_edit(
    session: AsyncSession, bus: Any, run_id: uuid.UUID, lock_token: uuid.UUID, *,
    settings: Any = None,
) -> None:
    """The dialog's edit was applied by a worker that had no run to go on with
    (`settle_pending_edit` keeps the status). The Start also meant "run it":
    release the dialog's lock and queue the run, as `apply_edit` does. A lock
    that is another dialog's by now keeps the run as it is. Commits."""
    from vts.services import edit_lock

    try:
        run = await Repo(session).lock_task(run_id)
        if run is None:
            raise edit_lock.RunGone()
        announced = None
        if run.edit_lock_token == lock_token:
            if TaskStatus(run.status) in _SETTLED_ON_RELEASE:
                await on_rerun_retry(session, run, settings=settings)
                async with unfinished_run_guard(session):
                    await Repo(session).set_task_status(run, TaskStatus.queued)
                    await session.flush()
                await bus.clear_cancel_request(run_id)
                await bus.clear_pause_request(run_id)
                announced = AnnouncedRun.of(run)
            run.edit_lock_token = None
            run.edit_lock_until = None
            run.paused_for_edit = False
        async with unfinished_run_guard(session):
            await session.commit()
    except Exception:
        try:
            await undo_failed_retry(session, run_id)
        except Exception:  # noqa: BLE001 - the next Retry puts the files back
            logger.exception("settling the files of run %s", run_id)
        raise
    try:
        await bus.notify_queued()
    except Exception:  # noqa: BLE001 - committed, and the worker polls
        logger.warning("applying an edit could not wake the worker", exc_info=True)
    if announced is not None:
        await announce_status(
            bus, announced, TaskStatus.queued.value, action="applying an edit",
        )


# How long a failed Start waits before each further try to withdraw its stored
# edit: the database may be back in a moment.
_WITHDRAW_PAUSES_S = (0.5, 1.0, 2.0)


async def _withdraw_edit(
    session: AsyncSession, run_id: uuid.UUID, stored: dict, previous: dict | None,
) -> Literal["withdrawn", "applied", "unknown"]:
    """An edit that failed, and is answered so, must not be applied later:
    what waited before it waits again. "applied" when the run carries the edit
    after all (a worker applied it, or its commit had gone through), "unknown"
    when the database could not be asked, and the edit is stored still."""
    for pause in (*_WITHDRAW_PAUSES_S, None):
        try:
            await session.rollback()
            locked = await Repo(session).lock_task(run_id)
            applied = locked is not None and _carries_edit(locked, stored[EDIT_ID_KEY])
            if locked is not None and locked.pending_edit == stored:
                locked.pending_edit = previous
            await session.commit()
            break
        except Exception:  # noqa: BLE001 - the edit's own failure is raised
            logger.warning("could not withdraw the failed edit of run %s", run_id, exc_info=True)
        if pause is None:
            return "unknown"
        await asyncio.sleep(pause)
    await _settle_dropped_edit(session, run_id)
    return "applied" if applied else "withdrawn"


async def _settle_dropped_edit(session: AsyncSession, run_id: uuid.UUID) -> None:
    """An edit will not be applied (again): its files are settled now, should
    they not be, so that the recording's page shows what its rows say.
    Best-effort, the run does not go on without it. Commits."""
    try:
        run = await Repo(session).lock_task(run_id)
        if run is not None:
            await settle_edit_files(session, run)
        await session.commit()
    except Exception:  # noqa: BLE001 - logged, tried again before the run goes on
        logger.exception("the files of run %s could not be put back", run_id)
        await session.rollback()


# The statuses a run a worker let go of keeps while its pending edit is
# applied (`settle_pending_edit`).
_SETTLED_ON_RELEASE = (TaskStatus.paused, TaskStatus.failed, TaskStatus.awaiting_input)


# `edit_refused` of an edit an internal error kept from being applied (a full
# disk, the database), beside the refusals' own reasons.
APPLY_FAILED = "apply_failed"


async def drop_pending_edit(
    session: AsyncSession, bus: Any, run_id: uuid.UUID, *, reason: str,
) -> None:
    """Clear the run's `pending_edit`, commit, and announce it (`task_status`
    with `edit_refused`: `reason`): the dialog that sent it was told 202, and
    its page must learn the edit did not happen. A run without a pending edit
    is left alone, and nothing is announced."""
    locked = await Repo(session).lock_task(run_id)
    if locked is None or not locked.pending_edit:
        await session.commit()
        return
    locked.pending_edit = None
    announced, status = AnnouncedRun.of(locked), TaskStatus(locked.status)
    await session.commit()
    await _settle_dropped_edit(session, run_id)
    logger.warning("dropping the reprocess dialog's edit of %s: %s", run_id, reason)
    await announce_status(
        bus, announced, status.value, action="dropping an edit", edit_refused=reason,
    )


async def apply_pending_edit(
    session: AsyncSession, bus: Any, run_id: uuid.UUID, *, settings: Any = None,
    requeue: bool | Callable[[PendingEdit], bool],
) -> Literal["applied", "dropped", "gone"] | None:
    """Apply the run's `pending_edit`, read under its lock, or drop it.

    `requeue` (`apply_edit`) may be decided from the edit itself, under that
    lock. Returns None when nothing is pending, "gone" when the run is.
    A refused edit is dropped with its reason. Any other failure drops it too
    (`APPLY_FAILED`), so a Retry of the run does not meet it again, and is
    raised. Commits in every case: the row lock is never left held.
    """
    locked = await Repo(session).lock_task(run_id)
    if locked is None or not locked.pending_edit:
        await session.commit()
        return "gone" if locked is None else None
    try:
        edit = PendingEdit.from_json(locked.pending_edit)
        await apply_edit(
            session, bus, locked,
            options=edit.options, start_stage=edit.start_stage, resend=edit.resend,
            settings=settings, requeue=requeue(edit) if callable(requeue) else requeue,
            edit_id=edit.edit_id,
        )
    except ReprocessRefused as exc:
        await session.rollback()
        await drop_pending_edit(session, bus, run_id, reason=exc.reason)
        return "dropped"
    except Exception:
        await session.rollback()
        await drop_pending_edit(session, bus, run_id, reason=APPLY_FAILED)
        raise
    return "applied"


async def settle_pending_edit(
    session: AsyncSession, bus: Any, run_id: uuid.UUID, *, settings: Any = None,
) -> str | None:
    """A worker let go of the run (reaped, or found at start-up): settle the
    edit it left pending. Commits. Returns "applied", "dropped" or None.

    - Marked for deletion: dropped and announced (`edit_refused`).
    - Paused (a user's pause after the Start, honoured by force when the
      step outlived the grace), failed or awaiting input (an edit stored in
      the gap before the worker wrote that status): applied, the status kept
      (`requeue=False`). A failed rerun is parked again afterwards: the
      apply brought its own results back (Retry continues), and while it is
      failed the recording shows its previous version.
    - Anything else (a plain cancel or a shutdown leaves it `running`):
      left, for the start-up requeue and the run's first boundary.
    """
    locked = await Repo(session).lock_task(run_id)
    if locked is None or not locked.pending_edit:
        await session.commit()
        return None
    if is_being_deleted(locked):
        await drop_pending_edit(session, bus, run_id, reason=RunBeingDeleted().reason)
        return "dropped"
    status = TaskStatus(locked.status)
    if status not in _SETTLED_ON_RELEASE:
        await session.commit()
        return None
    try:
        outcome = await apply_pending_edit(
            session, bus, run_id, settings=settings, requeue=False,
        )
    except Exception:  # noqa: BLE001 - one run must not stop the others
        logger.exception("applying the pending edit of %s failed; dropped", run_id)
        return "dropped"
    if outcome != "applied":
        return "dropped" if outcome == "dropped" else None
    if status is TaskStatus.failed:
        run = await session.get(Task, run_id)
        if run is not None and is_rerun(run):
            await on_rerun_failed(session, run, settings=settings)
    return "applied"


async def settle_paused_pending_edits(
    session: AsyncSession, bus: Any, *, settings: Any = None,
) -> list[uuid.UUID]:
    """At the worker's start: settle the edits left on paused, failed or
    awaiting-input runs that no worker holds (`settle_pending_edit`). Returns
    the ids of those applied."""
    candidates = (await session.scalars(
        select(Task.id)
        .where(Task.status.in_(_SETTLED_ON_RELEASE), Task.pending_edit.isnot(None))
        .order_by(Task.created_at)
    )).all()
    await session.commit()
    applied: list[uuid.UUID] = []
    for run_id in candidates:
        try:
            outcome = await settle_pending_edit(session, bus, run_id, settings=settings)
        except Exception:  # noqa: BLE001 - one run must not stop the others
            logger.exception("settling the pending edit of %s failed", run_id)
            await session.rollback()
            continue
        if outcome == "applied":
            applied.append(run_id)
    return applied

