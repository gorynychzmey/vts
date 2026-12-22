"""Removing result versions that are old enough (vts-wzoc).

Every reprocessing keeps the recording's previous results as a version
(`vts.services.recording_versions`), and Archive does not free them. A version
older than `versions_retention_days` is removed here, by the worker's daily
sweep. Its age is its manifest's `created_at`: how long it has existed.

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

from vts.db.models import Recording, Task, TaskStatus
from vts.services import task_status
from vts.services.recording_state import is_rerun_options
from vts.services.recording_versions import REMOVED_PREFIX, VERSIONS_DIR, is_version_dir

logger = logging.getLogger(__name__)

_DAY_S = 86_400

_T = TypeVar("_T")


@dataclass
class SweepResult:
    """What one sweep did, in counts: `removed` versions and the bytes they
    held; recordings left for later because of an `unfinished` run or because
    they were `locked`; versions of unknown age (`unreadable`); `failed`
    removals and recordings."""

    removed: int = 0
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
    unreadable: list[str] = field(default_factory=list)


def _created_at(manifest: Any) -> datetime | None:
    """When a version was made, or None unless the manifest says so exactly:
    a time without a zone could be hours off."""
    raw = manifest.get("created_at") if isinstance(manifest, dict) else None
    if not isinstance(raw, str):
        return None
    try:
        created = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return created if created.tzinfo is not None else None


def _scan(artifact_dir: str, retention_days: int, now: datetime) -> _Found:
    """Which directories under `versions/` may go. Blocking."""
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
        created = _created_at(manifest)
        if created is None:
            found.unreadable.append(directory.name)
        elif manifest.get("pending_move"):
            continue
        elif (now - created).total_seconds() > retention_days * _DAY_S:
            found.expired.append(directory)
    return found


# A name of its own, so that a test can make a removal fail.
_rmtree = shutil.rmtree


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


async def _in_thread(call: Callable[..., _T], *args: Any) -> _T:
    """`asyncio.to_thread`, but a cancelled caller waits for the thread: it
    cannot be stopped, and the recording's lock must outlive it."""
    work = asyncio.ensure_future(asyncio.to_thread(call, *args))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        await asyncio.wait({work})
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
    """Remove one recording's expired versions under its lock. The caller ends
    the transaction."""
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


async def remove_expired_versions(
    session_factory: async_sessionmaker[AsyncSession], *, retention_days: int, now: datetime,
) -> SweepResult:
    """Remove every version older than `retention_days` days at `now` (0
    keeps them all), as the module says. A recording that fails is logged and
    does not stop the others."""
    result = SweepResult()
    if retention_days <= 0:
        return result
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
            if not (found.expired or found.remains):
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
