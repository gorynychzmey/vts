"""The stages a reprocess can start from, and which one a settings change reaches.

A stage is a user-facing group of pipeline steps (vts-6ybt): the reprocess
dialog offers "Start from…" over these, not over the DAG's step names. Each
ordered option (`ORDER_OPTION_KEYS`) belongs to the first stage whose output it
changes, so a changed option pre-selects that stage and disables later ones.

Note that the groups are not contiguous in DAG order: `prepare_llama_model`
runs before `match_speakers` in `DAG_HEAD`, yet belongs to Clean text, which
comes after Speaker matching. A stage names the work, not a slice of the DAG.
"""
from __future__ import annotations

from enum import StrEnum
from typing import Any

from vts.pipeline.steps.transcription import normalize_language
from vts.services.prompt_registry import ref_key
from vts.services.recording_meta import ORDER_OPTION_KEYS
from vts.services.task_progress import selected_prompt_refs


class Stage(StrEnum):
    """Declared in pipeline order.

    `<`, `<=`, `>`, `>=` and `sorted()` follow that order. A plain StrEnum
    would compare its values alphabetically ("delivery" < "prompts"), so the
    comparisons are overridden; equality and hashing stay those of the string.
    A stage's value as a plain str compares in the same order; any other
    string raises TypeError, since handing it back to `str` would order it
    alphabetically. Other operands get `NotImplemented`.
    """

    download = "download"
    transcription = "transcription"
    diarization = "diarization"
    speaker_matching = "speaker_matching"
    clean_text = "clean_text"
    prompts = "prompts"
    delivery = "delivery"

    def _rank(self, other: object) -> tuple[int, int] | None:
        if isinstance(other, str) and not isinstance(other, Stage):
            try:
                other = Stage(other)
            except ValueError:
                raise TypeError(f"cannot order Stage against {other!r}") from None
        if not isinstance(other, Stage):
            return None
        return _ORDER[self], _ORDER[other]

    def __lt__(self, other: object) -> bool:
        ranks = self._rank(other)
        return NotImplemented if ranks is None else ranks[0] < ranks[1]

    def __le__(self, other: object) -> bool:
        ranks = self._rank(other)
        return NotImplemented if ranks is None else ranks[0] <= ranks[1]

    def __gt__(self, other: object) -> bool:
        ranks = self._rank(other)
        return NotImplemented if ranks is None else ranks[0] > ranks[1]

    def __ge__(self, other: object) -> bool:
        ranks = self._rank(other)
        return NotImplemented if ranks is None else ranks[0] >= ranks[1]


_ORDER: dict[Stage, int] = {stage: index for index, stage in enumerate(Stage)}

# Delivery has no step: it runs after the task completes. The Prompts stage
# also owns every `finalize:*` step, which is matched by prefix.
STAGE_STEPS: dict[Stage, tuple[str, ...]] = {
    Stage.download: ("download", "extract_audio", "trim_initial_silence", "segment_audio"),
    Stage.transcription: ("detect_language", "transcribe_segments"),
    Stage.diarization: ("diarize", "merge_transcript"),
    Stage.speaker_matching: ("match_speakers",),
    Stage.clean_text: (
        "prepare_llama_model",
        "prepare_summary_chunks",
        "summarize_windows",
        "pack_window_notes",
    ),
    Stage.prompts: ("summarize_final",),
    Stage.delivery: (),
}

_STEP_STAGE: dict[str, Stage] = {
    step: stage for stage, steps in STAGE_STEPS.items() for step in steps
}

# The first stage each ordered option changes the output of.
PARAMETER_STAGE: dict[str, Stage] = {
    "audio_only": Stage.download,
    "language": Stage.transcription,
    "transcript": Stage.transcription,
    "diarize": Stage.diarization,
    "speaker_no_manual_stop": Stage.speaker_matching,
    "prompts": Stage.prompts,
    "delivery": Stage.delivery,
}

# The first stage that works from the saved text alone. The stages before it
# need the recording's media; matching reads the voice prints diarization kept.
FIRST_STAGE_WITHOUT_MEDIA = Stage.speaker_matching

# What an absent key means: the defaults of a new task (TaskCreateRequest). A
# snapshot from an older run may lack a key the dialog now sends at its
# default, and that is not a change. Prompts default through
# `selected_prompt_refs`, delivery to none.
_SCALAR_DEFAULTS: dict[str, Any] = {
    "audio_only": False,
    "transcript": True,
    "diarize": False,
    "speaker_no_manual_stop": False,
}


def stage_of_step(step_name: str) -> Stage:
    """The stage a pipeline step belongs to. Raises KeyError for an unknown step."""
    if step_name.startswith("finalize:"):
        return Stage.prompts
    return _STEP_STAGE[step_name]


def _prompt_refs(options: dict | None) -> set[str]:
    """The prompts an order asks for, as "source:id" strings."""
    refs = selected_prompt_refs(options if isinstance(options, dict) else {})
    return {ref_key(ref["source"], ref["id"]) for ref in refs}


def _delivery_refs(options: dict | None) -> set[tuple[str, str]]:
    """The deliveries an order asks for, as (target id, variant) pairs."""
    raw = options.get("delivery") if isinstance(options, dict) else None
    out: set[tuple[str, str]] = set()
    for entry in raw if isinstance(raw, list) else ():
        if isinstance(entry, dict) and entry.get("deliver_to"):
            out.add((str(entry["deliver_to"]), str(entry.get("variant") or "")))
    return out


def _effective_flag(key: str, options: dict | None) -> bool:
    value = options.get(key) if isinstance(options, dict) else None
    return _SCALAR_DEFAULTS[key] if value is None else bool(value)


def _normalised(key: str, options: dict | None) -> Any:
    # What a run does with the order: without a transcript no prompt runs and
    # nobody is diarized, and without diarization no speaker is matched (the
    # new-task form sends them off in that case, as stage_dependency_error
    # requires). A legacy order without `prompts` but with the transcript off
    # names the summary fallback; it never ran.
    transcript = _effective_flag("transcript", options)
    if key == "prompts":
        return _prompt_refs(options) if transcript else set()
    if key == "diarize":
        return transcript and _effective_flag("diarize", options)
    if key == "speaker_no_manual_stop":
        return (
            transcript and _effective_flag("diarize", options)
            and _effective_flag("speaker_no_manual_stop", options)
        )
    if key == "delivery":
        return _delivery_refs(options)
    value = options.get(key) if isinstance(options, dict) else None
    if key == "language":
        return normalize_language(value)
    if value is None:
        return _SCALAR_DEFAULTS[key]
    return bool(value)


def diarizes(options: dict | None) -> bool:
    """Whether a run with these options tells the speakers apart."""
    return _normalised("diarize", options)


def first_changed_stage(old: dict | None, new: dict | None) -> Stage | None:
    """The earliest stage an ordered option changed between two orders.

    None when nothing changed. Prompts and delivery compare as sets, so a
    reordering is not a change.
    """
    changed = [
        PARAMETER_STAGE[key]
        for key in ORDER_OPTION_KEYS
        if _normalised(key, old) != _normalised(key, new)
    ]
    return min(changed, key=_ORDER.__getitem__) if changed else None


def changed_prompt_refs(old: dict | None, new: dict | None) -> tuple[set[str], set[str]]:
    """`(to_compute, removed)` prompt refs, as "source:id" strings.

    A prompt kept under the same ref is in neither set, even if its text was
    edited since: an order names prompts, not their contents.
    """
    before = _prompt_refs(old)
    after = _prompt_refs(new)
    return after - before, before - after


def selectable_stages(first_changed: Stage | None) -> list[Stage]:
    """The stages "Start from…" may offer.

    Every stage when nothing changed; otherwise the changed stage and the ones
    before it, since starting later would skip the change.
    """
    if first_changed is None:
        return list(Stage)
    limit = _ORDER[first_changed]
    return [stage for stage in Stage if _ORDER[stage] <= limit]
