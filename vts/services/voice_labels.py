"""One "Speaker N" numbering per recording (vts-0ze3).

The pipeline numbers unnamed voices by first appearance over the transcript
entries it stores (after folding away marginal voices and, on a re-render,
leaving out noise), and writes that numbering into transcript.txt, the summary
prompt and everything built from them. That stored text is what people read
and download, so it is the canonical numbering: every other surface (player
blocks, subtitles, the speakers list, the voice dialog) must agree with it.

The player blocks and subtitles number the stored entries directly. The
speakers list and the voice dialog also show voices the transcript does not
contain (dropped as marginal, or marked as noise); `voice_display_labels`
numbers those after the transcript's voices, in diarization order, so they
still get a stable number that collides with none of the transcript's.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from vts.services.diarization.merge import label_map


def _speakers_in(path: Path, key: str) -> list[str]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    return [
        str(item["speaker"])
        for item in items
        if isinstance(item, dict) and item.get("speaker") is not None
    ]


def voice_display_labels(
    outputs: Path, label_word: str, *, extra_labels: Iterable[str] = ()
) -> dict[str, str]:
    """Raw label -> "<label_word> N" for one recording's outputs directory.

    Order: the stored transcript entries first (the numbering the transcript
    text carries), then voices missing from them in diarization.json order,
    then voices only in `all_entries` (a recording archived without its
    diarization), then `extra_labels` (e.g. speaker_matches.json keys), so any
    label a caller shows gets some number. The keys come out in that order.
    """
    transcript = outputs / "transcript.json"
    order: list[Any] = [
        *_speakers_in(transcript, "entries"),
        *_speakers_in(outputs / "diarization.json", "segments"),
        *_speakers_in(transcript, "all_entries"),
        *(str(label) for label in extra_labels),
    ]
    return label_map([{"speaker": label} for label in order], label_word)
