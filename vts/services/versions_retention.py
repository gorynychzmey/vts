"""Removing result versions, and first their audio (vts-wzoc).

Every reprocessing keeps the recording's previous results as a version
(`vts.services.recording_versions`), and Archive does not free them. A version
older than `versions_retention_days` is removed here, by the worker's daily
sweep. Its age is its manifest's `created_at`: how long it has existed.

The working audio in a version (`DERIVED_AUDIO_GLOBS`) goes earlier, whatever
the version's age and also with a retention of 0: when a run completes
(`drop_versions_audio`), else with the next sweep. It is large and made again
from the source, so it stays when the source is gone, unless the user archived
the recording: an archive frees its audio and ends its processing.

What is never removed:

- anything of a recording with a run that may still go back to it: an
  unfinished one (`PROCESSING_STATUSES`: a failure, a cancel and a Retry
  restore the run's versions), or a cancelled rerun that is not deleted yet,
  whose delete restores its base;
- a version still being built (`.tmp-*`) or whose start is not settled
  (`pending_move`): it may hold the only copy of the recording's files;
- a version whose age is not known: no readable manifest, or no valid
  `created_at`. It is logged;
- anything in a directory that another recording or task points at too.

A recording is decided on, and its files removed, under its row's lock, taken
with SKIP LOCKED: one in use is left for the next sweep. A start inserts its
run before it takes that lock, and the insert's foreign key alone keeps the
sweep off the recording. One recording's lock is held at a time.

A version is first renamed to `.removed-<id>`, so that nobody can restore from
what is left should its removal stop half way; the next sweep finishes it.
Audio leaves the manifest before the files go, for the same reason.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vts.api._helpers.artifact_store import DERIVED_AUDIO_GLOBS, is_derived_audio
from vts.api._helpers.base import _is_path_within
from vts.db.models import Recording, Task, TaskStatus, utcnow
from vts.services import task_status
from vts.services.recording_state import is_rerun_options
from vts.services.recording_versions import (
    REMOVED_PREFIX,
    VERSIONS_DIR,
    drop_from_manifest,
    is_version_dir,
)

logger = logging.getLogger(__name__)

_DAY_S = 86_400

_T = TypeVar("_T")


@dataclass
class SweepResult:
    """What one sweep did, in counts: `removed` versions, further versions
    whose audio went (`audio_dropped`) and the bytes both held; recordings left for later because of an `unfinished` run or because
    they were `locked`; versions of unknown age (`unreadable`); `failed`
    removals and recordings."""

    removed: int = 0
    audio_dropped: int = 0
    freed_bytes: int = 0
    unfinished: int = 0
    locked: int = 0
    unreadable: int = 0
    failed: int = 0


@dataclass
class _Found:
    """A look at one recording's versions."""

    expired: list[Path] = field(default_factory=list)
    # Left by a removal that stopped half way.
    remains: list[Path] = field(default_factory=list)
    # Not expired, holding working audio.
    with_audio: list[Path] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)


def _created_at(manifest: dict) -> datetime | None:
    """When a version was made, or None unless the manifest says so exactly:
    a time without a zone could be hours off."""
    raw = manifest.get("created_at")
    if not isinstance(raw, str):
        return None
    try:
        created = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return created if created.tzinfo is not None else None


def _audio_files(directory: Path) -> list[Path]:
    """The working audio a version holds, listed in its manifest or not."""
    return [
        path for pattern in DERIVED_AUDIO_GLOBS for path in sorted(directory.glob(pattern))
        if path.is_file() and not path.is_symlink() and _is_path_within(directory, path)
    ]


def _has_source_audio(artifact_dir: str) -> bool:
    """Whether the file the working audio is extracted from is there
    (`ExtractAudioStep`). Blocking."""
    return any(
        path.is_file() and not path.name.endswith((".probe.json", ".part"))
        for path in (Path(artifact_dir) / "media").glob("audio.original.*")
    )


def _scan(artifact_dir: str, retention_days: int, now: datetime) -> _Found:
    """Which versions, or whose audio, may go. Blocking."""
    found = _Found()
    versions = Path(artifact_dir) / VERSIONS_DIR
    if versions.is_symlink() or not versions.is_dir():
        return found
    for directory in sorted(versions.iterdir()):
        # A link is nothing a version is ever made of, and leads elsewhere.
        if directory.is_symlink() or not directory.is_dir():
            continue
        if directory.name.startswith(REMOVED_PREFIX):
            found.remains.append(directory)
            continue
        # Only published versions; `.tmp-*` belongs to the start-up recovery.
        if not is_version_dir(directory):
            continue
        try:
            manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = None
        if not isinstance(manifest, dict):
            found.unreadable.append(directory.name)
            continue
        if manifest.get("pending_move"):
            continue
        created = _created_at(manifest)
        if created is None:
            found.unreadable.append(directory.name)
        elif retention_days > 0 and (now - created).total_seconds() > retention_days * _DAY_S:
            found.expired.append(directory)
            continue
        if _audio_files(directory):
            found.with_audio.append(directory)
    return found


# Names of their own, so that a test can make a removal fail.
_rmtree = shutil.rmtree
_unlink = Path.unlink


def _remove(directory: Path) -> int:
    """Remove one version, or what is left of one. Returns the bytes it held.
    Blocking."""
    if not directory.name.startswith(REMOVED_PREFIX):
        directory = directory.rename(directory.with_name(f"{REMOVED_PREFIX}{directory.name}"))
    size = sum(
        path.lstat().st_size for path in directory.rglob("*")
        if path.is_file() and not path.is_symlink()
    )
    _rmtree(directory)
    return size


def _drop_audio(directory: Path) -> int:
    """Remove a version's working audio. Returns its size. Blocking."""
    audio = _audio_files(directory)
    drop_from_manifest(directory, is_derived_audio)
    size = 0
    for path in audio:
        held = path.stat().st_size
        _unlink(path)
        size += held
    return size


async def _in_thread(call: Callable[..., _T], *args: Any) -> _T:
    """`asyncio.to_thread`, but a cancelled caller waits for the thread: it
    cannot be stopped, and the recording's lock must outlive it."""
    work = asyncio.ensure_future(asyncio.to_thread(call, *args))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        # Cancelled again while waiting: keep waiting, the thread is not over.
        while not work.done():
            try:
                await asyncio.wait({work})
            except asyncio.CancelledError:
                continue
        if not work.cancelled():
            work.exception()
        raise


def _may_need_versions(status: Any, options: Any) -> bool:
    """Whether a run may still take its recording back to a version."""
    status = TaskStatus(status)
    return task_status.in_processing(status) or (
        # Finished, but not over: deleting it restores its base
        # (`reprocess.on_rerun_deleted`).
        status is TaskStatus.canceled and is_rerun_options(options)
    )


async def _sweep_recording(
    session: AsyncSession, recording_id: uuid.UUID, retention_days: int, now: datetime,
    result: SweepResult,
) -> None:
    """Remove one recording's expired versions and the working audio of the
    others, under its lock. The caller ends the transaction."""
    from vts.api._helpers.recordings import _directory_claimed_elsewhere

    recording = await session.scalar(
        select(Recording).where(Recording.id == recording_id).with_for_update(skip_locked=True)
    )
    if recording is None:
        # In use, or deleted meanwhile.
        result.locked += 1
        return
    if not recording.artifact_dir:
        return
    # The recording's runs, and the one a legacy recording reaches only
    # through `source_task_id`.
    runs = (await session.execute(
        select(Task.status, Task.options).where(or_(
            Task.recording_id == recording.id, Task.id == recording.source_task_id,
        ))
    )).all()
    if any(_may_need_versions(status, options) for status, options in runs):
        result.unfinished += 1
        return
    if await _directory_claimed_elsewhere(
        session, recording.artifact_dir,
        recording_id=recording.id, task_id=recording.source_task_id,
    ):
        return
    # Again, under the lock: what was seen before it may have changed.
    found = await _in_thread(_scan, recording.artifact_dir, retention_days, now)
    for directory in found.remains + found.expired:
        try:
            freed = await _in_thread(_remove, directory)
        except Exception:  # noqa: BLE001 - logged, the next sweep finishes it
            logger.exception(
                "could not remove version %s of recording %s", directory.name, recording_id,
            )
            result.failed += 1
            continue
        result.removed += 1
        result.freed_bytes += freed
    if not found.with_audio or not (
        recording.archived_at is not None
        or await _in_thread(_has_source_audio, recording.artifact_dir)
    ):
        return
    for directory in found.with_audio:
        try:
            freed = await _in_thread(_drop_audio, directory)
        except Exception:  # noqa: BLE001 - logged, the next sweep finishes it
            logger.exception(
                "could not drop the audio of version %s of recording %s",
                directory.name, recording_id,
            )
            result.failed += 1
            continue
        result.audio_dropped += 1
        result.freed_bytes += freed


async def drop_versions_audio(
    session_factory: async_sessionmaker[AsyncSession], recording_id: uuid.UUID,
) -> None:
    """A run of the recording has completed, and that is committed: the
    working audio in its versions can go. Never raises for a failure, which is
    logged; what stays, also because the recording is in use right now, goes
    with the next sweep."""
    result = SweepResult()
    try:
        async with session_factory() as session:
            artifact_dir = await session.scalar(
                select(Recording.artifact_dir).where(Recording.id == recording_id)
            )
        if not artifact_dir:
            return
        # Retention 0: only the audio, whatever the clock says.
        now = utcnow()
        if not (await _in_thread(_scan, artifact_dir, 0, now)).with_audio:
            return
        async with session_factory() as session:
            await _sweep_recording(session, recording_id, 0, now, result)
    except Exception:  # noqa: BLE001 - logged, the run is completed
        logger.exception("could not drop the audio of recording %s's versions", recording_id)


async def sweep_versions(
    session_factory: async_sessionmaker[AsyncSession], *, retention_days: int, now: datetime,
) -> SweepResult:
    """Remove every version older than `retention_days` days at `now` (0
    keeps them all) and the working audio of the others, as the module says. A recording that fails is logged and
    does not stop the others."""
    result = SweepResult()
    async with session_factory() as session:
        rows = (await session.execute(
            select(Recording.id, Recording.artifact_dir)
            .where(Recording.artifact_dir.isnot(None)).order_by(Recording.id)
        )).all()
    unreadable: list[str] = []
    for recording_id, artifact_dir in rows:
        if not artifact_dir:
            continue
        try:
            # Without the lock first: most recordings have nothing to remove,
            # and need not be locked every day.
            found = await _in_thread(_scan, artifact_dir, retention_days, now)
            unreadable += [f"{recording_id}/{name}" for name in found.unreadable]
            if not (found.expired or found.remains or found.with_audio):
                continue
            # Closing the session ends the transaction, and with it the lock.
            async with session_factory() as session:
                await _sweep_recording(session, recording_id, retention_days, now, result)
        except Exception:  # noqa: BLE001 - logged, the sweep goes on
            logger.exception("could not check the versions of recording %s", recording_id)
            result.failed += 1
    if unreadable:
        result.unreadable = len(unreadable)
        logger.warning(
            "versions-gc: left %d version(s) of unknown age alone: %s",
            len(unreadable), ", ".join(unreadable),
        )
    return result
