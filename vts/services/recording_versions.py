"""Versions of a recording's results (vts-6ybt).

Before a reprocess run replaces anything, the recording's current results are
copied into `<artifact_dir>/versions/<id>/`. If the run fails or is cancelled,
the version is restored, so the recording shows the previous results whole
rather than a mix of two runs.

A version holds:

- the files the recording owns (`RECORDING_OWNED_RELPATHS`, the prompt results
  directory, and wherever the recording's path columns point inside its
  directory), plus the clean-text intermediates the summary was built from,
  at their relative paths;
- `decisions.json`: the recording's speaker bindings, every column, ids kept,
  because voice samples and the player name speakers through them;
- `asr.json`, only when asked: the ASR segments as a field header plus one
  array per row. `payload` is stored next to `raw_json`: a decomposed row's
  `raw_json` is empty and its word data lives only in `payload`;
- `manifest.json`: the recording's columns that point at those results.

A version is built under `.tmp-<id>` and renamed into place once its manifest
is written, so a numbered directory with a manifest is always complete.
Directories without one are leftovers of an interrupted snapshot and are not
versions. Nor is a `.removed-<id>`: a version whose removal
(`versions_retention`) has not finished.

The working audio in a version goes as soon as no run may need it: its
manifest then has `audio_dropped` and no longer lists those files. Restoring
such a version works, and the next run makes the audio again from the source.

Copying the files of a long recording takes a while: it runs in a thread,
which a cancelled caller waits for (`run_in_thread`).

A version goes once it is old enough, unless a run may still need it. So a
finished run's `base_version` may name one that is gone: whatever reads it for
such a run must do without.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import shutil
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, delete, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from vts.api._helpers.artifact_store import (
    CLEAN_TEXT_RELPATHS,
    RECORDING_OWNED_DIR,
    RECORDING_OWNED_RELPATHS,
    WINDOW_TEXT_GLOB,
    _load_transcript_entries,
    is_restoring,
    restoring_path,
    stage_version_files,
)
from vts.api._helpers.base import _is_path_within
from vts.db.models import (
    AsrSegment,
    MatchDecision,
    RecordingState,
    Speaker,
    Task,
    TranscriptChunk,
    VoiceSample,
)
from vts.db.repo import Repo
from vts.pipeline.steps.base import run_in_thread
from vts.services.reprocess_stages import Stage
from vts.services.voice_names_undo import TRANSCRIPT_FILES, undo_copies

logger = logging.getLogger(__name__)

VERSIONS_DIR = "versions"
_TMP_PREFIX = ".tmp-"
REMOVED_PREFIX = ".removed-"
_MANIFEST = "manifest.json"
_DECISIONS = "decisions.json"
_ASR = "asr.json"
_ID_PATTERN = re.compile(r"^(\d{3,})-")

# What reading a version raises when the version itself is damaged: a file of
# it is gone, or is not what it was. Trying again cannot help. Any other
# OSError (a full disk, an I/O error) may pass.
VERSION_LOST = (FileNotFoundError, NotADirectoryError, ValueError)

ASR_FIELDS: tuple[str, ...] = (
    "segment_index", "start_sec", "end_sec", "text", "raw_json", "payload", "task_id",
)

# A decision's references that may have been deleted since the snapshot. The
# database would have set them NULL (ON DELETE SET NULL), so restore does too.
_DECISION_REFS: dict[str, type] = {
    "source_task_id": Task,
    "speaker_id": Speaker,
    "voice_sample_id": VoiceSample,
}

PATH_COLUMNS = ("transcript_path", "summary_path", "redacted_path")


def _versions_root(recording: Any) -> Path:
    return Path(recording.artifact_dir) / VERSIONS_DIR


def _owned_files(recording: Any) -> list[str]:
    """Relative paths of the files the recording owns right now."""
    root = Path(recording.artifact_dir)
    if not root.is_dir():
        return []
    root_resolved = root.resolve()
    found: set[str] = set()

    def keep(path: Path) -> None:
        if (
            not path.is_file() or is_restoring(path)
            or not _is_path_within(root_resolved, path)
        ):
            return
        rel = path.resolve().relative_to(root_resolved).as_posix()
        # A version never contains another version.
        if rel.split("/", 1)[0] != VERSIONS_DIR:
            found.add(rel)

    for rel in RECORDING_OWNED_RELPATHS + CLEAN_TEXT_RELPATHS:
        keep(root / rel)
    for path in root.glob(WINDOW_TEXT_GLOB):
        keep(path)
    results = root / RECORDING_OWNED_DIR
    if results.is_dir():
        for path in results.rglob("*"):
            keep(path)
    stored = [getattr(recording, column, None) for column in PATH_COLUMNS]
    stored += [
        entry.get("path")
        for entry in (recording.prompt_results or [])
        if isinstance(entry, dict)
    ]
    for raw in stored:
        if raw:
            keep(Path(raw))
    return sorted(found)


def _next_version_id(recording: Any) -> str:
    """`NNN-<UTC timestamp>`, NNN one above the highest existing number.

    Numbered rather than timestamp-only: two snapshots within one second still
    get distinct, ordered ids. Only complete versions count; a temporary or
    manifest-less directory is an interrupted snapshot.
    """
    highest = 0
    root = _versions_root(recording)
    if root.is_dir():
        for child in root.iterdir():
            match = _ID_PATTERN.match(child.name)
            if match and (child / _MANIFEST).is_file():
                highest = max(highest, int(match.group(1)))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    return f"{highest + 1:03d}-{stamp}"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _to_json(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _decision_from_json(row: dict[str, Any]) -> dict[str, Any]:
    """A stored decision back into column values, by each column's type."""
    out: dict[str, Any] = {}
    for column in MatchDecision.__table__.columns:
        if column.name not in row:
            continue
        value = row[column.name]
        if value is not None:
            if isinstance(column.type, PG_UUID):
                value = uuid.UUID(value)
            elif isinstance(column.type, DateTime):
                value = datetime.fromisoformat(value)
        out[column.name] = value
    return out


async def _existing_ids(session: AsyncSession, model: type, ids: set[uuid.UUID]) -> set[uuid.UUID]:
    if not ids:
        return set()
    rows = await session.scalars(select(model.id).where(model.id.in_(ids)))
    return set(rows.all())


def _stage_files(recording: Any, stage_spec: dict | None) -> list[str]:
    """The files a run from `stage_spec["start_stage"]` replaces or rewrites
    (`stage_version_files`), as they exist now. Empty without a spec."""
    if not isinstance(stage_spec, dict) or not stage_spec.get("start_stage"):
        return []
    return stage_version_files(
        Path(recording.artifact_dir),
        Stage(stage_spec["start_stage"]),
        prompts_to_compute=set(stage_spec.get("prompts") or []),
        keep_prompts=set(stage_spec.get("keep_prompts") or []),
    )


async def snapshot_version(
    session: AsyncSession, recording: Any, *, reason: str, include_asr: bool,
    stage_spec: dict | None = None, moved_in: frozenset[str] = frozenset(),
    run_id: Any = None, publish: bool = True,
) -> str:
    """Copy the recording's current results into a new version. Returns its id.

    With `stage_spec` (`{"start_stage": ..., "prompts": [...]}`, the run the
    version is made for), the version also holds every existing file such a
    run replaces or rewrites, derived ones included, and restoring it removes
    the current ones first.

    `moved_in` are relpaths the caller moves into the version itself (the
    files a run clears): listed, not copied, so a run's start does not hold
    two copies of its media. The caller moves them into the temporary
    directory (`pending_version_dir`) with `publish=False`, then publishes
    the version (`publish_version`): a version's manifest never lists a file
    the version does not hold. The manifest records `run_id` and `moved_in`
    with `pending_move`, so a start that died after moving the files can be
    found and undone (`reprocess.recover_interrupted_starts`);
    `settle_version` clears it once the run is committed.

    Only reads the database; the caller decides what the run then replaces.
    Built under a temporary name and renamed once complete: a failure on the
    way leaves no version, and the temporary directory is removed.
    """
    version_id = _next_version_id(recording)
    final = _versions_root(recording) / version_id
    target = pending_version_dir(recording, version_id)
    target.mkdir(parents=True, exist_ok=False)
    try:
        await _fill_version(
            session, recording, target, reason=reason, include_asr=include_asr,
            stage_spec=stage_spec, moved_in=moved_in, run_id=run_id,
        )
        if publish:
            target.rename(final)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    return version_id


def pending_version_dir(recording: Any, version_id: str) -> Path:
    """Where a version is built until it is published."""
    return _versions_root(recording) / f"{_TMP_PREFIX}{version_id}"


def is_unpublished_version_dir(directory: Path) -> bool:
    """Whether a directory under `versions/` is one still being built (or
    left behind by a build that died), not a published version."""
    return directory.name.startswith(_TMP_PREFIX)


def is_version_dir(directory: Path) -> bool:
    """Whether a directory under `versions/` has a published version's name:
    not one still being built, nor what is left of one being removed."""
    return _ID_PATTERN.match(directory.name) is not None


def version_number(version_id: str) -> int:
    """The number a version's id starts with; later versions have higher ones."""
    match = _ID_PATTERN.match(version_id)
    if match is None:
        raise ValueError(f"not a version id: {version_id!r}")
    return int(match.group(1))


def publish_version_dir(directory: Path) -> Path | None:
    """Rename an unpublished version directory into place. None when a
    version of that id already exists: the directory is then left as is."""
    final = directory.with_name(directory.name[len(_TMP_PREFIX):])
    if final.exists():
        return None
    directory.rename(final)
    return final


def publish_version(recording: Any, version_id: str) -> Path:
    """Rename a version built with `publish=False` into place."""
    final = _versions_root(recording) / version_id
    pending_version_dir(recording, version_id).rename(final)
    return final


def _write_manifest(directory: Path, manifest: dict) -> None:
    """Write a manifest whole or not at all: a partly written one would read
    as a broken version.

    On the disk before it takes the old one's place, so that a power cut does
    not leave an empty file under the name. The temporary name is this
    write's own; one that a process which died leaves behind is in no
    manifest, so nothing lists or restores it, and it goes with the version."""
    tmp = directory / f".{_MANIFEST}.{uuid.uuid4().hex}.tmp"
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(manifest, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(directory / _MANIFEST)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def _manifest_locked(directory: Path) -> Iterator[None]:
    """One change of a version's manifest at a time, whichever process makes
    it: of two that read it at once, one would write the other's change away.
    Held for a moment only, and gone with the process."""
    held = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        yield
    finally:
        os.close(held)


def _update_manifest(directory: Path, change: Callable[[dict], dict | None]) -> None:
    """Replace a published version's manifest by what `change` makes of it;
    None leaves it as it is. Blocking."""
    with _manifest_locked(directory):
        changed = change(_load_manifest(directory))
        if changed is not None:
            _write_manifest(directory, changed)


def _load_manifest(directory: Path) -> dict:
    manifest = json.loads((directory / _MANIFEST).read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError(f"the manifest of {directory.name} is not an object")
    return manifest


def settle_version(recording: Any, version_id: str) -> None:
    """The run a version was made for is committed: its moved files are the
    version's for good, and the recovery sweep must leave it alone."""
    settle_version_dir(_versions_root(recording) / version_id)


def settle_version_dir(directory: Path) -> None:
    _update_manifest(
        directory,
        lambda manifest: (
            {**manifest, "pending_move": False} if manifest.get("pending_move") else None
        ),
    )


def annotate_version(recording: Any, version_id: str, **entries: Any) -> None:
    """Set entries of a published version's manifest."""
    _update_manifest(
        _versions_root(recording) / version_id, lambda manifest: {**manifest, **entries},
    )


def drop_from_manifest(directory: Path, dropped: Callable[[str], bool]) -> None:
    """Take the files `dropped` names out of a published version's manifest
    and mark it `audio_dropped`. Before the files go: a manifest never lists
    one that is gone, as restoring removes the current files first."""
    def _without(manifest: dict) -> dict:
        return {
            **manifest,
            "files": [rel for rel in manifest["files"] if not dropped(rel)],
            "moved_in": [rel for rel in manifest.get("moved_in") or [] if not dropped(rel)],
            "audio_dropped": True,
        }

    _update_manifest(directory, _without)


def _copy_files(source: Path, target: Path, relpaths: list[str]) -> None:
    """Copy files into a version being built, at the same relpaths. Blocking."""
    for rel in relpaths:
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / rel, dest)


def _write_asr(path: Path, payload: dict) -> None:
    """Blocking."""
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


async def _fill_version(
    session: AsyncSession, recording: Any, target: Path, *, reason: str, include_asr: bool,
    stage_spec: dict | None, moved_in: frozenset[str] = frozenset(), run_id: Any = None,
) -> None:
    root = Path(recording.artifact_dir)

    files = sorted(set(_owned_files(recording)) | set(_stage_files(recording, stage_spec)))
    await run_in_thread(_copy_files, root, target, [rel for rel in files if rel not in moved_in])

    decisions = (await session.scalars(
        select(MatchDecision).where(MatchDecision.recording_id == recording.id)
    )).all()
    columns = [column.name for column in MatchDecision.__table__.columns]
    (target / _DECISIONS).write_text(
        json.dumps(
            [{name: _to_json(getattr(row, name)) for name in columns} for row in decisions],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    if include_asr:
        segments = await Repo(session).get_recording_segments(recording.id)
        payload = {
            "fields": list(ASR_FIELDS),
            "rows": [
                [_to_json(getattr(segment, name)) for name in ASR_FIELDS]
                for segment in segments
            ],
        }
        await run_in_thread(_write_asr, target / _ASR, payload)

    state = recording.state
    manifest = {
        "reason": reason,
        "created_at": datetime.now(UTC).isoformat(),
        "source_task_id": _to_json(recording.source_task_id),
        "state": state.value if isinstance(state, RecordingState) else state,
        "listed_at": _iso(recording.listed_at),
        "seen_at": _iso(recording.seen_at),
        "options": recording.options,
        "language": recording.language,
        "duration_sec": recording.duration_sec,
        "transcript_path": recording.transcript_path,
        "summary_path": recording.summary_path,
        "redacted_path": recording.redacted_path,
        "prompt_results": recording.prompt_results or [],
        "has_asr": bool(include_asr),
        "files": files,
        "stage": stage_spec,
        "run_id": _to_json(run_id),
        "moved_in": sorted(moved_in),
        "pending_move": bool(moved_in),
    }
    await run_in_thread(_write_manifest, target, manifest)


def version_manifest(recording: Any, version_id: str) -> dict:
    """The manifest of one of the recording's versions."""
    return _load_manifest(_versions_root(recording) / version_id)


async def restore_version(
    session: AsyncSession, recording: Any, version_id: str, *, settings: Any = None,
    before_swap: Callable[[], None] | None = None, lost_ok: bool = False,
) -> None:
    """Make a version the recording's current results again.

    Files, path columns, order, state, language, duration and speaker bindings
    come back; the ASR segments too when the version holds them. `seen_at` and
    `listed_at` are left alone: restoring does not make a recording New or move
    it in the library. The corpus is re-indexed from the restored transcript,
    so search answers from the same text the page shows; if re-indexing
    fails, the recording's corpus is emptied rather than left holding the
    replaced run's passages. The caller commits.

    **Precondition:** this overwrites the recording's current results, files
    and rows alike, without versioning them. A caller that may need them later
    (a failed run whose partial results a retry continues from) must call
    `snapshot_version` first.

    Order: every database write is flushed before any file is touched, so a
    rejected write leaves the files as they were. A failure while swapping the
    files raises before the caller commits, so the rows roll back; the files
    the swap already wrote are the version's, which is still on disk and can
    be restored again. `before_swap` is called between the two: a caller that
    must know later whether the files were touched leaves its mark there; it
    is called in a thread.

    With `lost_ok`, a version that is damaged (`VERSION_LOST`) gives back what
    it still has: what it lost stays as it is now, and is logged. Its manifest
    must be readable all the same, as nothing can be restored without.
    """
    source = _versions_root(recording) / version_id
    manifest = version_manifest(recording, version_id)
    root = Path(recording.artifact_dir)
    # Taken before the path columns change: what to remove is what the
    # recording owns now, not what the version owned, and what the run the
    # version was made for replaced or rewrote (a run's new preview clips must
    # not sit next to the restored preview index).
    current_files = sorted(
        set(_owned_files(recording)) | set(_stage_files(recording, manifest.get("stage")))
    )

    # Columns.
    raw_task = manifest.get("source_task_id")
    task_id = uuid.UUID(raw_task) if raw_task else None
    if task_id is not None and await session.get(Task, task_id) is None:
        task_id = None
    recording.source_task_id = task_id
    recording.state = RecordingState(manifest["state"])
    # Fresh objects, reassigned: a JSON column does not see in-place edits.
    options = manifest.get("options")
    recording.options = json.loads(json.dumps(options)) if options is not None else None
    recording.prompt_results = json.loads(json.dumps(manifest.get("prompt_results") or []))
    recording.language = manifest.get("language")
    recording.duration_sec = manifest.get("duration_sec")
    for column in PATH_COLUMNS:
        setattr(recording, column, manifest.get(column))
    await session.flush()

    # Speaker bindings, ids kept. Nothing references match_decisions, but
    # voice samples and the player name speakers through these exact rows.
    try:
        stored = json.loads((source / _DECISIONS).read_text(encoding="utf-8"))
        rows = [_decision_from_json(row) for row in stored]
    except VERSION_LOST:
        if not lost_ok:
            raise
        logger.exception("version %s lost its speaker bindings", version_id)
        rows = None
    if rows is not None:
        await _replace_decisions(session, recording, rows)

    # ASR segments, only when the version holds them. Inserted directly rather
    # than through add_asr_segment, which recomputes `payload` from `raw_json`
    # and would wipe a decomposed row's word data.
    if manifest.get("has_asr"):
        try:
            asr = json.loads((source / _ASR).read_text(encoding="utf-8"))
        except VERSION_LOST:
            if not lost_ok:
                raise
            logger.exception("version %s lost its transcription segments", version_id)
        else:
            await _replace_segments(session, recording, asr)

    if before_swap is not None:
        await run_in_thread(before_swap)
    await run_in_thread(_swap_files, root, source, current_files, manifest, lost_ok=lost_ok)

    await _reindex_restored(session, recording, settings)


async def _replace_decisions(session: AsyncSession, recording: Any, rows: list[dict]) -> None:
    for column, model in _DECISION_REFS.items():
        wanted = {row[column] for row in rows if row.get(column) is not None}
        present = await _existing_ids(session, model, wanted)
        for row in rows:
            if row.get(column) is not None and row[column] not in present:
                row[column] = None
    await session.execute(
        delete(MatchDecision).where(MatchDecision.recording_id == recording.id)
    )
    await session.flush()
    for row in rows:
        row["recording_id"] = recording.id
        session.add(MatchDecision(**row))
    await session.flush()


async def _replace_segments(session: AsyncSession, recording: Any, asr: dict) -> None:
    fields = asr["fields"]
    segments = [dict(zip(fields, row, strict=True)) for row in asr["rows"]]
    wanted = {uuid.UUID(s["task_id"]) for s in segments if s.get("task_id")}
    present = await _existing_ids(session, Task, wanted)
    await Repo(session).clear_asr_for_recording(recording.id)
    for segment in segments:
        seg_task = uuid.UUID(segment["task_id"]) if segment.get("task_id") else None
        session.add(AsrSegment(
            recording_id=recording.id,
            task_id=seg_task if seg_task in present else None,
            segment_index=segment["segment_index"],
            start_sec=segment["start_sec"],
            end_sec=segment["end_sec"],
            text=segment["text"],
            raw_json=segment.get("raw_json") or {},
            payload=segment.get("payload"),
        ))
    await session.flush()


def _swap_files(
    root: Path, source: Path, current_files: list[str], manifest: dict, *,
    lost_ok: bool = False,
) -> None:
    """The current owned set goes, the version's comes back. Blocking.

    Pages read these files meanwhile, so each one that the version holds too
    is replaced whole: copied beside it, then renamed over it. First goes what
    the version does not hold, which also makes room, and the unfinished
    copies of a swap whose process died.

    Doing it again, after it stopped anywhere, gives the same files.

    With `lost_ok`, a file the version should hold and lost is logged, and
    what lies in its place stays: there is nothing better to put there. A
    version that lost them all changes nothing."""
    files = manifest.get("files", [])
    lost = {rel for rel in files if is_gone(source / rel)} if lost_ok else set()
    if lost:
        logger.error("version %s lost %s", source.name, ", ".join(sorted(lost)))
        if lost.issuperset(files):
            return
    for path in _unfinished_copies(root):
        path.unlink(missing_ok=True)
    going = (set(current_files) | set(files)) - lost
    if all(rel in going or rel not in lost and is_gone(root / rel) for rel in TRANSCRIPT_FILES):
        # Of the transcript that goes: over the version's it would be wrong.
        # Of one that stays, it may be the only good copy.
        for path in undo_copies(root):
            path.unlink(missing_ok=True)
    for rel in set(current_files) - set(files):
        (root / rel).unlink(missing_ok=True)
    for rel in files:
        if rel in lost:
            continue
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        copy = restoring_path(dest)
        try:
            shutil.copy2(source / rel, copy)
            copy.replace(dest)
        finally:
            copy.unlink(missing_ok=True)


def is_gone(path: Path) -> bool:
    """Whether the file is certainly not there. `Path.is_file` says no as well
    when the disk only did not answer; here that is raised."""
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    return False


def _unfinished_copies(root: Path) -> list[Path]:
    """In the recording's own directories; a version's files never change."""
    return [
        path
        for child in (root.iterdir() if root.is_dir() else ())
        if child.is_dir() and child.name != VERSIONS_DIR
        for path in child.rglob("*") if is_restoring(path)
    ]


def restore_version_files(recording: Any, version_id: str, *, lost_ok: bool = False) -> None:
    """Put a version's files back, and nothing else: for a recording whose
    rows already are that version's (a rollback brought them back) while its
    files may not be. Removes what the recording owns by its current rows and
    what the version's stage set covers, then copies the version's files.
    Blocking: called in a thread, with a recording detached from its session
    (`reprocess._plain_row`).

    With `lost_ok`, a damaged version (`VERSION_LOST`) gives back what it
    still has, as in `restore_version`. Without its manifest, that is every
    file found in it, and nothing is removed: nobody can tell a file the
    version did not hold from one it lost."""
    source = _versions_root(recording) / version_id
    try:
        manifest = version_manifest(recording, version_id)
    except VERSION_LOST:
        if not lost_ok:
            raise
        logger.exception("version %s lost its manifest", version_id)
        _swap_files(
            Path(recording.artifact_dir), source, [], {"files": _held_files(source)},
            lost_ok=True,
        )
        return
    current_files = sorted(
        set(_owned_files(recording)) | set(_stage_files(recording, manifest.get("stage")))
    )
    _swap_files(
        Path(recording.artifact_dir), source, current_files, manifest, lost_ok=lost_ok,
    )


def _held_files(source: Path) -> list[str]:
    """The recording's files in a version whose manifest cannot say which:
    all but the version's own, which lie at its top."""
    return sorted(
        path.relative_to(source).as_posix() for path in source.rglob("*")
        if path.is_file() and path.parent != source
    )


async def _reindex_restored(session: AsyncSession, recording: Any, settings: Any) -> None:
    """Re-index the restored transcript, or empty the corpus if that fails.

    `reindex_recording` never raises: a failure rolls back its savepoint and
    leaves the previous chunks, which here are the replaced run's. Search must
    then show nothing rather than text the page no longer shows.
    """
    from vts.services.indexing import _embedding_model, reindex_recording

    if settings is None:
        from vts.core.config import get_settings

        settings = get_settings()
    if not _embedding_model(settings):
        # Indexing is off: nothing indexes this recording, now or later.
        return
    count = await reindex_recording(session, recording, settings)
    if count or not _has_text_to_index(recording):
        # Indexed, or nothing to index: a transcript without text (no
        # entries, or only blank ones) indexes to zero chunks, and
        # index_recording already removed the old ones.
        return
    await session.execute(
        delete(TranscriptChunk).where(TranscriptChunk.recording_id == recording.id)
    )
    await session.flush()
    logger.warning(
        "re-indexing recording %s after restoring a version failed; "
        "its corpus is empty until the next index",
        recording.id,
    )


def _has_text_to_index(recording: Any) -> bool:
    """Whether the recording's transcript makes at least one chunk: the same
    rule `index_recording` applies, so zero chunks from it means a failure."""
    from vts.services.chunking import chunk_entries

    try:
        return bool(chunk_entries(_load_transcript_entries(recording.artifact_dir)))
    except Exception:  # noqa: BLE001 - unreadable: treat as text whose index failed
        return True
