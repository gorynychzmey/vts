"""Reading a recording's artifacts without going through its task (vts-lib3).

Search returns `recording_id` because that is the identifier which lasts — and
until now there was nothing to fetch with it: every artifact route and every MCP
tool took a `task_id`. The one identifier clients are told to keep could not be
used to read anything, and a recording whose task had been deleted was
unreachable even though its files were sitting on disk.

A recording carries its own `artifact_dir`, so reading needs no task at all.
That is the point of the split: the recording is the lasting object, the task
was a job that produced it.
"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from vts.db.models import RecordingState

# What a caller can ask for. Deliberately named after what they ARE rather than
# after the files, since the on-disk layout is an implementation detail.
ArtifactKind = Literal["raw", "redacted", "summary"]

# Where a legacy row's redacted transcript sits when `redacted_path` is NULL.
_DEFAULT_REDACTED_RELPATH = "outputs/redacted_transcript.txt"


logger = logging.getLogger(__name__)


class RecordingArtifactMissing(FileNotFoundError):
    """The recording has no such artifact — archived away, or never produced."""


# "The caller did not say": a summary cannot be found without the vendor
# prompt's id, and None is an answer (the user has no row of it yet).
VENDOR_PROMPT_UNSET: Any = object()


@dataclass(frozen=True)
class RecordingSummary:
    """The recording's summary: the prompt ref it was made under, its file."""

    source: str
    id: str
    path: Path


def _named_vendor_refs(options: Any, vendor_prompt: uuid.UUID | None) -> list[tuple[str, str]]:
    """The refs an order names the vendor prompt by, in its own sequence."""
    refs = []
    prompts = options.get("prompts") if isinstance(options, dict) else None
    for entry in prompts if isinstance(prompts, list) else []:
        if isinstance(entry, dict):
            ref = (str(entry.get("source")), str(entry.get("id")))
        else:
            source, _, ident = str(entry).partition(":")
            ref = (source, ident)
        if is_vendor_ref(*ref, vendor_prompt):
            refs.append(ref)
    return refs


def is_vendor_ref(source: str, ref: str, vendor_prompt: uuid.UUID | None) -> bool:
    """Whether `(source, ref)` names the vendor "Summary" prompt."""
    if (source, ref) == ("system", "summary"):
        return True
    return vendor_prompt is not None and (source, ref) == ("user", str(vendor_prompt))


def recording_summary(
    recording: Any, vendor_prompt: uuid.UUID | None,
) -> RecordingSummary | None:
    """THE answer to "what is this recording's summary"; None: not ready.

    The vendor prompt runs under one of two refs (see
    `reprocess.align_options`), and the pipeline stores its result by the ref:
    {system, summary} in `summary_path`, the user's own row (`vendor_prompt`,
    from `Repo.vendor_prompt_id`) in `prompt_results` only. Every reader asks
    here, so none can know just one of them (vts-6ybt).

    With results under both, the current one is the one the recording's order
    names (the last, if it names both): that is the ref every further run
    writes to, so the other can only be older. While a run is under way and
    the ref the order names has no result, the summary is being replaced and
    the other result must not pose as it (vts-lzad). In any other case a
    result that exists is shown, whichever ref it has.
    """
    if vendor_prompt is VENDOR_PROMPT_UNSET:
        raise TypeError("a summary has two refs: pass vendor_prompt (Repo.vendor_prompt_id)")
    named = _named_vendor_refs(getattr(recording, "options", None), vendor_prompt)
    found: dict[tuple[str, str], Path] = {}
    stored = getattr(recording, "summary_path", None)
    if stored:
        found[("system", "summary")] = Path(stored)
    for entry in recording_result_entries(recording):
        ref = (str(entry.get("source")), str(entry.get("id")))
        # Its entry too, when `summary_path` is not set: the same result.
        if ref in found or not is_vendor_ref(*ref, vendor_prompt):
            continue
        path = entry.get("path")
        if entry.get("status") in (None, "completed") and isinstance(path, str) and path:
            # The same guard as any other result: never outside the recording.
            if _allowed_result_path(recording, *ref, path) is not None:
                found[ref] = Path(path)
    if (
        named and named[-1] not in found
        and getattr(recording, "state", None) == RecordingState.processing
    ):
        return None
    ranked = [ref for ref in reversed(named) if ref in found]
    # No order says which: the user's own row, the only one the form has
    # ordered since it exists.
    ranked += sorted((ref for ref in found if ref not in ranked), key=lambda ref: ref[0] != "user")
    if not ranked:
        return None
    # A result whose file is gone gives way to one that can be read.
    ref = next((r for r in ranked if found[r].is_file()), ranked[0])
    return RecordingSummary(*ref, found[ref])


def resolve_result_ref(
    recording: Any, source: str, ref: str, vendor_prompt: uuid.UUID | None,
) -> tuple[str, str]:
    """The ref whose stored result answers a request for `(source, ref)`.

    Itself, except that a ref of the vendor prompt with no result of its own
    means the recording's summary, whichever ref made it: a client that knows
    the summary as "system:summary" gets it. A ref with a result keeps it, so
    with both results each can be read.
    """
    if is_vendor_ref(source, ref, vendor_prompt) and not recording_result_path(recording, source, ref):
        summary = recording_summary(recording, vendor_prompt)
        if summary is not None:
            return summary.source, summary.id
    return source, ref


# How a tool asks for the recording's summary without knowing which ref made it.
SUMMARY_WORD = "summary"


def is_summary_request(ref: str | None) -> bool:
    return (ref or "").strip() in ("", SUMMARY_WORD)


def requested_result_ref(
    recording: Any, ref: str | None, vendor_prompt: uuid.UUID | None,
) -> tuple[str, str]:
    """The stored result a tool's `ref` means: "summary" (or nothing) is the
    recording's summary, "source:id" that result (`resolve_result_ref`).

    Raises RecordingArtifactMissing while the summary is not ready."""
    if not is_summary_request(ref):
        source, _, ident = str(ref).strip().partition(":")
        return resolve_result_ref(recording, source, ident, vendor_prompt)
    summary = recording_summary(recording, vendor_prompt)
    if summary is None:
        raise RecordingArtifactMissing("recording has no summary (not ready)")
    return summary.source, summary.id


def _artifact_path(
    recording: Any, kind: str, *, vendor_prompt: uuid.UUID | None = VENDOR_PROMPT_UNSET,
) -> Path | None:
    """Where an artifact of the recording lives, or None if it has none.

    Raw and summary go by the stored path alone (vts-lzad): a NULL path means
    "not produced (yet)" — a regeneration clears the summary's while the
    previous outputs/summary.md may still sit on disk, and serving it would
    show the result the user has just asked to replace. The HTTP routes answer
    "not ready" there, and every reader goes through this one rule.

    Only the redacted transcript falls back to its default name: legacy rows
    were never backfilled with a `redacted_path` but keep the file.

    The summary needs `vendor_prompt` (`recording_summary`); asking for it
    without is a TypeError, not a missing summary.
    """
    if kind == "raw":
        stored = getattr(recording, "transcript_path", None)
        return Path(stored) if stored else None
    if kind == "summary":
        summary = recording_summary(recording, vendor_prompt)
        return summary.path if summary is not None else None
    stored = getattr(recording, "redacted_path", None)
    if stored:
        return Path(stored)
    root = Path(str(getattr(recording, "artifact_dir", "") or ""))
    return root / _DEFAULT_REDACTED_RELPATH


def read_recording_transcript(
    recording: Any, kind: ArtifactKind = "raw", *,
    vendor_prompt: uuid.UUID | None = VENDOR_PROMPT_UNSET,
) -> str:
    """One text artifact of a recording; "summary" needs `vendor_prompt`.

    Raises RecordingArtifactMissing rather than returning "" — an empty string
    reads as "the recording says nothing", which is a different claim from "this
    artifact was never produced or has been archived away".
    """
    path = _artifact_path(recording, kind, vendor_prompt=vendor_prompt)
    if path is None:
        raise RecordingArtifactMissing(f"recording has no {kind} artifact (not ready)")
    if not path.exists():
        raise RecordingArtifactMissing(
            f"recording has no {kind} artifact ({path.name})"
        )
    return path.read_text(encoding="utf-8")


def recording_result_entries(recording: Any) -> list[dict[str, Any]]:
    """The recording's prompt results — the `prompt_results` column, dicts only.

    The legacy `meta["prompt_results"]` snapshot is deliberately not consulted:
    the column is kept current by the pipeline and is the only source.
    """
    return [
        e for e in (getattr(recording, "prompt_results", None) or [])
        if isinstance(e, dict)
    ]


def recording_result_path(recording: Any, source: str, ref: str) -> str | None:
    """The stored path of the result `(source, ref)`, or None.

    The system summary falls back to the recording's `summary_path` when no
    entry carries it.
    """
    for entry in recording_result_entries(recording):
        if str(entry.get("source")) == source and str(entry.get("id")) == ref:
            path = entry.get("path")
            if isinstance(path, str) and path:
                return path
    summary = getattr(recording, "summary_path", None)
    if source == "system" and ref == "summary" and summary:
        return summary
    return None


def _allowed_result_path(recording: Any, source: str, ref: str, raw_path: str) -> Path | None:
    """`raw_path` resolved, or None when it leads outside the recording.

    The path comes from the database, and a recording outlives the task that
    wrote it, so it is data of unclear age. Resolving it and requiring it to
    stay under the recording's artifact directory keeps a malformed or tampered
    row from turning a read into "open any file the server can reach".
    The system summary is also allowed at its own stored `summary_path`.
    """
    root_raw = str(getattr(recording, "artifact_dir", "") or "")
    try:
        path = Path(raw_path).resolve()
        allowed = bool(root_raw) and path.is_relative_to(Path(root_raw).resolve())
        summary = getattr(recording, "summary_path", None)
        if (
            not allowed and source == "system" and ref == "summary" and summary
            and path == Path(summary).resolve()
        ):
            allowed = True
    except (OSError, ValueError):
        return None
    if not allowed:
        logger.warning(
            "prompt result path %s escapes recording dir %s; refusing",
            raw_path, root_raw,
        )
        return None
    return path


def _readable_result_path(recording: Any, source: str, ref: str) -> Path:
    """The file of the result `(source, ref)`, checked but not read.

    Raises RecordingArtifactMissing when there is no entry, the path escapes
    the recording (`_allowed_result_path`), or the file is gone.
    """
    raw_path = recording_result_path(recording, source, ref)
    if not raw_path:
        raise RecordingArtifactMissing(f"recording has no result {source}:{ref}")
    path = _allowed_result_path(recording, source, ref, raw_path)
    if path is None:
        raise RecordingArtifactMissing(f"result {source}:{ref} is outside the recording")
    try:
        is_file = path.is_file()
    except (OSError, ValueError) as exc:
        raise RecordingArtifactMissing(f"result {source}:{ref} is not readable") from exc
    if not is_file:
        raise RecordingArtifactMissing(f"result {source}:{ref} is not readable")
    return path


def read_recording_result(recording: Any, source: str, ref: str) -> str:
    """The text of one prompt result, read from the recording's own files.

    Raises RecordingArtifactMissing when there is no entry, the path escapes
    the recording, or the file is gone (see `_readable_result_path`).
    """
    path = _readable_result_path(recording, source, ref)
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise RecordingArtifactMissing(f"result {source}:{ref} is not readable") from exc


def readable_result_entries(recording: Any) -> list[dict[str, Any]]:
    """The prompt results a reader can open: entries whose file is there.

    What a client is offered must be what `read_recording_result` serves — a
    pending entry (no file yet) or a result whose file vanished would only
    open as a 404 (vts-lzad).
    """
    out: list[dict[str, Any]] = []
    for entry in recording_result_entries(recording):
        try:
            _readable_result_path(
                recording, str(entry.get("source")), str(entry.get("id"))
            )
        except RecordingArtifactMissing:
            continue
        out.append(entry)
    return out


def recording_transcript_entries(
    recording: Any,
    *,
    around_sec: float | None = None,
    window_sec: float = 60.0,
) -> list[dict[str, Any]]:
    """The transcript as timed entries — `{start, end, text, speaker}`.

    Flat text cannot be cited: an assistant that found a passage in it has no
    way to say when it was said. These entries are what the player already uses,
    and they are what makes a quote checkable.

    With `around_sec` only the entries overlapping that window are returned.
    A search hit points at a second, and the useful answer is the passage AROUND
    it — returning a two-hour transcript to show one quote wastes the client's
    context and buries the part that mattered.
    """
    root = Path(str(getattr(recording, "artifact_dir", "") or ""))
    path = root / "outputs" / "transcript.json"
    if not path.exists():
        raise RecordingArtifactMissing("recording has no structured transcript")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RecordingArtifactMissing("structured transcript is unreadable") from exc

    raw_entries = payload.get("entries") if isinstance(payload, dict) else None
    entries = [e for e in (raw_entries or []) if isinstance(e, dict)]
    if around_sec is None:
        return entries

    low = float(around_sec) - float(window_sec)
    high = float(around_sec) + float(window_sec)
    windowed: list[dict[str, Any]] = []
    for entry in entries:
        try:
            start = float(entry.get("start"))
            end = float(entry.get("end"))
        except (TypeError, ValueError):
            continue
        # Overlap, not containment: an entry straddling the edge of the window
        # is part of the passage a reader needs.
        if end >= low and start <= high:
            windowed.append(entry)
    return windowed
