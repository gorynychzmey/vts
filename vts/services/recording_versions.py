"""Versions of a recording's results (vts-6ybt).

Before a reprocess run replaces anything, the recording's current results are
copied into `<artifact_dir>/versions/<id>/`. If the run fails or is cancelled,
the version is restored, so the recording shows the previous results whole
rather than a mix of two runs.

A version holds:

- the files the recording owns (`RECORDING_OWNED_RELPATHS`, the prompt results
  directory, and wherever the recording's path columns point inside its
  directory), at their relative paths;
- `decisions.json`: the recording's speaker bindings, every column, ids kept,
  because voice samples and the player name speakers through them;
- `asr.json`, only when asked: the ASR segments as a field header plus one
  array per row. `payload` is stored next to `raw_json`: a decomposed row's
  `raw_json` is empty and its word data lives only in `payload`;
- `manifest.json`: the recording's columns that point at those results.
"""
from __future__ import annotations

import json
import re
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, delete, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from vts.api._helpers.artifact_store import RECORDING_OWNED_DIR, RECORDING_OWNED_RELPATHS
from vts.api._helpers.base import _is_path_within
from vts.db.models import (
    AsrSegment,
    MatchDecision,
    RecordingState,
    Speaker,
    Task,
    VoiceSample,
)
from vts.db.repo import Repo

VERSIONS_DIR = "versions"
_MANIFEST = "manifest.json"
_DECISIONS = "decisions.json"
_ASR = "asr.json"
_ID_PATTERN = re.compile(r"^(\d{3,})-")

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

_PATH_COLUMNS = ("transcript_path", "summary_path", "redacted_path")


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
        if not path.is_file() or not _is_path_within(root_resolved, path):
            return
        rel = path.resolve().relative_to(root_resolved).as_posix()
        # A version never contains another version.
        if rel.split("/", 1)[0] != VERSIONS_DIR:
            found.add(rel)

    for rel in RECORDING_OWNED_RELPATHS:
        keep(root / rel)
    results = root / RECORDING_OWNED_DIR
    if results.is_dir():
        for path in results.rglob("*"):
            keep(path)
    stored = [getattr(recording, column, None) for column in _PATH_COLUMNS]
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
    get distinct, ordered ids.
    """
    highest = 0
    root = _versions_root(recording)
    if root.is_dir():
        for child in root.iterdir():
            match = _ID_PATTERN.match(child.name)
            if match and child.is_dir():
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


async def snapshot_version(
    session: AsyncSession, recording: Any, *, reason: str, include_asr: bool
) -> str:
    """Copy the recording's current results into a new version. Returns its id.

    Only reads the database; the caller decides what the run then replaces.
    """
    version_id = _next_version_id(recording)
    root = Path(recording.artifact_dir)
    target = _versions_root(recording) / version_id
    target.mkdir(parents=True, exist_ok=False)

    files = _owned_files(recording)
    for rel in files:
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, dest)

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
        (target / _ASR).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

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
    }
    (target / _MANIFEST).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return version_id


def version_manifest(recording: Any, version_id: str) -> dict:
    """The manifest of one of the recording's versions."""
    path = _versions_root(recording) / version_id / _MANIFEST
    return json.loads(path.read_text(encoding="utf-8"))


async def restore_version(
    session: AsyncSession, recording: Any, version_id: str, *, settings: Any = None
) -> None:
    """Make a version the recording's current results again.

    Files, path columns, order, state, language, duration and speaker bindings
    come back; the ASR segments too when the version holds them. `seen_at` and
    `listed_at` are left alone: restoring does not make a recording New or move
    it in the library. The corpus is re-indexed from the restored transcript,
    so search answers from the same text the page shows. The caller commits.
    """
    source = _versions_root(recording) / version_id
    manifest = version_manifest(recording, version_id)
    root = Path(recording.artifact_dir)

    # Files: the current owned set goes, the version's comes back.
    for rel in _owned_files(recording):
        (root / rel).unlink(missing_ok=True)
    for rel in manifest.get("files", []):
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / rel, dest)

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
    for column in _PATH_COLUMNS:
        setattr(recording, column, manifest.get(column))
    await session.flush()

    # Speaker bindings, ids kept. Nothing references match_decisions, but
    # voice samples and the player name speakers through these exact rows.
    stored = json.loads((source / _DECISIONS).read_text(encoding="utf-8"))
    rows = [_decision_from_json(row) for row in stored]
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

    # ASR segments, only when the version holds them. Inserted directly rather
    # than through add_asr_segment, which recomputes `payload` from `raw_json`
    # and would wipe a decomposed row's word data.
    if manifest.get("has_asr"):
        asr = json.loads((source / _ASR).read_text(encoding="utf-8"))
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

    from vts.services.indexing import reindex_recording

    if settings is None:
        from vts.core.config import get_settings

        settings = get_settings()
    await reindex_recording(session, recording, settings)
