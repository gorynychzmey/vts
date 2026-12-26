from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from vts.db.models import StepStatus, Task
from vts.services.prompt_registry import parse_ref, ref_to_dict
from vts.services.task_status import in_processing

_TRANSCRIBED = (StepStatus.completed, StepStatus.skipped)


async def asr_progress_for_tasks(
    repo: Any, tasks: Iterable[Task],
) -> dict[uuid.UUID, tuple[int, int]]:
    """How many segments of how many each run has transcribed.

    While a run has transcription ahead of it or under way, the total is the
    cut's (`segments_manifest.json`), 0 while there is none. The rows alone do
    not tell: a rerun that keeps the cut starts without rows and writes them
    one by one, so three of twelve would read as three of three (vts-jc0q).
    """
    tasks = list(tasks)
    progress = dict(await repo.get_asr_progress_for_tasks([task.id for task in tasks]))
    for task in tasks:
        if not in_processing(task.status) or any(
            step.name == "transcribe_segments" and step.status in _TRANSCRIBED
            for step in task.steps
        ):
            continue
        total = _segments_cut(task.artifact_dir)
        done, _ = progress.get(task.id, (0, 0))
        progress[task.id] = (min(done, total), total)
    return progress


def _segments_cut(artifact_dir: str) -> int:
    """How many segments the audio was cut into, 0 when that is not known."""
    manifest = Path(artifact_dir) / "outputs" / "segments_manifest.json"
    try:
        segments = json.loads(manifest.read_text(encoding="utf-8")).get("segments")
    except (OSError, ValueError, AttributeError):
        return 0
    return len(segments) if isinstance(segments, list) else 0


def summary_progress_for_task(task: Task) -> tuple[int, int]:
    options = task.options if isinstance(task.options, dict) else {}
    if options.get("summary") is False:
        return (0, 0)
    prog = task.summary_progress
    if not isinstance(prog, dict):
        return (0, 0)
    current = prog.get("current", 0)
    total = prog.get("total", 0)
    return (max(int(current), 0), max(int(total), 0))


def selected_prompt_refs(options: dict) -> list[dict]:
    if isinstance(options, dict) and isinstance(options.get("prompts"), list):
        refs: list[dict] = []
        for entry in options["prompts"]:
            try:
                source, ref_id = parse_ref(entry)
            except (ValueError, TypeError):
                continue
            refs.append(ref_to_dict(source, ref_id))
        return refs
    summary = options.get("summary", True) if isinstance(options, dict) else True
    if summary is False:
        return []
    return [ref_to_dict("system", "summary")]
