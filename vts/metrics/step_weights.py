"""Pure aggregation of per-step progress-bar weights from run durations.

DB-free and deterministic so both the one-off recompute script (vts-b6t) and
the per-user followup (vts-8cm) can reuse it. Median, not mean, for robustness.
Supports per-user window offset for adjusted divisors when summarizing.
"""
from __future__ import annotations

from collections import namedtuple
from statistics import fmean

StepDuration = namedtuple("StepDuration", ["name", "duration_sec", "window_total"])

# Step whose duration scales with the number of summary windows; stored per-window.
_PER_WINDOW_STEP = "summarize_windows"


def median(values: list[float]) -> float:
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2.0


def _per_window_divisor(window_total, window_offset: int) -> int | None:
    if not isinstance(window_total, int):
        return None
    divisor = window_total - window_offset
    return divisor if divisor >= 1 else None


def aggregate_step_weights(rows: list[StepDuration], *, window_offset: int = 0) -> dict[str, float]:
    buckets: dict[str, list[float]] = {}
    for row in rows:
        if row.name == _PER_WINDOW_STEP:
            divisor = _per_window_divisor(row.window_total, window_offset)
            if divisor is None:
                continue
            buckets.setdefault(row.name, []).append(row.duration_sec / divisor)
        else:
            buckets.setdefault(row.name, []).append(row.duration_sec)
    return {name: round(median(vals), 1) for name, vals in buckets.items() if vals}


def step_sample_counts(rows: list[StepDuration], *, window_offset: int = 0) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        if row.name == _PER_WINDOW_STEP:
            if _per_window_divisor(row.window_total, window_offset) is None:
                continue
        counts[row.name] = counts.get(row.name, 0) + 1
    return counts


def merge_with_seed(
    computed: dict[str, float],
    sample_counts: dict[str, int],
    *,
    min_samples: int,
    seed: dict[str, float],
) -> dict[str, float]:
    out: dict[str, float] = {}
    for step, seed_value in seed.items():
        if sample_counts.get(step, 0) >= min_samples and step in computed:
            out[step] = computed[step]
        else:
            out[step] = seed_value
    return out


def final_summary_fallback(rows: list[StepDuration], *, min_samples: int, seed_fallback: float) -> float:
    finals = [r.duration_sec for r in rows if r.name == "summarize_final"]
    if len(finals) >= min_samples:
        return round(median(finals), 1)
    return seed_fallback


# Seed weights recomputed one-off in vts-b6t (medians over completed runs,
# 2026-06-28). summarize_windows is per REAL window (total-1 convention).
SEED_STEP_WEIGHTS: dict[str, float] = {
    "download": 5.5,
    "extract_audio": 2.0,
    "trim_initial_silence": 0.3,
    "segment_audio": 1.2,
    "detect_language": 2.6,
    "transcribe_segments": 174.8,
    "merge_transcript": 0.1,
    "prepare_llama_model": 6.3,
    "prepare_summary_chunks": 0.1,
    "summarize_windows": 74.8,
}
SEED_FINAL_SUMMARY_FALLBACK: float = 514.4


# ---- Per-server step timings (vts-jc0q) ----
#
# What the time left and the bar's shares are computed from. Unlike the weights
# above they are the server's, not a user's, and a long step is measured
# against the length of the recording.

StepSample = namedtuple("StepSample", ["name", "duration_sec", "audio_sec"])
StepTimings = namedtuple("StepTimings", ["per_audio_second", "seconds"])

# Every prompt's step counts as one, under the summary's name: a prompt's own
# step is called after its id, which belongs to a user.
PROMPT_STEP = "summarize_final"

# Steps whose time grows with the recording; the rest take their usual time.
SCALED_STEPS: tuple[str, ...] = (
    "transcribe_segments", "diarize", "summarize_windows", PROMPT_STEP,
)


_OUTLIER = 3


def _capped_mean(values: list[float]) -> float:
    most = _OUTLIER * median(values)
    return fmean(min(value, most) for value in values)


def aggregate_step_timings(samples: list[StepSample], *, min_samples: int) -> StepTimings:
    """Per step: the mean seconds per second of audio for `SCALED_STEPS`, each
    sample counted as at most `_OUTLIER` times their median, and the median
    seconds for the rest. A step with fewer than `min_samples` is left
    out: the client then shows no time left rather than a guess.

    The long steps are added up, and means add up where medians of skewed
    values fall short. Over 130 finished runs, each estimated from the ten
    samples per step before it, the estimate came to 0.99 of the real time
    with the mean, capped or not (84% within 1.5 times), and to 0.97 with the
    median (82%). The cap is for the run that waited all night for the GPU.
    The other steps are seconds beside them, and one stuck download must not
    become everybody's."""
    buckets: dict[str, list[float]] = {}
    for sample in samples:
        value = sample.duration_sec
        if sample.name in SCALED_STEPS:
            if not sample.audio_sec or sample.audio_sec <= 0:
                continue
            value = sample.duration_sec / sample.audio_sec
        buckets.setdefault(sample.name, []).append(value)
    known = {n: v for n, v in buckets.items() if len(v) >= max(min_samples, 1)}
    return StepTimings(
        per_audio_second={n: round(_capped_mean(v), 4) for n, v in known.items() if n in SCALED_STEPS},
        seconds={n: round(median(v), 2) for n, v in known.items() if n not in SCALED_STEPS},
    )
