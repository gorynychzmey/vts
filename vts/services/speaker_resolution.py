"""Saving a task's voice resolutions (who each SPEAKER_NN is).

One implementation for every caller: the web UI's speaker dialog
(`POST /api/tasks/{task_id}/speakers`) and the MCP Apps speaker view
(vts-vtma.6). The sequence carries hard-won fixes — the task row lock against
double clicks (prod 2026-10-11), the rollback of a fragment an earlier save of
the same label added (vts-3ij7), one commit for the registry writes so a
failure leaves nothing half-written, the transcript re-rendered with them and
re-indexed after — so it must not exist twice.

Errors are raised as HTTPException: both callers already turn those into
their own error shape (an HTTP status, an MCP tool error).
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from vts.services.recording_state import is_parked_rerun_options
from vts.api._helpers.artifact_store import recording_label_language
from vts.api._helpers.serialization import can_resolve_speakers_task
from vts.core.config import Settings
from vts.db.models import Recording, Task, TaskStatus
from vts.db.repo import Repo
from vts.pipeline.rerender import load_speaker_matches, rerender_transcript, resolve_noise_labels
from vts.pipeline.steps.base import run_in_thread
from vts.pipeline.steps.transcription import effective_language
from vts.services import task_status
from vts.services.diarization.merge import speaker_label_word, speaker_shares
from vts.services.indexing import chunks_to_index, index_committed
from vts.services.redis_bus import RedisBus
from vts.services.redis_outage import ask
from vts.services.voice_names_undo import (
    forget_transcript,
    is_committed,
    keep_transcript,
    settle_transcript,
)
from vts.services.voice_labels import voice_display_labels
from vts.services.reprocess import (
    PAUSE_WITHDRAWN_KEY,
    WORKER_HELD_STATUSES,
    FilesUnsettled,
    is_being_parked,
    settle_files_or_refuse,
    unfinished_run_guard,
)


logger = logging.getLogger(__name__)


# A fragment this close to one the person already has is that same fragment.
# Distinct fragments of one person never came closer than 0.17 in production
# (39 fragments, 12 people, 2026-11-18); re-embedding one clip lands near 0.
SAME_FRAGMENT_MAX_DISTANCE = 0.05


def _parse_id(field: str, value: str) -> uuid.UUID:
    """A client-supplied id, or the endpoint's 422 when it is not one."""
    try:
        return uuid.UUID(value)
    except ValueError:
        raise HTTPException(
            status_code=422, detail=f"{field} is not a valid id: {value!r}"
        ) from None


async def _continue_waiting_run(
    session: AsyncSession, repo: Repo, bus: RedisBus, task_id: uuid.UUID,
) -> bool:
    """Queue the run whose voices were just named, if it waits for them.
    Returns whether it was queued. Commits.

    Decided on the row read afresh under its lock: naming the voices has
    committed and released the lock, and a dialog left open in another tab may
    be saved on a run that goes on already. A run a worker holds must not read
    `queued`: an edit or a delete would be applied under the worker
    (vts-6ybt). The names are kept in any case."""
    run = await repo.lock_task(task_id)
    if (
        run is None
        or run.status != TaskStatus.awaiting_input
        or (run.options or {}).get("delete_requested")
    ):
        await session.commit()
        return False
    # Refused with RunInProgress should a newer run of the recording be
    # unfinished. The names are already committed.
    async with unfinished_run_guard(session):
        await repo.set_task_status(run, TaskStatus.queued)
        # As /api/tasks/resume does (vts-80i): neither a leftover pause nor a
        # leftover cancel may meet the run when it goes on. A cancel found here
        # is stale: a run being deleted is refused above. Last before the
        # commit: from the commit on a worker may take the run.
        #
        # Without an answer the run goes on all the same, as the names are
        # stored: the worker drops a leftover cancel itself, and a leftover
        # pause because the run says that it was withdrawn (vts-3we4).
        pause_gone = False
        try:
            await ask(bus.clear_cancel_request(task_id), always=True)
            await ask(bus.clear_pause_request(task_id))
            pause_gone = await ask(bus.is_pause_requested(task_id)) is False
        except Exception:  # noqa: BLE001 - logged
            logger.warning("could not withdraw the requests against %s", task_id, exc_info=True)
        if not pause_gone:
            await repo.merge_task_options(task_id, {PAUSE_WITHDRAWN_KEY: True})
        await session.commit()
    return True


async def _lock_run_with_newest(
    repo: Repo, user_id: uuid.UUID, task_id: uuid.UUID,
) -> tuple[Task | None, Task | None]:
    """The run, locked, and the newest run of its recording, locked too, when
    that is another one that stopped before its end: a failed rerun, say,
    whose recording shows the run before it again. The files are the newest
    run's to put in order (`settle_edit_files`).

    In id order, as an archive or a delete locks several runs of a recording.
    Whoever holds the newest one (a Retry, a failure) may write rows that name
    the other, so that must stay possible while this waits. A run a worker
    holds is left alone: its files were settled before its first step, and the
    lock would hold up the worker."""
    task = await repo.get_task_for_user(user_id, task_id)
    if task is None:
        return None, None
    newest = None
    if task.recording_id is not None:
        newest = await repo.latest_task_for_recording(user_id, task.recording_id)
    if newest is not None and (
        newest.id == task_id or not task_status.in_processing(newest.status)
        or newest.status in WORKER_HELD_STATUSES
    ):
        newest = None
    ids = {task_id} if newest is None else {task_id, newest.id}
    locked = {
        run_id: await repo.lock_task(run_id, may_be_named=True)
        for run_id in sorted(ids, key=str)
    }
    return locked[task_id], locked[newest.id] if newest is not None else None


async def _lock_settled(
    session: AsyncSession, repo: Repo, user_id: uuid.UUID, task_id: uuid.UUID,
) -> Task | None:
    """The run, locked, with the recording's files in order: 409
    `files_unsettled` when they cannot be. Not for a run whose recording shows
    its previous version, or is about to: the files are not its own then."""
    task, newest = await _lock_run_with_newest(repo, user_id, task_id)
    if task is None or is_parked_rerun_options(task.options) or is_being_parked(task):
        return task
    # Before anything is read from the recording's files: an edit that died
    # may have left another version's, and what is written over those is
    # lost when they are put back (vts-isid).
    try:
        await settle_files_or_refuse(session, task)
        if newest is not None:
            await settle_files_or_refuse(session, newest)
    except FilesUnsettled as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.reason) from exc
    return task


async def settle_voices(session: AsyncSession, user_id: uuid.UUID, task_id: uuid.UUID) -> None:
    """Before the voices of a run are shown or chosen from: what a Retry or an
    edit that died left there are another version's (vts-63dt). Commits."""
    await _lock_settled(session, Repo(session), user_id, task_id)
    await session.commit()


async def _lock_run_for_names(
    session: AsyncSession, repo: Repo, user_id: uuid.UUID, task_id: uuid.UUID,
    *, continue_task: bool,
) -> tuple[Task, Recording | None]:
    """The run whose voices are to be named and its recording (None for a
    legacy task without one), locked and read afresh, the files in order.
    Every refusal that depends on them. The runs first, then the recording,
    as every writer takes them."""
    task = await _lock_settled(session, repo, user_id, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    # From here to the commit nobody else replaces the files or the bindings:
    # a restore, a start and an edit write the recording's row first.
    recording_id = await repo.recording_id_for_task(task_id)
    recording = await repo.lock_recording(recording_id) if recording_id is not None else None
    if not can_resolve_speakers_task(task):
        raise HTTPException(status_code=409, detail="cannot_resolve_speakers")
    if continue_task and (task.options or {}).get("delete_requested"):
        # The run's delete was requested: it is not queued again (vts-6ybt).
        raise HTTPException(status_code=409, detail="being_deleted")
    if is_parked_rerun_options(task.options) or is_being_parked(task):
        # A failed rerun whose recording is back at its previous version, or on
        # its way there: the voices on disk are the previous version's, not this
        # run's, and it continues only through Retry, which first brings its own
        # results back (vts-6ybt). Queued from here it would run over the old ones.
        raise HTTPException(status_code=409, detail="not_current_run")
    if recording is not None and not repo.is_current_run(
        recording, task, await repo.latest_task_for_recording(user_id, recording.id),
    ):
        # The files are another run's, or will be: a restore still to come
        # would take the names with it.
        raise HTTPException(status_code=409, detail=VOICES_CHANGED)
    return task, recording


# The results are others than those the user named the voices of.
VOICES_CHANGED = "voices_changed"


@dataclass(frozen=True)
class _Clip:
    path: Path
    audio: bytes | None  # None: the file is missing
    duration_sec: float


@dataclass(frozen=True)
class _Voices:
    """What the embeddings of a save are computed from. Two that are equal
    were read from the same results. `clips` are those of the voices asked
    for; one without any is missing."""

    diarization: bytes
    previews: bytes
    embedding_model: str
    clips: dict[str, _Clip]


def _read_voices(artifact_dir: str, labels: Iterable[str]) -> _Voices:
    """Blocking."""
    outputs = Path(artifact_dir) / "outputs"

    def _read(name: str) -> bytes:
        path = outputs / name
        return path.read_bytes() if path.exists() else b""

    diarization, previews = _read("diarization.json"), _read("speaker_previews.json")
    model = (json.loads(diarization) if diarization else {}).get("embedding_model", "") or ""
    listed = json.loads(previews) if previews else {}
    clips = {}
    for label in labels:
        if listed.get(label):
            clip = listed[label][0]
            path = Path(clip["path"])
            clips[label] = _Clip(
                path, path.read_bytes() if path.exists() else None,
                float(clip["end"]) - float(clip["start"]),
            )
    return _Voices(diarization, previews, model, clips)


def _clip_to_add(voices: _Voices, label: str) -> _Clip:
    """The clip a voice's new fragment is made from, or a 422."""
    if not voices.embedding_model:
        raise HTTPException(
            status_code=422,
            detail=(
                "cannot add voice fragment: task has no embedding model "
                "(diarization.json missing or incomplete)"
            ),
        )
    clip = voices.clips.get(label)
    if clip is None:
        raise HTTPException(
            status_code=422,
            detail=f"No preview fragment available for speaker_label {label!r}",
        )
    if clip.audio is None:
        raise HTTPException(
            status_code=422, detail=f"Preview fragment file missing: {clip.path}",
        )
    return clip


async def _embed(diarization: Any, voices: _Voices) -> dict[str, list[float]]:
    """One remote call per voice, so no lock may be held."""
    embeddings = {}
    for label, clip in voices.clips.items():
        try:
            embeddings[label] = await diarization.embed(clip.path)
        except FileNotFoundError as exc:
            # It was there under the lock: other results have taken its place.
            raise HTTPException(status_code=409, detail=VOICES_CHANGED) from exc
    return embeddings


async def _settle_failed_save(
    session: AsyncSession, task_id: uuid.UUID, recording_id: uuid.UUID | None,
    artifact_dir: str, decision_id: uuid.UUID | None,
) -> bool:
    """A save raised after it began to write the transcript: put back what the
    rows describe. Returns whether it was committed all the same (the
    connection broke after the server had committed); the lock waits for a
    commit the server is still working on. When any of this fails, the copy
    stays for whoever uses the files next. Commits.

    Told by the row of its own `decision_id`, not by the copies: another save
    may have settled this one's meanwhile, and left its own there. Replaced by
    another save it was saved all the same; its row is gone only when a version
    came back or a new run began, and then so are its names."""
    committed = False
    try:
        await session.rollback()
        repo = Repo(session)
        locked = await (
            repo.lock_recording(recording_id) if recording_id is not None
            else repo.lock_task(task_id)
        )
        if locked is not None:
            committed = decision_id is not None and await is_committed(session, decision_id)
            await settle_transcript(session, artifact_dir)
        await session.commit()
    except Exception:  # noqa: BLE001 - logged, the save's own failure is raised
        logger.exception("the transcript in %s could not be settled", artifact_dir)
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001 - logged above
            pass
    return committed


async def resolve_task_speakers(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    task_id: uuid.UUID,
    resolutions: Iterable[Any],
    continue_task: bool,
    redis: Redis,
    settings: Settings,
    diarization: Any,
) -> dict[str, str]:
    """Apply `resolutions` (VoiceResolution-shaped objects) to the task's
    voices and return {speaker_label: "resolved"}."""
    results, _queued = await resolve_and_continue(
        session, user_id=user_id, task_id=task_id, resolutions=resolutions,
        continue_task=continue_task, redis=redis, settings=settings, diarization=diarization,
    )
    return results


async def resolve_and_continue(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    task_id: uuid.UUID,
    resolutions: Iterable[Any],
    continue_task: bool,
    redis: Redis,
    settings: Settings,
    diarization: Any,
) -> tuple[dict[str, str], bool]:
    """`resolve_task_speakers`, and whether the run was really queued: false
    when continuing was not asked for, or the run was not waiting."""
    repo = Repo(session)
    resolutions = list(resolutions)
    # The voices whose clip becomes a fragment of a person.
    to_embed = [
        res.speaker_label for res in resolutions
        if res.add_fragment and res.action != "leave_anonymous"
    ]
    # Embedded first, with nothing locked: a remote call per voice, for as long
    # as which a Retry, an edit, an archive or a delete of the recording would
    # wait (vts-63dt). What it was computed from is compared below.
    embedded = None
    embeddings: dict[str, list[float]] = {}
    if to_embed:
        task, _recording = await _lock_run_for_names(
            session, repo, user_id, task_id, continue_task=continue_task,
        )
        embedded = await run_in_thread(_read_voices, task.artifact_dir, to_embed)
        for label in to_embed:
            _clip_to_add(embedded, label)
        await session.commit()
        embeddings = await _embed(diarization, embedded)

    # Locked, so two saves of the SAME task run one after the other. Everything
    # below is read-then-write: find the prior decision's fragment and delete
    # it, then add a new one; upsert the recording row. Interleaved, both saves
    # read the same "before" and both write — prod 2026-10-11, a save that took
    # ~11 s with no feedback was clicked four times, and every voice of that
    # task ended up with 3–4 identical fragments. With an empty recording slot
    # the same overlap fails outright on uq_recordings_source_task. The lock is
    # released by the first commit below, by which point the fragments are
    # written, so the waiting save sees them and replaces rather than adds.
    task, recording = await _lock_run_for_names(
        session, repo, user_id, task_id, continue_task=continue_task,
    )
    artifact_dir = task.artifact_dir
    voices = await run_in_thread(_read_voices, artifact_dir, to_embed)
    if embedded is not None and voices != embedded:
        raise HTTPException(status_code=409, detail=VOICES_CHANGED)
    embedding_model = voices.embedding_model
    # The bindings belong to the recording the task produced, so they outlive
    # the task (vts-0ze3). A legacy task without a recording passes None.
    recording_id = recording.id if recording is not None else None

    # Everything below runs on the ONE request-scoped `session` and is
    # committed exactly once at the end (or not at all, on error) — a
    # partial write here would leave the registry with a speaker missing
    # its fragment, or a fragment attributed to the wrong voice.
    results: dict[str, str] = {}
    decision_id: uuid.UUID | None = None
    for res in resolutions:
        speaker_id: uuid.UUID | None = None

        if res.action == "bind_new":
            if not res.new_name or not res.new_name.strip():
                raise HTTPException(status_code=422, detail="new_name is required for bind_new")
            sp = await repo.create_speaker(user_id, res.new_name.strip())
            speaker_id = sp.id
        elif res.action == "bind_existing":
            if not res.speaker_id:
                raise HTTPException(status_code=422, detail="speaker_id is required for bind_existing")
            sp = await repo.get_speaker(user_id, _parse_id("speaker_id", res.speaker_id))
            if sp is None:
                raise HTTPException(status_code=404, detail=f"Speaker not found: {res.speaker_id}")
            speaker_id = sp.id
        elif res.action == "accept_auto":
            if not res.speaker_id:
                raise HTTPException(status_code=422, detail="speaker_id is required for accept_auto")
            sp = await repo.get_speaker(user_id, _parse_id("speaker_id", res.speaker_id))
            if sp is None:
                raise HTTPException(status_code=404, detail=f"Speaker not found: {res.speaker_id}")
            speaker_id = sp.id
        elif res.action == "leave_anonymous":
            speaker_id = None
        else:
            raise HTTPException(status_code=422, detail=f"Unknown action: {res.action}")

        voice_sample_id: uuid.UUID | None = None
        if res.voice_sample_id:
            # Without add_fragment this id is stored on the decision as sent,
            # so it must name one of this user's own fragments.
            voice_sample_id = _parse_id("voice_sample_id", res.voice_sample_id)
            if await repo.get_voice_sample(user_id, voice_sample_id) is None:
                raise HTTPException(
                    status_code=404, detail=f"Voice sample not found: {res.voice_sample_id}"
                )

        # Rollback: if this label was previously resolved (in an earlier
        # save of this same awaiting_input dialog) and that decision added a
        # fragment, drop it before this save adds its own. Only ever touches
        # a fragment this same task added (source_task_id == task_id is
        # implicit: record_decision below always writes this task_id as
        # source_task_id, so any voice_sample_id on a decision scoped to
        # this task_id was added by this task). Fragments predating this
        # task are never looked at here.
        #
        # Deliberately NOT conditioned on the speaker having changed
        # (vts-3ij7). The SPA resubmits the whole resolutions set, so
        # re-saving the dialog after editing some OTHER label replays this
        # one unchanged — same speaker, add_fragment still true. Rolling
        # back only on a rebind left the previous sample in place and added
        # a second one from the same clip: the speaker accumulates a
        # duplicate fragment per re-save, and the older one is orphaned
        # (no decision row references it any more, so a later rebind cannot
        # clean it up either). Both branches want the prior sample gone: on
        # a rebind it is attributed to the wrong voice, on a re-save it is
        # about to be superseded by an identical one.
        prior = await repo.find_prior_decision_sample(user_id, task_id, res.speaker_label)
        if prior is not None:
            _prior_speaker_id, prior_voice_sample_id = prior
            # Never delete a sample this save is going to keep referencing:
            # a client that echoes back the voice_sample_id from a previous
            # save (rather than asking for a new fragment) is pointing at a
            # row that must survive.
            if prior_voice_sample_id is not None and prior_voice_sample_id != voice_sample_id:
                # Only a fragment this task added is this task's to roll back:
                # a decision can also point at a fragment another recording
                # contributed (see the duplicate check below).
                prior_sample = await repo.get_voice_sample(user_id, prior_voice_sample_id)
                if prior_sample is not None and prior_sample.source_task_id == task_id:
                    await repo.delete_voice_sample(user_id, prior_voice_sample_id)

        if res.add_fragment and speaker_id is not None:
            clip = _clip_to_add(voices, res.speaker_label)
            embedding = embeddings[res.speaker_label]
            # The same clip again — the same file run as a new task, typically
            # after the old one was deleted — is the fragment this person
            # already has: point the decision at it instead of storing a copy
            # every later match would count twice.
            existing = await repo.nearest_voice_sample(speaker_id, embedding, embedding_model)
            if existing is not None and existing[1] <= SAME_FRAGMENT_MAX_DISTANCE:
                voice_sample_id = existing[0].id
            else:
                sample = await repo.add_voice_sample(
                    speaker_id=speaker_id,
                    embedding=embedding,
                    embedding_model=embedding_model,
                    audio=clip.audio,
                    audio_format="wav",
                    duration_sec=clip.duration_sec,
                    source_task_id=task_id,
                    source_recording_id=recording_id,
                )
                voice_sample_id = sample.id

        decision = await repo.record_decision(
            user_id=user_id,
            source_task_id=task_id,
            recording_id=recording_id,
            speaker_label=res.speaker_label,
            speaker_id=speaker_id,
            voice_sample_id=voice_sample_id,
            distance=res.distance,
            embedding_model=embedding_model,
            outcome=res.outcome,
            is_noise=res.is_noise,
        )
        decision_id = decision.id
        results[res.speaker_label] = "resolved"

    try:
        # Without a decision there is nothing to undo: the transcript is
        # rendered from rows that are committed already.
        if decision_id is not None:
            await keep_transcript(artifact_dir, decision_id)
        language = effective_language(
            task.options if isinstance(task.options, dict) else {},
            {"outputs": Path(artifact_dir) / "outputs"},
        )
        await rerender_transcript(task, session, language=language)
        # The corpus index describes the text before (vts-twe7). What replaces
        # it is read here, where the text is this save's.
        to_index = await chunks_to_index(session, task, settings)
        await session.commit()
    except BaseException as exc:
        committed = await _settle_failed_save(
            session, task_id, recording_id, artifact_dir, decision_id,
        )
        if not committed or not isinstance(exc, Exception):
            raise
        logger.warning("the commit of a save of task %s raised after it went through", task_id,
                       exc_info=True)
    if decision_id is not None:
        await forget_transcript(artifact_dir, decision_id)

    # The names are committed. What is left to do for them must not depend on
    # each other's success.
    queued, failure = False, None
    try:
        queued = await _announce_and_continue(
            session, repo, RedisBus(redis, settings), user_id, task_id,
            continue_task=continue_task,
        )
    except Exception as exc:  # noqa: BLE001 - raised below, once the text is indexed
        await session.rollback()
        failure = exc
    # Last, a remote call per 32 passages: with nothing locked, no transaction
    # open and the run on its way (vts-63dt). Until it is done a search may
    # still find a voice marked as noise.
    if to_index is not None:
        await index_committed(session, to_index, settings)
    if failure is not None:
        raise failure
    return results, queued


async def _announce_and_continue(
    session: AsyncSession, repo: Repo, bus: RedisBus, user_id: uuid.UUID, task_id: uuid.UUID,
    *, continue_task: bool,
) -> bool:
    # Universal "transcript is whole again" signal (vts-at8): resolve/save
    # re-rendered the transcript with new speaker names / noise flags, so
    # the recording page and any other SPA tab re-fetch it live. Mirrors the
    # event MergeTranscriptStep fires on first assembly.
    await bus.publish_event(
        user_id=str(user_id),
        task_id=str(task_id),
        event="transcript_updated",
        data={"task_id": str(task_id)},
    )
    queued = bool(continue_task) and await _continue_waiting_run(session, repo, bus, task_id)
    if queued:
        await bus.notify_queued()
    return queued


async def speaker_matches_view(
    repo: Repo, user_id: uuid.UUID, task: Any
) -> dict[str, Any] | None:
    """The task's speaker_matches.json as the speaker dialogs show it, or None
    when there is none.

    Shared by GET /api/tasks/{task_id}/speaker-matches and the MCP speaker
    view, so both show the same decisions, display labels and current names.
    """
    outputs = Path(task.artifact_dir) / "outputs"
    path = outputs / "speaker_matches.json"
    if not path.exists():
        return None
    try:
        matches = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(matches, dict):
        return None

    # Enrich each match with (a) the operator's LATEST saved decision, so a
    # reopened dialog shows the real binding rather than the stale auto-match
    # (bug #1), and (b) a display_label numbered exactly like the stored
    # transcript text (bug #2, vts-0ze3): the transcript's voices first, then
    # voices it left out (marginal or noise) in diarization order — see
    # voice_display_labels. Both are additive — existing fields are untouched.
    # The recording's decisions, whichever run saved them (vts-6ybt).
    decisions = (
        await repo.decisions_for_recording(user_id, task.recording_id)
        if task.recording_id is not None else {}
    )

    language = effective_language(
        task.options if isinstance(task.options, dict) else {},
        {"outputs": outputs},
    )
    display = voice_display_labels(
        outputs, speaker_label_word(language), extra_labels=matches.keys()
    )

    # Candidate names were frozen into speaker_matches.json at match time, so
    # a person renamed since then would render under the stale name. Reconcile
    # each candidate against the live registry (as decided_name already is),
    # so the dialog always shows the current name. A candidate whose person
    # was deleted is dropped from the live map and keeps its stored name.
    live_names = {
        str(speaker.id): speaker.name
        for speaker in await repo.list_speakers(user_id)
    }

    for label, entry in matches.items():
        if not isinstance(entry, dict):
            continue
        for candidate in entry.get("candidates") or []:
            if not isinstance(candidate, dict):
                continue
            current = live_names.get(str(candidate.get("speaker_id")))
            if current is not None:
                candidate["name"] = current
        decision = decisions.get(label)
        entry["decided_speaker_id"] = decision["speaker_id"] if decision else None
        entry["decided_name"] = decision["name"] if decision else None
        entry["decided_is_noise"] = decision["is_noise"] if decision else None
        entry["display_label"] = display.get(label, label)

    return matches


def preview_clip_path(artifact_dir: str | None, speaker_label: str, index: int) -> Path | None:
    """The `index`-th preview clip of a voice, or None.

    SECURITY: the path comes out of speaker_previews.json, so it is checked to
    resolve inside this artifact directory's outputs before anything serves
    it — a defence against a tampered json or traversal through the label or
    index. Shared by the task route (web dialog) and the signed recording
    route (MCP speaker view).
    """
    if not artifact_dir:
        return None
    outputs_dir = Path(artifact_dir) / "outputs"
    previews_path = outputs_dir / "speaker_previews.json"
    try:
        previews = json.loads(previews_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(previews, dict):
        return None
    clips = previews.get(speaker_label)
    if not isinstance(clips, list) or index < 0 or index >= len(clips):
        return None
    raw = clips[index].get("path") if isinstance(clips[index], dict) else None
    if not raw:
        return None
    resolved = Path(raw).resolve()
    if not resolved.is_relative_to(outputs_dir.resolve()) or not resolved.is_file():
        return None
    return resolved


def preview_counts(artifact_dir: str | None) -> dict[str, int]:
    """How many preview clips each voice has, for a view to offer them."""
    if not artifact_dir:
        return {}
    try:
        previews = json.loads(
            (Path(artifact_dir) / "outputs" / "speaker_previews.json").read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(previews, dict):
        return {}
    return {str(k): len(v) for k, v in previews.items() if isinstance(v, list)}



def _speaker_segments(outputs: Path) -> list[dict[str, Any]]:
    """Segments (start/end/speaker) naming a speaker, in time order.

    `diarization.json` is the source of truth; a recording archived before the
    archive kept it only has `transcript.json` entries, which carry the same
    three keys.
    """
    def usable(items: Any) -> list[dict[str, Any]]:
        out = []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or item.get("speaker") is None:
                continue
            try:
                float(item["start"]), float(item["end"])
            except (KeyError, TypeError, ValueError):
                continue
            out.append(item)
        return out

    for name, key in (("diarization.json", "segments"), ("transcript.json", "entries")):
        try:
            payload = json.loads((outputs / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        segments = usable(payload.get(key) if isinstance(payload, dict) else None)
        if segments:
            return segments
    return []


async def recording_speakers_view(repo: Repo, user_id: uuid.UUID, recording: Recording) -> dict:
    """The recording page's speakers column: who spoke, how much, under which
    name. Built from the recording alone, so it answers the same after the
    task that produced it is gone."""
    outputs = Path(str(recording.artifact_dir or "")) / "outputs"
    segments = _speaker_segments(outputs)
    if not segments:
        return {"diarized": False, "speakers": []}
    shares = speaker_shares(segments)
    # Numbered (and ordered) like the stored transcript text, so a row reads
    # the same "Speaker N" as that voice's transcript blocks (vts-0ze3).
    diarized = [s["speaker"] for s in segments]
    labels = voice_display_labels(
        outputs,
        speaker_label_word(recording_label_language(recording)),
        extra_labels=diarized,
    )
    decisions = await repo.decisions_for_recording(user_id, recording.id)
    # The transcript's rule (rerender_transcript): the operator's decisions
    # when any exist, otherwise the auto-suggestion in speaker_matches.json —
    # a recording still waiting for a human has no decisions (vts-c5g9).
    noise = resolve_noise_labels(
        load_speaker_matches(outputs),
        {label for label, d in decisions.items() if d["is_noise"]},
        has_decisions=bool(decisions),
    )
    speakers = [
        {
            "label": label,
            "display_label": display,
            # The latest decision's person, None when it binds nobody or the
            # person was deleted (the `speaker_names_for_recording` rule).
            "name": decisions.get(label, {}).get("name"),
            "share": shares.get(label),
            "is_noise": label in noise,
            "order": order,
        }
        for order, (label, display) in enumerate(
            (label, display) for label, display in labels.items() if label in diarized
        )
    ]
    return {"diarized": True, "speakers": speakers}


async def unresolved_voices_by_task(
    repo: Repo,
    user_id: uuid.UUID,
    tasks: Iterable[Any],
    recordings: dict[uuid.UUID, Recording],
) -> dict[uuid.UUID, int]:
    """How many voices still lack a name, per task waiting on the speaker dialog.

    The one source of a task payload's `unresolved_voices`: the list and every
    single-task payload (GET/PATCH /api/tasks/{id}) call this, so a live row
    refresh keeps the "(N)" the list showed. Only rows waiting on the speaker
    dialog pay for the speakers view; `recordings` maps task id → recording.
    """
    unresolved: dict[uuid.UUID, int] = {}
    for task in tasks:
        recording = recordings.get(task.id)
        if (
            recording is None
            or task.status != TaskStatus.awaiting_input
            or task.awaiting_step != "match_speakers"
        ):
            continue
        speakers = (await recording_speakers_view(repo, user_id, recording))["speakers"]
        unresolved[task.id] = sum(
            1 for s in speakers if s["name"] is None and not s["is_noise"]
        )
    return unresolved
