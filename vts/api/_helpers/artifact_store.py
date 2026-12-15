"""Reading and resetting what the pipeline wrote to a task's artifact directory.

Archiving a task, resetting summary artifacts for a re-run, and loading the
transcript blocks the player renders.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from vts.api._helpers.base import SUMMARY_STEP_NAMES, _is_path_within
from vts.db.models import StepStatus, Task
from vts.db.repo import Repo
from vts.pipeline.steps.transcription import effective_language

logger = logging.getLogger(__name__)

ARCHIVED_LOG_MESSAGE = "__VTS_LOG_ARCHIVED__"

# A task and its recording share one artifact directory. Archiving ends the
# task's job, not the recording's life, so everything the recording reads
# (player, processed transcript, prompt results) must outlive it (vts-lzad).
RECORDING_OWNED_RELPATHS: tuple[str, ...] = (
    "outputs/transcript.txt",
    "outputs/transcript.json",
    "asr/segments_raw.json",
    "outputs/redacted_transcript.txt",
    "outputs/summary.md",
    "outputs/summary.json",
    "summary/final.md",
    "summary/final.json",
    # Who spoke when and who each voice is belong to the recording too
    # (vts-0ze3). The media and the voice preview clips still go.
    "outputs/diarization.json",
    "outputs/speaker_matches.json",
)
# Every file under this directory is a prompt result and is kept as well.
RECORDING_OWNED_DIR = "summary/results"

def _archive_task_artifacts(task: Task, recording: Any | None) -> None:
    """Strip a task's directory down to what its recording owns."""
    archive_artifact_dir(task.artifact_dir, recording)


def archive_artifact_dir(artifact_dir: str, recording: Any | None) -> None:
    """Strip an artifact directory down to what its recording owns.

    The recording's own stored paths are kept too, wherever they point inside
    the directory. `recording` is required so a caller cannot forget it; None
    means there is no recording, and only the fixed file set is kept.
    """
    # `Path("")` is the process's working directory, not an artifact directory.
    if not artifact_dir:
        return
    artifact_root = Path(artifact_dir)
    if not artifact_root.exists():
        return
    try:
        root_resolved = artifact_root.resolve()
    except OSError:
        return

    keep_files: set[Path] = set()
    stored = (
        (recording.transcript_path, recording.summary_path) if recording is not None else ()
    )
    for raw_path in stored:
        if not raw_path:
            continue
        path = Path(raw_path)
        if not path.exists():
            continue
        if _is_path_within(root_resolved, path):
            keep_files.add(path.resolve())

    for rel in RECORDING_OWNED_RELPATHS:
        path = artifact_root / rel
        if path.is_file() and _is_path_within(root_resolved, path):
            keep_files.add(path.resolve())
    results_dir = artifact_root / RECORDING_OWNED_DIR
    if results_dir.is_dir():
        for path in results_dir.rglob("*"):
            if path.is_file() and _is_path_within(root_resolved, path):
                keep_files.add(path.resolve())

    log_path = artifact_root / "logs" / "task.log"
    try:
        log_resolved = log_path.resolve(strict=False)
    except OSError:
        log_resolved = log_path

    for file_path in artifact_root.rglob("*"):
        if not file_path.is_file():
            continue
        try:
            file_resolved = file_path.resolve()
        except OSError:
            continue
        if file_resolved in keep_files or file_resolved == log_resolved:
            continue
        file_path.unlink(missing_ok=True)

    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(f"{ARCHIVED_LOG_MESSAGE}\n", encoding="utf-8")

    directories = sorted(
        (path for path in artifact_root.rglob("*") if path.is_dir()),
        key=lambda item: len(item.parts),
        reverse=True,
    )
    for directory in directories:
        if directory == artifact_root:
            continue
        try:
            next(directory.iterdir())
        except StopIteration:
            directory.rmdir()
        except OSError:
            continue

def _reset_summary_artifacts(task: Task) -> None:
    artifact_root = Path(task.artifact_dir)
    if not artifact_root.exists():
        return

    summary_dir = artifact_root / "summary"
    outputs_dir = artifact_root / "outputs"

    for path in summary_dir.glob("window_*.txt"):
        path.unlink(missing_ok=True)

    for path in (
        summary_dir / "chunks.json",
        summary_dir / "windows.json",
        # A full re-summarize regenerates the window summaries, so the packed
        # notes derived from them are stale. Leaving this file makes
        # PackWindowNotesStep.already_done() short-circuit on it and the final
        # step feed the OLD packed text to the LLM — e.g. a speaker renamed
        # after the first run reappears under the old name in the final summary
        # even though the transcript, window summaries and persons list are all
        # fresh (vts-6b4). final_only keeps it on purpose (see
        # _reset_final_summary_artifacts): the window summaries did not change.
        summary_dir / "packed_notes.json",
        summary_dir / "final.json",
        summary_dir / "final.md",
        outputs_dir / "llama_model_ready.json",
        outputs_dir / "summary_chunks.json",
        outputs_dir / "window_summaries.json",
        outputs_dir / "summary.json",
        outputs_dir / "summary.md",
        outputs_dir / "redacted_transcript.txt",
    ):
        path.unlink(missing_ok=True)

    # User-prompt results: without deleting these, FinalizePromptStep
    # short-circuits on the existing files and never regenerates (vts-5eg).
    results_dir = summary_dir / "results"
    if results_dir.exists():
        for path in results_dir.glob("*"):
            path.unlink(missing_ok=True)

def _reset_summary_steps(task: Task) -> None:
    # finalize:* (user-prompt) steps are part of the summary pipeline too:
    # a full restart regenerates their input (the processed transcript), so
    # they must re-run (vts-5eg).
    for step in task.steps:
        if step.name not in SUMMARY_STEP_NAMES and not step.name.startswith("finalize:"):
            continue
        step.status = StepStatus.pending
        step.attempt = 0
        step.started_at = None
        step.finished_at = None
        step.message = None

def _reset_final_summary_step(task: Task) -> None:
    for step in task.steps:
        if step.name != "summarize_final":
            continue
        step.status = StepStatus.pending
        step.attempt = 0
        step.started_at = None
        step.finished_at = None
        step.message = None

async def _rebuild_finalize_tail(repo: Repo, task: Task, new_options: dict) -> None:
    """Rebuild the finalize tail (post-DAG_HEAD steps) for ``new_options``.

    Deletes finalize-step rows (``summarize_final`` or ``finalize:*``) that are
    no longer in the target tail, and upserts each target-tail step forced to
    pending. Head steps are left untouched.
    """
    from vts.pipeline.types import DAG_HEAD, build_dag_steps

    target_tail = [s for s in build_dag_steps(new_options) if s not in DAG_HEAD]
    current_final = [
        st.name
        for st in task.steps
        if st.name == "summarize_final" or st.name.startswith("finalize:")
    ]
    to_delete = [n for n in current_final if n not in target_tail]
    await repo.delete_steps_by_name(task.id, to_delete)
    for name in target_tail:
        step = await repo.upsert_step(task.id, name)
        step.status = StepStatus.pending
        step.attempt = 0
        step.started_at = None
        step.finished_at = None
        step.message = None
    await repo.session.flush()

def _reset_final_summary_artifacts(task: Task) -> None:
    artifact_root = Path(task.artifact_dir)
    if not artifact_root.exists():
        return
    summary_dir = artifact_root / "summary"
    outputs_dir = artifact_root / "outputs"
    for path in (
        summary_dir / "final.json",
        summary_dir / "final.md",
        outputs_dir / "summary.json",
        outputs_dir / "summary.md",
    ):
        path.unlink(missing_ok=True)

def _load_transcript_entries(artifact_dir: str | None) -> list[dict[str, Any]]:
    """Read outputs/transcript.json and return its `entries` list (each
    {start, end, text, speaker}), or [] when absent/malformed. Powers the
    clickable transcript of the players (vts-at8)."""
    if not artifact_dir:
        return []
    path = Path(artifact_dir) / "outputs" / "transcript.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    entries = payload.get("entries") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return []
    return [e for e in entries if isinstance(e, dict)]

def _load_raw_segments(artifact_dir: str | None) -> list[dict[str, Any]]:
    """Read asr/segments_raw.json's `segments` list (each carries the chunk
    offset + the inner ASR segments with per-sentence timings), or [] when
    absent. Powers the players' sentence-level split (vts-u6w)."""
    if not artifact_dir:
        return []
    path = Path(artifact_dir) / "asr" / "segments_raw.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    segments = payload.get("segments") if isinstance(payload, dict) else None
    if not isinstance(segments, list):
        return []
    return [s for s in segments if isinstance(s, dict)]

def player_blocks_from_artifacts(
    artifact_dir: str | None,
    *,
    language: str | None,
    names: dict[str, str],
) -> list[dict[str, Any]]:
    """Two-level transcript for a player: existing blocks (ASR segment /
    speaker turn) with clickable sentences inside, and a resolved speaker label
    instead of the raw SPEAKER_NN tag (vts-u6w). Derived on the fly from the
    stored artifacts — transcript.json itself is never rewritten.

    Knows nothing about tasks or recordings: the callers below resolve where
    the files are, which language labels the voices, and which voices have
    names. Both players (the recording page and the MCP view) render exactly
    this shape.
    """
    from vts.services.diarization.merge import speaker_label_word
    from vts.services.player_transcript import build_player_blocks

    entries = _load_transcript_entries(artifact_dir)
    if not entries:
        return []
    return build_player_blocks(
        entries,
        _load_raw_segments(artifact_dir),
        names=names,
        label_word=speaker_label_word(language),
    )


def shown_player_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What a player renders and nothing more: the resolved label and each
    sentence's start and text. The raw SPEAKER_NN tag stays on the server — a
    client should never have to decode it — and the payload stays small. Used
    by the MCP player view."""
    return [
        {
            "label": block.get("label") or "",
            "sentences": [
                {"start": s.get("start"), "text": s.get("text")}
                for s in block.get("sentences") or []
            ],
        }
        for block in blocks
    ]


async def _load_player_blocks(task: Any, session: AsyncSession) -> list[dict[str, Any]]:
    """Player blocks for a task: its recording's (vts-lzad), which owns the
    transcript. A task without a recording (a legacy row) has none."""
    recording = await Repo(session).recording_for_task(task.id)
    if recording is None:
        return []
    return await load_recording_player_blocks(recording, session)


async def load_recording_player_blocks(
    recording: Any, session: AsyncSession
) -> list[dict[str, Any]]:
    """Player blocks for a recording (vts-vtma.1), which outlives its task.

    Voice identification belongs to the recording (vts-0ze3), so the names
    stay when the task that produced it is deleted. A voice nobody named falls
    back to the plain speaker word, never the raw tag. The same rule as
    `RecordingInfo.people`.
    """
    names = await Repo(session).speaker_names_for_recording(
        recording.user_id, recording.id
    )
    return player_blocks_from_artifacts(
        recording.artifact_dir, language=recording_label_language(recording), names=names
    )


def recording_label_language(recording: Any) -> str | None:
    """The language a recording's unnamed voices are labelled in ("Голос 2",
    "Speaker 2"). The recording keeps the language it was transcribed in; the
    detection marker in its own outputs is the fallback, as it is for a task.
    One rule for every rendering of the transcript — player, subtitles over
    HTTP and over MCP — so the same voice carries the same label everywhere."""
    return recording.language or effective_language(
        {}, {"outputs": Path(str(recording.artifact_dir or "")) / "outputs"}
    )
