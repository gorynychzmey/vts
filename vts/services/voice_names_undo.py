"""The transcript as it was before voices were named, until that is committed
(vts-63dt).

Naming voices writes the names into the transcript's files before the commit
that stores them, since only until then nobody else writes the recording. A
copy of both files lies beside them meanwhile, named after a decision that the
commit brings. Whoever finds one knows by that row whether the save was
committed: then the copy goes, else what it holds comes back first.

A version (`recording_versions`), as an edit keeps one, would be the wrong
copy here: putting one back replaces everything the recording owns, and a run
that goes on while its voices are named writes other results meanwhile.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from vts.db.models import MatchDecision
from vts.pipeline.steps.base import run_in_thread
from vts.services.storage import write_bytes_atomic

logger = logging.getLogger(__name__)

_PREFIX, _SUFFIX = ".before-naming.", ".json"
_FILES = ("transcript.json", "transcript.txt")
TRANSCRIPT_FILES = tuple(f"outputs/{name}" for name in _FILES)


def undo_copies(artifact_dir: str | Path) -> list[Path]:
    """Blocking."""
    outputs = Path(artifact_dir) / "outputs"
    return sorted(outputs.glob(f"{_PREFIX}*{_SUFFIX}")) if outputs.is_dir() else []


def _keep(artifact_dir: str, decision_id: uuid.UUID) -> Path:
    outputs = Path(artifact_dir) / "outputs"
    held = {}
    for name in _FILES:
        try:
            data = (outputs / name).read_bytes()
        except FileNotFoundError:
            continue
        # Any bytes survive the way there and back.
        held[name] = data.decode("utf-8", "surrogateescape")
    copy = outputs / f"{_PREFIX}{decision_id}{_SUFFIX}"
    write_bytes_atomic(copy, json.dumps(held).encode("ascii"), sync=True)
    return copy


def _read(copy: Path) -> dict[str, bytes]:
    """What a copy holds; ValueError when it is damaged. Told before any file
    is touched: one that names no files would remove the transcript."""
    held = json.loads(copy.read_text(encoding="ascii"))
    if not isinstance(held, dict) or not all(isinstance(text, str) for text in held.values()):
        raise ValueError(f"{copy} holds no transcript")
    return {name: text.encode("utf-8", "surrogateescape") for name, text in held.items()}


def _put_back(copy: Path) -> None:
    held = _read(copy)
    for name in _FILES:
        if name in held:
            write_bytes_atomic(copy.with_name(name), held[name])
        else:
            copy.with_name(name).unlink(missing_ok=True)


async def keep_transcript(artifact_dir: str, decision_id: uuid.UUID) -> None:
    """Before the names are written; `decision_id` is a row stored with them."""
    await run_in_thread(_keep, artifact_dir, decision_id)


async def settle_transcript(
    session: AsyncSession, artifact_dir: str, *, lost_ok: bool = False,
) -> None:
    """Make the transcript the one the rows describe, after a save that may not
    have been committed. The caller holds the recording's lock, so no save is
    under way, and nobody has removed the decisions since: whoever replaces
    them settles first. May be repeated, wherever the last call stopped; raises
    when the files cannot be put back.

    With `lost_ok` (a delete, which must be able to go through) a damaged copy
    is logged and goes, and the transcript stays as it lies there. An error
    that may pass still raises."""
    for copy in await run_in_thread(undo_copies, artifact_dir):
        try:
            decision_id = uuid.UUID(copy.name[len(_PREFIX):-len(_SUFFIX)])
            if not await is_committed(session, decision_id):
                await run_in_thread(_put_back, copy)
                logger.warning(
                    "put back the transcript in %s: naming its voices was not committed",
                    artifact_dir,
                )
        except ValueError:
            if not lost_ok:
                raise
            logger.exception("%s is damaged; the transcript may show names not stored", copy)
        await run_in_thread(copy.unlink, missing_ok=True)


async def is_committed(session: AsyncSession, decision_id: uuid.UUID) -> bool:
    """Whether the save that brought this decision was committed. A later save
    of the same voices adds rows and leaves it."""
    return await session.get(MatchDecision, decision_id, populate_existing=True) is not None


async def forget_transcript(artifact_dir: str, decision_id: uuid.UUID) -> None:
    """The names are committed. Only this save's copy: another may be under way."""
    copy = Path(artifact_dir) / "outputs" / f"{_PREFIX}{decision_id}{_SUFFIX}"
    try:
        await run_in_thread(copy.unlink, missing_ok=True)
    except OSError:
        logger.warning("could not remove %s; the next settle does", copy, exc_info=True)
