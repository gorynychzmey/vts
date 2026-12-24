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


def undo_copies(artifact_dir: str | Path) -> list[Path]:
    """Blocking."""
    outputs = Path(artifact_dir) / "outputs"
    return sorted(outputs.glob(f"{_PREFIX}*{_SUFFIX}")) if outputs.is_dir() else []


def _keep(artifact_dir: str, decision_id: uuid.UUID) -> Path:
    outputs = Path(artifact_dir) / "outputs"
    held = {
        # Any bytes survive the way there and back.
        name: (outputs / name).read_bytes().decode("utf-8", "surrogateescape")
        for name in _FILES if (outputs / name).is_file()
    }
    copy = outputs / f"{_PREFIX}{decision_id}{_SUFFIX}"
    write_bytes_atomic(copy, json.dumps(held).encode("ascii"), sync=True)
    return copy


def _put_back(copy: Path) -> None:
    held = json.loads(copy.read_text(encoding="ascii"))
    for name in _FILES:
        if name in held:
            write_bytes_atomic(
                copy.with_name(name), held[name].encode("utf-8", "surrogateescape"),
            )
        else:
            copy.with_name(name).unlink(missing_ok=True)


async def keep_transcript(artifact_dir: str, decision_id: uuid.UUID) -> None:
    """Before the names are written; `decision_id` is a row stored with them."""
    await run_in_thread(_keep, artifact_dir, decision_id)


async def settle_transcript(session: AsyncSession, artifact_dir: str) -> bool:
    """Make the transcript the one the rows describe, after a save that may not
    have been committed. The caller holds the recording's lock, so no save is
    under way, and nobody has removed the decisions since: whoever replaces
    them settles first. Returns whether a save was committed. May be repeated,
    wherever the last call stopped; raises when the files cannot be put back."""
    committed = False
    for copy in await run_in_thread(undo_copies, artifact_dir):
        decision_id = uuid.UUID(copy.name[len(_PREFIX):-len(_SUFFIX)])
        if await session.get(MatchDecision, decision_id, populate_existing=True) is not None:
            committed = True
        else:
            await run_in_thread(_put_back, copy)
            logger.warning(
                "put back the transcript in %s: naming its voices was not committed", artifact_dir,
            )
        await run_in_thread(copy.unlink, missing_ok=True)
    return committed


async def forget_transcript(artifact_dir: str, decision_id: uuid.UUID) -> None:
    """The names are committed. Only this save's copy: another may be under way."""
    copy = Path(artifact_dir) / "outputs" / f"{_PREFIX}{decision_id}{_SUFFIX}"
    try:
        await run_in_thread(copy.unlink, missing_ok=True)
    except OSError:
        logger.warning("could not remove %s; the next settle does", copy, exc_info=True)
