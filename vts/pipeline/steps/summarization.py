from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from vts.core.config import Settings
from vts.db.repo import Repo
from vts.pipeline.steps.base import Step, StepState, log_payload
from vts.pipeline.steps.transcription import effective_language
from vts.pipeline.token_budget import (
    TokenBudgetConfig,
    SummarizationMetrics,
    compute_final_budget,
    compute_pack_budget,
    compute_segment_budget,
    derive_window_tokens,
    fits_in_context,
    fits_whole_transcript,
    is_context_overflow_error,
    uncap_segment_for_input,
    whole_transcript_possible,
)
from vts.services.diarization.merge import label_map, speaker_label_word
from vts.services.prompt_registry import list_system_prompts
from vts.services.summarizer import (
    inject_budget_vars,
    load_prompt,
    parse_json_response,
    split_utterances,
)
from vts.services.storage import write_json
from vts.metrics import QualityAnalyzer, cleaning_metrics

if TYPE_CHECKING:
    from vts.pipeline.context import PipelineContext


def utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


class _WholeTranscriptOverflow(Exception):
    """Whole-transcript rewrite hit a context overflow; carries the cause."""


_SEGMENT_PROMPT_FALLBACK = (
    "Rewrite the transcript segment as clean fluent text: remove fillers,"
    " interjections, false starts and repetitions, but keep all content,"
    " wording and order. Do not summarize."
)


# The rewrite prompt tells the model to clean up speech, which invites it to
# dissolve "Голос 2:" (or "Speaker 2:" for non-Russian recordings) into prose.
# Diarized tasks get an explicit instruction to keep the labels; undiarized
# ones must not carry this noise.
#
# The unlabelled-block clause is load-bearing, not hedging. The renderer emits
# a bare block for audio diarization never covered, and split_utterances merges
# a mid-transcript one into the PRECEDING utterance — so the model really does
# receive unlabelled text sitting under someone else's label. Saying "each
# utterance starts with a label" would be a lie the model acts on: it would
# attribute that text to the speaker above it, manufacturing the false claim
# the renderer deliberately refused to make.
def _keep_speakers_instruction(label_word: str) -> str:
    """Instruction quoting the label word actually in use.

    Must match what label_map (vts.services.diarization.merge) rendered for
    this recording's language, or the instruction quotes an example the model
    will never see (e.g. telling it to preserve "Голос 1:" in an English
    transcript that only ever contains "Speaker 1:").
    """
    return (
        " The text is a dialogue where an utterance may start with a speaker label"
        f' ("{label_word} 1:", "{label_word} 2:", ...). Keep every label exactly as'
        " it appears, at the start of that speaker's utterance. Never merge"
        " utterances from different speakers and never invent labels."
        " Some text carries no label — that means the speaker is unknown. Leave it"
        " unlabelled: never attribute it to a nearby speaker and never guess who"
        " said it."
    )


def rewrite_prompt(base_prompt: str, diarized: bool, language: str | None = "ru") -> str:
    """The window-rewrite prompt, with label preservation for diarized tasks.

    `language` picks the label word to quote (speaker_label_word: "Голос" for
    ru, "Speaker" otherwise) so the instruction matches what the renderer
    actually produced for this recording. Defaults to "ru" (-> "Голос", the
    pre-existing behavior) so callers that omit it — including tests pinning
    the original Russian-only instruction — are unaffected. Real callers
    (SummarizeWindowsStep) always pass the recording's actual
    effective_language() explicitly.
    """
    if not diarized:
        return base_prompt
    return base_prompt + _keep_speakers_instruction(speaker_label_word(language))


# --- summary domain helpers (pure module functions) -------------------------


def language_display_name(language: str | None) -> str:
    lang = (language or "en").strip().lower()
    mapping = {
        "en": "English",
        "ru": "Russian",
        "de": "German",
        "fr": "French",
        "es": "Spanish",
    }
    return mapping.get(lang, lang)


def render_prompt_with_language(prompt: str, language: str | None) -> str:
    value = language_display_name(language)
    return prompt.replace("${LANG}", value)


def tokenizer_path(settings: Settings) -> str | None:
    p = settings.llm_tokenizer_path
    return str(p) if p is not None else None


def stream_kwargs(
    settings: Settings,
    *,
    expected_output_tokens: int | None = None,
    input_tokens: int | None = None,
) -> dict[str, float | int]:
    """Streaming limits for one `chat_completion` call.

    Collected in one place because all four call sites pass the same six
    values; threading them individually would be six chances to diverge.

    `expected_output_tokens` is what scales the wall-clock ceiling to the size
    of the job. Without it `derive_stream_ceiling` has nothing to work from and
    returns the flat cap, so a small segment window would wait as long as a
    final summary before being called stuck (vts-svnj). It is passed only when
    the caller has a real estimate; a fabricated one would be worse than the
    cap, because it would cut generation short.
    """
    kwargs: dict[str, float | int] = {
        "stream_idle_timeout": float(settings.llm_stream_idle_timeout_seconds),
        "stream_first_chunk_timeout": float(
            settings.llm_stream_first_chunk_timeout_seconds
        ),
        "min_tokens_per_second": float(settings.llm_min_tokens_per_second),
        "ceiling_slack": float(settings.llm_ceiling_slack_multiplier),
        "ceiling_floor_seconds": int(settings.llm_ceiling_floor_seconds),
        "ceiling_cap_seconds": int(settings.llm_ceiling_cap_seconds),
    }
    if expected_output_tokens is not None:
        kwargs["expected_output_tokens"] = int(expected_output_tokens)
    if input_tokens is not None:
        # Sizes the wait for the FIRST token: prefill is linear in the prompt,
        # so a 50k-token final summary needs minutes before anything comes back
        # while a 1k window needs seconds (vts-0nx3).
        kwargs["input_tokens"] = int(input_tokens)
        # getattr with the client's own defaults: this helper is called with
        # stub settings objects in tests, and a missing knob must degrade to
        # the shipped default rather than crash the pipeline step.
        kwargs["prefill_tokens_per_second"] = float(
            getattr(settings, "llm_prefill_tokens_per_second", 44.0)
        )
        kwargs["first_chunk_cap_seconds"] = int(
            getattr(settings, "llm_first_chunk_cap_seconds", 2400)
        )
    return kwargs


async def count_tokens(
    ctx: "PipelineContext", text: str, *, timeout_seconds: int
) -> int:
    """Token count for `text` under the configured model and tokenizer.

    Every call site passed the same model/tokenizer pair, so only the text and
    the timeout are worth naming here (12 identical call sites before this).
    """
    return await ctx.llm.count_tokens(
        text=text,
        model=ctx.settings.llm_model,
        timeout_seconds=timeout_seconds,
        tokenizer_path=tokenizer_path(ctx.settings),
    )


def load_window_summaries(
    summary_dir: Path, st: StepState, *, missing_detail: str = ""
) -> list[Any]:
    """Read the window summaries, from the step dir or the outputs mirror.

    Both locations are load-bearing: `summary/windows.json` is what
    SummarizeWindowsStep writes, and `outputs/window_summaries.json` is the
    mirror that survives an artifact reset. Three steps read them, and each
    used to carry its own copy of this fallback — a rename in one place would
    have left the others looking for the old name.
    """
    windows_file = summary_dir / "windows.json"
    if not windows_file.exists():
        windows_file = st.dirs["outputs"] / "window_summaries.json"
    if not windows_file.exists():
        raise RuntimeError(f"Missing window summaries{missing_detail}")
    windows = json.loads(windows_file.read_text(encoding="utf-8")).get("windows", [])
    if not isinstance(windows, list):
        raise RuntimeError("Invalid window summaries payload")
    return windows


def restore_windows(
    output: Path, summary_dir: Path, total_windows: int
) -> dict[int, dict[str, Any]]:
    """Recover already-summarized windows so a resumed run skips them.

    Read from two places on purpose, because a crash can leave them
    disagreeing:

    * `windows.json` — written after every window, so it is the complete
      record right up to the moment the process died;
    * `window_NN.txt` — written first, one file per window, so a window can
      exist on disk with no line in `windows.json` yet.

    The per-file pass only fills gaps (`idx in windows_by_index` -> skip), so
    `windows.json` wins where both have an entry. Anything malformed is
    skipped rather than raising: a half-written file from a kill -9 must not
    make the whole step unresumable.

    Indices above `total_windows` are dropped — after the whole-transcript
    fallback re-chunks, the old run's higher-numbered windows describe a
    segmentation that no longer exists.
    """
    windows_by_index: dict[int, dict[str, Any]] = {}
    if output.exists():
        try:
            payload = json.loads(output.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            payload = {}
        raw_windows = payload.get("windows") if isinstance(payload, dict) else None
        if isinstance(raw_windows, list):
            for item in raw_windows:
                if not isinstance(item, dict):
                    continue
                raw_index = item.get("window_index")
                try:
                    idx = int(raw_index)
                except (TypeError, ValueError):
                    continue
                if idx < 1:
                    continue
                summary_payload = item.get("summary")
                path = item.get("path")
                if not isinstance(path, str) or not path.strip():
                    path = str(summary_dir / f"window_{idx:02d}.txt")
                windows_by_index[idx] = {
                    "window_index": idx,
                    "summary": summary_payload,
                    "path": path,
                }

    file_pattern = re.compile(r"^window_(\d+)\.txt$")
    for window_path in sorted(summary_dir.glob("window_*.txt")):
        match = file_pattern.match(window_path.name)
        if not match:
            continue
        idx = int(match.group(1))
        if idx in windows_by_index:
            continue
        content = window_path.read_text(encoding="utf-8")
        try:
            parsed = json.loads(content)
            summary: str | dict = parsed if isinstance(parsed, dict) else content
        except json.JSONDecodeError:
            summary = content
        windows_by_index[idx] = {
            "window_index": idx,
            "summary": summary,
            "path": str(window_path),
        }

    for idx in list(windows_by_index.keys()):
        if idx > total_windows:
            windows_by_index.pop(idx, None)
    return windows_by_index


def write_window_summaries(
    output: Path, output_mirror: Path, windows_by_index: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Persist the windows collected so far to both locations, in index order.

    Returns the ordered list, since callers need it right after writing.
    Written to both paths every time: a crash between the two would leave the
    mirror describing a different set of windows than the step dir.
    """
    ordered = [windows_by_index[idx] for idx in sorted(windows_by_index)]
    write_json(output, {"windows": ordered})
    write_json(output_mirror, {"windows": ordered})
    return ordered


def token_budget_config(settings: Settings, n_ctx: int) -> TokenBudgetConfig:
    _defaults = TokenBudgetConfig()
    s = settings

    def _get(name: str, default: object) -> object:
        return getattr(s, f"summary_{name}", default)

    return TokenBudgetConfig(
        n_ctx=n_ctx,
        safety_margin=int(_get("safety_margin", _defaults.safety_margin)),
        segment_ratio=float(_get("segment_ratio", _defaults.segment_ratio)),
        segment_min_ratio=float(_get("segment_min_ratio", _defaults.segment_min_ratio)),
        segment_max_ratio=float(_get("segment_max_ratio", _defaults.segment_max_ratio)),
        segment_min_floor=int(_get("segment_min_floor", _defaults.segment_min_floor)),
        segment_max_cap=int(_get("segment_max_cap", _defaults.segment_max_cap)),
        pack_ratio=float(_get("pack_ratio", _defaults.pack_ratio)),
        pack_min_ratio=float(_get("pack_min_ratio", _defaults.pack_min_ratio)),
        pack_max_ratio=float(_get("pack_max_ratio", _defaults.pack_max_ratio)),
        pack_min_floor=int(_get("pack_min_floor", _defaults.pack_min_floor)),
        pack_batch_max_input_tokens=int(_get("pack_batch_max_input_tokens", _defaults.pack_batch_max_input_tokens)),
        final_ratio=float(_get("final_ratio", _defaults.final_ratio)),
        final_min_ratio=float(_get("final_min_ratio", _defaults.final_min_ratio)),
        final_max_ratio=float(_get("final_max_ratio", _defaults.final_max_ratio)),
    )


def log_metrics(logger: logging.Logger, metrics: SummarizationMetrics) -> None:
    logger.info(
        "token_budget stage=%s input=%d target=%d actual=%d packing=%s pass_count=%d",
        metrics.stage_name,
        metrics.input_tokens,
        metrics.target_tokens,
        metrics.actual_output_tokens,
        metrics.packing_triggered,
        metrics.packing_pass_count,
    )


def participant_vars(named: list[str], anonymous: list[str]) -> dict[str, str]:
    """Participant lists as JSON arrays for ${NAMED_SPEAKERS}/${ANONYMOUS_SPEAKERS}.

    Code serializes, the prompt interprets: the prompt file states that either
    array may be empty, so an undiarized task substitutes "[]" rather than the
    code inventing wording. ensure_ascii=False keeps "Вася" readable in the
    prompt instead of escaping it to a \\u sequence the model reads as noise.
    """
    return {
        "NAMED_SPEAKERS": json.dumps(named, ensure_ascii=False),
        "ANONYMOUS_SPEAKERS": json.dumps(anonymous, ensure_ascii=False),
    }


def split_participants(
    entries: list[dict[str, Any]],
    names: dict[str, str],
    label_word: str,
) -> tuple[list[str], list[str]]:
    """Participants of this recording, split into named and anonymous.

    Derives both lists from label_map so the anonymous entries are exactly the
    labels the transcript renders ("Голос 2"), not a separately-invented
    numbering — listing a participant the text never mentions would be worse
    than listing none. Undiarized entries (no "speaker" key) yield two empty
    lists, which the prompt renders as empty JSON arrays.
    """
    mapping = label_map(entries, label_word, names=names)
    named: list[str] = []
    anonymous: list[str] = []
    for tag, rendered in mapping.items():
        if tag in names:
            named.append(rendered)
        else:
            anonymous.append(rendered)
    return named, anonymous


async def _participants_for_task(
    ctx: "PipelineContext", st: StepState, language: str | None,
) -> tuple[list[str], list[str]]:
    """Named and anonymous participants of this task, for the prompt vars.

    Reads the technical speaker tags back from transcript.json and resolves the
    named ones through the voice registry, so a person renamed or merged after
    transcription is reflected the next time a summary is built. Used by both
    the window and final-summary steps, since both prompts carry the lists.

    Degrades to empty lists on any missing/unreadable input — an absent
    participant list must never fail summarization.
    """
    transcript_json = st.dirs["outputs"] / "transcript.json"
    if not transcript_json.exists():
        return [], []
    try:
        payload = json.loads(transcript_json.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return [], []
    entries = payload.get("entries") if isinstance(payload, dict) else None
    if not isinstance(entries, list) or not entries:
        return [], []
    if st.recording_id is None:
        names: dict[str, str] = {}
    else:
        # The recording's names, whichever run made them: a run from Prompts
        # has none of its own (vts-6ybt).
        async with ctx.session_factory() as session:
            names = await Repo(session).speaker_names_for_recording(
                uuid.UUID(st.user_id), st.recording_id
            )
    return split_participants(entries, names, speaker_label_word(language))


def render_prompt_vars(
    prompt: str,
    *,
    language: str | None = None,
    input_tokens: int | None = None,
    target_tokens: int | None = None,
    target_ratio: float | None = None,
    named_speakers: list[str] | None = None,
    anonymous_speakers: list[str] | None = None,
) -> str:
    """Substitute every prompt template variable: language, budget, participants.

    Renamed from render_prompt_budget_vars once it grew past budget vars. The
    participant arrays always substitute (defaulting to empty) so a prompt file
    carrying ${NAMED_SPEAKERS} never leaks the raw placeholder to the model on
    an undiarized task.
    """
    if language is not None:
        prompt = render_prompt_with_language(prompt, language)
    prompt = inject_budget_vars(
        prompt,
        input_tokens=input_tokens,
        target_tokens=target_tokens,
        target_ratio=target_ratio,
    )
    for key, value in participant_vars(
        named_speakers or [], anonymous_speakers or []
    ).items():
        prompt = prompt.replace(f"${{{key}}}", value)
    return prompt


def extract_window_text(window: dict[str, Any]) -> str:
    summary = window.get("summary", {})
    if isinstance(summary, str):
        return summary.strip()
    if not isinstance(summary, dict):
        return str(summary).strip()
    # Legacy JSON dict summaries — check for raw/summary keys first
    for key in ("summary", "raw"):
        val = summary.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    # Legacy structured JSON summary — render as readable text
    parts: list[str] = []
    for key, val in summary.items():
        if key == "raw":
            continue
        if isinstance(val, list):
            parts.append(f"{key}: " + "; ".join(str(i) for i in val))
        elif isinstance(val, str) and val.strip():
            parts.append(f"{key}: {val.strip()}")
    return "\n".join(parts)


# --- PromptSource strategy ---------------------------------------------------


class PromptSource(Protocol):
    async def load_text(self, ctx, id, output_language, user_id) -> str: ...
    async def display_name(self, ctx, id, user_id) -> str: ...


class SystemPromptSource:
    """Registered system prompts (e.g. ``system/summary``)."""

    async def load_text(self, ctx, id, output_language, user_id) -> str:
        sysdef = next((p for p in list_system_prompts() if p.key == id), None)
        if sysdef is None:
            raise RuntimeError(f"unknown system prompt: {id}")
        # The user's copy, not the file: they may have edited it, and the copy
        # is created here if this is their first summary (vts-kujy).
        from vts.services.system_prompt import get_or_create_system_prompt

        async with ctx.session_factory() as session:
            prompt = await get_or_create_system_prompt(
                session, uuid.UUID(str(user_id)), ctx.settings.prompts_dir
            )
            text = prompt.system_prompt
            await session.commit()
        return render_prompt_with_language(text, output_language)

    async def display_name(self, ctx, id, user_id) -> str:
        sysdef = next((p for p in list_system_prompts() if p.key == id), None)
        return sysdef.i18n_name_key if sysdef else id


class UserPromptSource:
    """User-authored prompts stored in the DB (id is a UUID)."""

    async def load_text(self, ctx, id, output_language, user_id) -> str:
        # Defense-in-depth: validate the id BEFORE it is used to build any result
        # path. A user-source id must be a UUID; this rejects path-traversal ids
        # (e.g. "../../etc/passwd") regardless of downstream call ordering.
        try:
            uuid.UUID(id)
        except (ValueError, TypeError):
            raise RuntimeError(f"invalid user prompt id: {id!r}")
        async with ctx.session_factory() as session:
            repo = Repo(session)
            row = await repo.get_prompt(uuid.UUID(user_id), uuid.UUID(id))
        if row is None:
            raise RuntimeError(f"user prompt not found: {id}")
        return render_prompt_with_language(row.system_prompt, output_language)

    async def display_name(self, ctx, id, user_id) -> str:
        async with ctx.session_factory() as session:
            repo = Repo(session)
            row = await repo.get_prompt(uuid.UUID(user_id), uuid.UUID(id))
        return row.name if row is not None else id


def prompt_source_for(source: str) -> PromptSource:
    if source == "system":
        return SystemPromptSource()
    return UserPromptSource()


# --- Summarization steps ----------------------------------------------------


class PrepareLlamaModelStep(Step):
    name = "prepare_llama_model"
    lane = None

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        marker = st.dirs["outputs"] / "llama_model_ready.json"
        target_model = ctx.settings.llm_model
        if marker.exists():
            try:
                payload = json.loads(marker.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                payload = {}
            if isinstance(payload, dict) and str(payload.get("model", "")) == target_model:
                return True
        return False

    async def run(self, ctx: "PipelineContext", st: StepState) -> bool:
        marker = st.dirs["outputs"] / "llama_model_ready.json"
        target_model = ctx.settings.llm_model
        if marker.exists():
            try:
                payload = json.loads(marker.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                payload = {}
            if isinstance(payload, dict) and str(payload.get("model", "")) == target_model:
                return True

        await ctx.bus.publish_event(
            user_id=st.user_id,
            task_id=str(st.task_id),
            event="llama_model_progress",
            data={"status": "loading", "model": target_model},
        )
        st.logger.info("warming llama model: %s", target_model)
        try:
            st.logger.info("waiting for gpu slot: llama warmup")
            async with ctx.gpu_slot(st.task_id, st.user_id, "llm"):
                st.logger.info("gpu slot acquired: llama warmup")
                raw = await ctx.llm.chat_completion(
                    model=target_model,
                    system_prompt='Return compact JSON: {"status":"ready"}.',
                    user_prompt="Warm up model for upcoming summarization.",
                    timeout_seconds=1200,
                    max_tokens=32,
                    temperature=ctx.settings.llm_temperature,
                    top_p=ctx.settings.llm_top_p,
                    min_p=ctx.settings.llm_min_p,
                    repeat_penalty=ctx.settings.llm_repeat_penalty,
                    thinking=ctx.settings.llm_thinking,
                    **stream_kwargs(ctx.settings),
                )
            log_payload(st.logger, "llama warmup response", raw)
        except Exception as exc:
            await ctx.bus.publish_event(
                user_id=st.user_id,
                task_id=str(st.task_id),
                event="llama_model_progress",
                data={"status": "failed", "model": target_model, "error": str(exc)},
            )
            raise

        parsed = parse_json_response(raw)
        write_json(
            marker,
            {
                "model": target_model,
                "ready_at": utcnow().isoformat(),
                "response": parsed,
            },
        )
        await ctx.bus.publish_event(
            user_id=st.user_id,
            task_id=str(st.task_id),
            event="llama_model_progress",
            data={"status": "ready", "model": target_model},
        )
        st.logger.info("llama model is ready: %s", target_model)
        return True


class PrepareSummaryChunksStep(Step):
    name = "prepare_summary_chunks"
    lane = None

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        chunks_file = st.dirs["root"] / "summary" / "chunks.json"
        if not chunks_file.exists():
            return False
        # A chunks.json written before Task 8 (diarization label-preservation)
        # shipped has no "diarized" key at all. Treating that file as "done"
        # would let SummarizeWindowsStep read diarized=False back via
        # chunks_payload.get("diarized", False) and silently drop the
        # keep-labels instruction for exactly the in-flight tasks caught
        # mid-rollout. `run` below always writes "diarized" (True or False),
        # so a missing key can only mean a stale pre-rollout file — treat it
        # as not-done so it gets recomputed. `run` itself is idempotent here:
        # it derives chunks purely from transcript.json, which resume never
        # mutates, so recomputing is safe and yields the same chunks plus the
        # now-present "diarized" flag.
        try:
            payload = json.loads(chunks_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return False
        if not isinstance(payload, dict) or "diarized" not in payload:
            return False
        return True

    async def run(self, ctx: "PipelineContext", st: StepState) -> bool:
        summary_dir = st.dirs["root"] / "summary"
        summary_dir.mkdir(parents=True, exist_ok=True)
        chunks_file = summary_dir / "chunks.json"
        if chunks_file.exists() and await self.already_done(ctx, st):
            # Reuse the same staleness check as already_done: a file missing
            # the "diarized" key predates this fix and must be recomputed
            # rather than treated as a valid, already-complete result.
            return True

        transcript_json = st.dirs["outputs"] / "transcript.json"
        if not transcript_json.exists():
            raise RuntimeError("Missing transcript for summarization")
        transcript = json.loads(transcript_json.read_text(encoding="utf-8")).get("text", "")
        if not isinstance(transcript, str) or not transcript.strip():
            st.logger.info("summary chunks skipped: empty transcript")
            # "diarized" must be present (not just correct) so the new
            # already_done staleness check doesn't treat this payload as
            # pre-rollout and re-run this step on every resume.
            empty_payload = {"chunks": [], "segmentation": "split", "diarized": False}
            write_json(chunks_file, empty_payload)
            write_json(st.dirs["outputs"] / "summary_chunks.json", empty_payload)
            return True

        # Labels in the text are the signal — not the task option — because a
        # diarized task with one speaker renders flat text and needs no special
        # handling downstream.
        diarized = len(split_utterances(transcript)) > 1

        st.logger.info("summary chunk preparation started")
        mode = str(getattr(ctx.settings, "summary_segmentation", "auto") or "auto")
        budget_cfg = token_budget_config(ctx.settings, await ctx.get_n_ctx(st.task_id, st.logger))
        timeout_seconds = int(getattr(ctx.settings, "llm_chat_timeout_seconds", 600))
        segment_prompt = render_prompt_with_language(
            load_prompt(ctx.settings.prompts_dir, "segment_prompt.md", _SEGMENT_PROMPT_FALLBACK),
            effective_language(st.task_options, st.dirs),
        )
        prompt_tokens = await count_tokens(ctx, segment_prompt, timeout_seconds=timeout_seconds)
        transcript_tokens = await count_tokens(ctx, transcript, timeout_seconds=timeout_seconds)

        send_whole = False
        if mode == "never":
            if not whole_transcript_possible(budget_cfg, prompt_tokens, transcript_tokens):
                raise RuntimeError(
                    f"summary segmentation=never: transcript (~{transcript_tokens} tokens)"
                    f" cannot fit the model context window (n_ctx={budget_cfg.n_ctx})"
                    " in one piece"
                )
            send_whole = True
        elif mode == "auto":
            send_whole = fits_whole_transcript(budget_cfg, prompt_tokens, transcript_tokens)

        if send_whole:
            chunks = [transcript]
            st.logger.info(
                "summary segmentation: whole transcript (mode=%s tokens=%d prompt=%d n_ctx=%d)",
                mode, transcript_tokens, prompt_tokens, budget_cfg.n_ctx,
            )
        else:
            window_tokens = derive_window_tokens(
                budget_cfg,
                prompt_tokens,
                cap=int(getattr(ctx.settings, "summary_segment_window_cap", 8192)),
                floor=int(getattr(ctx.settings, "summary_segment_window_floor", 2000)),
            )
            st.logger.info(
                "summary segmentation: split (mode=%s tokens=%d window=%d n_ctx=%d)",
                mode, transcript_tokens, window_tokens, budget_cfg.n_ctx,
            )
            chunks = await ctx.llm.chunk_text(
                text=transcript,
                model=ctx.settings.llm_model,
                window_tokens=window_tokens,
                tokenizer_path=tokenizer_path(ctx.settings),
                split_on_utterances=diarized,
            )
        payload = {"chunks": chunks, "segmentation": "whole" if send_whole else "split", "diarized": diarized}
        st.logger.info("summary chunk preparation finished: %s windows", len(chunks))
        write_json(chunks_file, payload)
        write_json(st.dirs["outputs"] / "summary_chunks.json", payload)
        return True


class SummarizeWindowsStep(Step):
    """Stage A — turn the transcript into one summary per window.

    Runs in one of two modes, decided upstream by PrepareSummaryChunksStep and
    read back from `chunks.json`:

    * `whole` — a single chunk holding the entire transcript, rewritten in one
      LLM call. Cheaper and better, but only viable if it fits in n_ctx.
    * `split` — many chunks, one call each.

    `whole` is attempted optimistically and can still fail at call time, so
    this step owns the fallback into `split` (see `run`).
    """

    name = "summarize_windows"
    lane = None

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        output = st.dirs["root"] / "summary" / "windows.json"
        if not output.exists():
            return False
        try:
            payload = json.loads(output.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return False
        windows = payload.get("windows") if isinstance(payload, dict) else None
        return isinstance(windows, list)

    async def run(self, ctx: "PipelineContext", st: StepState) -> bool:
        """Summarize every window, resuming and re-chunking as needed.

        Two things make this longer than a loop over chunks.

        **Resume.** Windows already summarized by a previous attempt are
        recovered by `restore_windows` and skipped; when every window is
        already present the step rewrites its outputs and returns without a
        single LLM call. Each window is persisted as soon as it comes back
        (its own `window_NN.txt`, then both windows.json copies), so an
        interrupted run never loses more than the window in flight.

        **Whole-transcript fallback.** In `whole` mode the one call can exceed
        the context window in a way only the LLM can report. That surfaces as
        `_WholeTranscriptOverflow`, caught by the `while True` loop, which
        re-chunks the transcript into `split` windows, resets the accumulated
        state and starts over — hence a loop rather than straight-line code.
        The reset is deliberate: windows summarized under the old
        segmentation describe spans that no longer exist.

        Returns True; failures raise.
        """
        summary_dir = st.dirs["root"] / "summary"
        summary_dir.mkdir(parents=True, exist_ok=True)
        output = summary_dir / "windows.json"
        output_mirror = st.dirs["outputs"] / "window_summaries.json"

        output_language = effective_language(st.task_options, st.dirs)
        chunks_file = summary_dir / "chunks.json"
        if not chunks_file.exists():
            chunks_file = st.dirs["outputs"] / "summary_chunks.json"
        if not chunks_file.exists():
            raise RuntimeError("Missing summary chunks")
        chunks_payload = json.loads(chunks_file.read_text(encoding="utf-8"))
        chunks = chunks_payload.get("chunks") if isinstance(chunks_payload, dict) else None
        if not isinstance(chunks, list):
            raise RuntimeError("Invalid summary chunks payload")
        whole_mode = chunks_payload.get("segmentation") == "whole"
        # Read the diarization flag back from the chunks payload (written by
        # PrepareSummaryChunksStep) so the rewrite prompt keeps speaker labels
        # for exactly the tasks that carry them.
        diarized = bool(chunks_payload.get("diarized", False))
        total_windows = len(chunks)

        segment_prompt = rewrite_prompt(
            render_prompt_with_language(
                load_prompt(ctx.settings.prompts_dir, "segment_prompt.md", _SEGMENT_PROMPT_FALLBACK),
                output_language,
            ),
            diarized,
            output_language,
        )

        # Who is in this recording, for ${NAMED_SPEAKERS}/${ANONYMOUS_SPEAKERS}.
        # Empty for an undiarized task, which renders as empty JSON arrays. The
        # overflow re-chunk path loops back through the same render below, so
        # this one resolution covers both segmentation routes.
        named_speakers, anonymous_speakers = await _participants_for_task(
            ctx, st, output_language
        )

        windows_by_index = restore_windows(output, summary_dir, total_windows)

        restored = sum(1 for idx in windows_by_index if 1 <= idx <= total_windows)
        if restored:
            st.logger.info("restored summarized windows: %s/%s", restored, total_windows)
        if restored == total_windows:
            ordered = write_window_summaries(output, output_mirror, windows_by_index)
            redacted_path = st.dirs["outputs"] / "redacted_transcript.txt"
            redacted_path.write_text(
                "".join(str(w.get("summary", "")).rstrip("\n") + "\n\n" for w in ordered),
                encoding="utf-8",
            )
            await ctx.persist_content(st.task_id, redacted_path=str(redacted_path))
            st.logger.info("window summaries already complete: %s", total_windows)
            return True

        st.logger.info("window summarization started: %s windows", len(chunks))
        budget_cfg = token_budget_config(ctx.settings, await ctx.get_n_ctx(st.task_id, st.logger))
        total_parts = len(chunks) + 1
        # A whole-transcript rewrite generates output comparable to the input
        # size — that is final-stage territory, not a 2k-window call.
        timeout_seconds = int(
            getattr(ctx.settings, "llm_final_timeout_seconds", 1800)
            if whole_mode
            else getattr(ctx.settings, "llm_chat_timeout_seconds", 600)
        )
        redacted_path = st.dirs["outputs"] / "redacted_transcript.txt"
        redacted_path.write_text(
            "".join(
                str(windows_by_index[i].get("summary", "")).rstrip("\n") + "\n\n"
                for i in sorted(windows_by_index)
            ),
            encoding="utf-8",
        )
        await ctx.persist_content(st.task_id, redacted_path=str(redacted_path))
        while True:
            try:
                for idx, chunk in enumerate(chunks, start=1):
                    await ctx.check_paused(st.task_id)
                    if idx in windows_by_index:
                        st.logger.info("window %s/%s already summarized, skipping", idx, len(chunks))
                        await ctx.bus.publish_event(
                            user_id=st.user_id,
                            task_id=str(st.task_id),
                            event="summary_progress",
                            data={"current": idx, "total": total_parts},
                            throttle_key="summary_progress",
                        )
                        await ctx.persist_summary_progress(st.task_id, idx, total_parts)
                        continue
                    st.logger.info("summarizing window %s/%s", idx, len(chunks))

                    # Stage A: adaptive token budget
                    user_prompt = f"Window {idx}/{len(chunks)}\n\n{chunk}"
                    input_tokens = await count_tokens(ctx, user_prompt, timeout_seconds=timeout_seconds)
                    window_cfg = uncap_segment_for_input(budget_cfg, input_tokens)
                    target_tokens, min_out, max_out = compute_segment_budget(input_tokens, window_cfg)
                    budgeted_prompt = render_prompt_vars(
                        segment_prompt,
                        input_tokens=input_tokens,
                        target_tokens=target_tokens,
                        target_ratio=window_cfg.segment_ratio,
                        named_speakers=named_speakers,
                        anonymous_speakers=anonymous_speakers,
                    )
                    st.logger.info(
                        "window %s/%s token_budget input=%d target=%d min=%d max=%d",
                        idx, len(chunks), input_tokens, target_tokens, min_out, max_out,
                    )
                    st.logger.info("waiting for gpu slot: summarize window %s/%s", idx, len(chunks))
                    _win_t_q0 = time.monotonic()
                    async with ctx.gpu_slot(st.task_id, st.user_id, "llm"):
                        _win_t_q_ms = round((time.monotonic() - _win_t_q0) * 1000)
                        st.logger.info("gpu slot acquired: summarize window %s/%s", idx, len(chunks))
                        _win_t0 = time.monotonic()
                        try:
                            raw = await ctx.llm.chat_completion(
                                model=ctx.settings.llm_model,
                                system_prompt=budgeted_prompt,
                                user_prompt=user_prompt,
                                timeout_seconds=timeout_seconds,
                                temperature=ctx.settings.llm_temperature,
                                top_p=ctx.settings.llm_top_p,
                                min_p=ctx.settings.llm_min_p,
                                repeat_penalty=ctx.settings.llm_repeat_penalty,
                                use_json_format=False,
                                thinking=ctx.settings.llm_thinking,
                                num_ctx=budget_cfg.n_ctx,
                                **stream_kwargs(ctx.settings, expected_output_tokens=max_out, input_tokens=input_tokens),
                            )
                        except RuntimeError as exc:
                            if whole_mode and is_context_overflow_error(str(exc)):
                                mode = str(getattr(ctx.settings, "summary_segmentation", "auto") or "auto")
                                if mode == "never":
                                    raise RuntimeError(
                                        "summary segmentation=never: the model cannot process"
                                        f" the transcript in one piece (n_ctx={budget_cfg.n_ctx}): {exc}"
                                    ) from exc
                                raise _WholeTranscriptOverflow() from exc
                            raise
                        _win_t_ms = round((time.monotonic() - _win_t0) * 1000)
                    actual_output_tokens = await count_tokens(ctx, raw, timeout_seconds=timeout_seconds)
                    log_metrics(st.logger, SummarizationMetrics(
                        stage_name="segment",
                        input_tokens=input_tokens,
                        target_tokens=target_tokens,
                        actual_output_tokens=actual_output_tokens,
                    ))
                    log_payload(st.logger, f"llm window response index={idx}", raw, max_chars=200)
                    _win_em = ctx.get_emitter(st.task_id)
                    if _win_em:
                        _n_ctx = budget_cfg.n_ctx
                        _win_em.emit({
                            "stage": "summarize.segment",
                            "status": "ok",
                            "segment_id": idx,
                            "t_wall_ms": _win_t_ms,
                            "t_queue_ms": _win_t_q_ms,
                            "llm_prompt_tokens": input_tokens,
                            "llm_completion_tokens": actual_output_tokens,
                            "llm_total_tokens": input_tokens + actual_output_tokens,
                            "llm_tok_per_s": round(actual_output_tokens / (_win_t_ms / 1000), 2) if _win_t_ms > 0 else None,
                            "llm_ctx_utilization": round(input_tokens / _n_ctx, 4) if _n_ctx > 0 else None,
                            "retries": 0,
                            **QualityAnalyzer(
                                shingle_n=ctx.settings.metrics_redundancy_shingle_n,
                                simhash_bits=ctx.settings.metrics_redundancy_simhash_bits,
                                max_hamming=ctx.settings.metrics_redundancy_max_hamming,
                            ).analyze(
                                summary_text=raw,
                                transcript_text=chunk,
                                prompt_tokens=input_tokens,
                                completion_tokens=actual_output_tokens,
                            ),
                            **cleaning_metrics(raw, chunk),
                        })
                    window_path = summary_dir / f"window_{idx:02d}.txt"
                    window_path.write_text(raw, encoding="utf-8")
                    windows_by_index[idx] = {"window_index": idx, "summary": raw, "path": str(window_path)}
                    ordered = write_window_summaries(output, output_mirror, windows_by_index)
                    redacted_path = st.dirs["outputs"] / "redacted_transcript.txt"
                    with redacted_path.open("a", encoding="utf-8") as rf:
                        rf.write(raw.rstrip("\n") + "\n\n")
                    await ctx.bus.publish_event(
                        user_id=st.user_id,
                        task_id=str(st.task_id),
                        event="segment_summary_text",
                        data={"index": idx, "total": total_windows, "text": raw},
                    )
                    await ctx.bus.publish_event(
                        user_id=st.user_id,
                        task_id=str(st.task_id),
                        event="summary_progress",
                        data={"current": idx, "total": total_parts},
                        throttle_key="summary_progress",
                    )
                    await ctx.persist_summary_progress(st.task_id, idx, total_parts)
            except _WholeTranscriptOverflow as overflow:
                st.logger.warning(
                    "whole-transcript rewrite exceeded the context window; "
                    "falling back to segmentation: %s",
                    overflow.__cause__,
                )
                prompt_tokens = await count_tokens(ctx, segment_prompt, timeout_seconds=int(getattr(ctx.settings, "llm_chat_timeout_seconds", 600)))
                window_tokens = derive_window_tokens(
                    budget_cfg,
                    prompt_tokens,
                    cap=int(getattr(ctx.settings, "summary_segment_window_cap", 8192)),
                    floor=int(getattr(ctx.settings, "summary_segment_window_floor", 2000)),
                )
                chunks = await ctx.llm.chunk_text(
                    text=chunks[0],
                    model=ctx.settings.llm_model,
                    window_tokens=window_tokens,
                    tokenizer_path=tokenizer_path(ctx.settings),
                    split_on_utterances=diarized,
                )
                split_payload = {"chunks": chunks, "segmentation": "split", "diarized": diarized}
                write_json(summary_dir / "chunks.json", split_payload)
                write_json(st.dirs["outputs"] / "summary_chunks.json", split_payload)
                whole_mode = False
                windows_by_index = {}
                total_windows = len(chunks)
                total_parts = len(chunks) + 1
                timeout_seconds = int(getattr(ctx.settings, "llm_chat_timeout_seconds", 600))
                redacted_path.write_text("", encoding="utf-8")
                await ctx.persist_content(st.task_id, redacted_path=str(redacted_path))
                await ctx.bus.publish_event(
                    user_id=st.user_id,
                    task_id=str(st.task_id),
                    event="summary_progress",
                    data={"current": 0, "total": total_parts},
                    throttle_key="summary_progress",
                )
                await ctx.persist_summary_progress(st.task_id, 0, total_parts)
                st.logger.info("fallback segmentation: %s windows", len(chunks))
                continue
            break
        ordered = write_window_summaries(output, output_mirror, windows_by_index)
        st.logger.info("window summaries generated: %s", len(ordered))
        return True


class PackWindowNotesStep(Step):
    """Stage B — pack/dedup window notes so they fit in the final context budget.

    If prompt + notes + estimated output + safety margin already fit within n_ctx,
    the step is a no-op (writes the passthrough marker and exits).  Otherwise it
    compresses notes in batches until they fit.
    """

    name = "pack_window_notes"
    lane = None

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        packed_file = st.dirs["root"] / "summary" / "packed_notes.json"
        return packed_file.exists()

    async def run(self, ctx: "PipelineContext", st: StepState) -> bool:
        """Compact the window notes until prompt + notes fit the final budget.

        The common case is a no-op: if everything already fits, the step still
        writes `packed_notes.json` with `packing_triggered=False` so
        FinalizePromptStep has one file to read either way, and so a rerun can
        tell "packing was not needed" from "packing has not run yet".

        When it does not fit, notes are compressed in passes. Each pass groups
        them into batches under `pack_batch_max_input_tokens`, summarizes each
        batch into one note, and re-measures. The loop continues while the
        result still does not fit AND there is more than nothing left to
        compress — that second condition is what stops a transcript which
        cannot be squeezed further from looping forever.

        Returns True; failures raise.
        """
        summary_dir = st.dirs["root"] / "summary"
        summary_dir.mkdir(parents=True, exist_ok=True)
        packed_file = summary_dir / "packed_notes.json"
        if packed_file.exists():
            return True

        # Load window notes
        windows = load_window_summaries(
            summary_dir, st, missing_detail=" for packing step"
        )

        output_language = effective_language(st.task_options, st.dirs)
        timeout_seconds = int(getattr(ctx.settings, "llm_final_timeout_seconds", 1800))
        budget_cfg = token_budget_config(ctx.settings, await ctx.get_n_ctx(st.task_id, st.logger))

        # Load final prompt to measure its token cost. It has to be the user's
        # own copy: an edited prompt of a different length changes the budget
        # left for the notes, so measuring the file would misbudget the pack.
        from vts.services.system_prompt import get_or_create_system_prompt

        async with ctx.session_factory() as session:
            _sys_prompt = await get_or_create_system_prompt(
                session, uuid.UUID(str(st.user_id)), ctx.settings.prompts_dir
            )
            _sys_text = _sys_prompt.system_prompt
            await session.commit()
        final_prompt_text = render_prompt_vars(
            render_prompt_with_language(_sys_text, output_language),
        )
        final_prompt_tokens = await count_tokens(ctx, final_prompt_text, timeout_seconds=timeout_seconds)
        st.logger.info(
            "pack_window_notes: final_prompt_tokens=%d",
            final_prompt_tokens,
        )

        # Count total tokens of all notes
        notes_texts: list[str] = [extract_window_text(w) for w in windows]
        note_token_counts: list[int] = []
        for text in notes_texts:
            tc = await count_tokens(ctx, text, timeout_seconds=timeout_seconds)
            note_token_counts.append(tc)
        total_notes_tokens = sum(note_token_counts)

        packing_triggered = not fits_in_context(budget_cfg, final_prompt_tokens, total_notes_tokens)
        st.logger.info(
            "pack_window_notes: total_notes_tokens=%d packing_needed=%s",
            total_notes_tokens,
            packing_triggered,
        )

        packing_pass_count = 0

        if packing_triggered:
            pack_prompt_template = render_prompt_with_language(
                load_prompt(
                    ctx.settings.prompts_dir,
                    "pack_prompt.md",
                    "Integrate and deduplicate the following notes. "
                    "Target output: ~${TARGET_WORDS} words (~${TARGET_RATIO}% of input, input: ~${INPUT_WORDS} words).\n"
                    "Output language: ${LANG}.",
                ),
                output_language,
            )

            current_texts = notes_texts
            current_token_counts = note_token_counts

            while not fits_in_context(budget_cfg, final_prompt_tokens, total_notes_tokens) and len(current_texts) > 0:
                packing_pass_count += 1
                st.logger.info(
                    "packing pass %d: total_tokens=%d notes=%d",
                    packing_pass_count,
                    total_notes_tokens,
                    len(current_texts),
                )

                # Split notes into batches not exceeding pack_batch_max_input_tokens
                batches: list[list[str]] = []
                current_batch: list[str] = []
                current_batch_tokens = 0
                for note_text, note_tc in zip(current_texts, current_token_counts):
                    if (
                        current_batch
                        and current_batch_tokens + note_tc > budget_cfg.pack_batch_max_input_tokens
                    ):
                        batches.append(current_batch)
                        current_batch = []
                        current_batch_tokens = 0
                    current_batch.append(note_text)
                    current_batch_tokens += note_tc
                if current_batch:
                    batches.append(current_batch)

                new_texts: list[str] = []
                new_token_counts: list[int] = []
                for b_idx, batch in enumerate(batches, 1):
                    await ctx.check_paused(st.task_id)
                    batch_input = "\n\n".join(batch)
                    batch_input_tokens = await count_tokens(ctx, batch_input, timeout_seconds=timeout_seconds)
                    target_tokens, min_out, max_out = compute_pack_budget(
                        batch_input_tokens, budget_cfg
                    )
                    pack_system_prompt = render_prompt_vars(
                        pack_prompt_template,
                        input_tokens=batch_input_tokens,
                        target_tokens=target_tokens,
                        target_ratio=budget_cfg.pack_ratio,
                    )
                    st.logger.info(
                        "pack batch %d/%d: input=%d target=%d min=%d max=%d",
                        b_idx, len(batches), batch_input_tokens, target_tokens, min_out, max_out,
                    )
                    async with ctx.gpu_slot(st.task_id, st.user_id, "llm"):
                        packed_text = await ctx.llm.chat_completion(
                            model=ctx.settings.llm_model,
                            system_prompt=pack_system_prompt,
                            user_prompt=batch_input,
                            timeout_seconds=timeout_seconds,
                            temperature=ctx.settings.llm_temperature,
                            top_p=ctx.settings.llm_top_p,
                            min_p=ctx.settings.llm_min_p,
                            repeat_penalty=ctx.settings.llm_repeat_penalty,
                            use_json_format=False,
                            thinking=ctx.settings.llm_thinking,
                            num_ctx=budget_cfg.n_ctx,
                            **stream_kwargs(ctx.settings, expected_output_tokens=max_out, input_tokens=batch_input_tokens),
                        )
                    packed_tc = await count_tokens(ctx, packed_text, timeout_seconds=timeout_seconds)
                    log_metrics(st.logger, SummarizationMetrics(
                        stage_name="pack",
                        input_tokens=batch_input_tokens,
                        target_tokens=target_tokens,
                        actual_output_tokens=packed_tc,
                        packing_triggered=True,
                        packing_pass_count=packing_pass_count,
                    ))
                    new_texts.append(packed_text)
                    new_token_counts.append(packed_tc)

                current_texts = new_texts
                current_token_counts = new_token_counts
                total_notes_tokens = sum(current_token_counts)

                # Guard: stop if packing produced a single note and still doesn't fit
                if len(current_texts) == 1 and not fits_in_context(budget_cfg, final_prompt_tokens, total_notes_tokens):
                    st.logger.warning(
                        "packing converged to a single note but still exceeds budget "
                        "(%d tokens); proceeding anyway",
                        total_notes_tokens,
                    )
                    break

            notes_texts = current_texts

        write_json(
            packed_file,
            {
                "notes": notes_texts,
                "packing_triggered": packing_triggered,
                "packing_pass_count": packing_pass_count,
                "total_notes_tokens": total_notes_tokens,
            },
        )
        st.logger.info(
            "pack_window_notes complete: notes=%d total_tokens=%d packing_triggered=%s passes=%d",
            len(notes_texts),
            total_notes_tokens,
            packing_triggered,
            packing_pass_count,
        )
        return True


class FinalizePromptStep(Step):
    """Stage C — render the final document for one selected prompt.

    Created by ``resolve_step`` (not in STEP_REGISTRY): ``summarize_final`` maps
    to ``FinalizePromptStep(source="system", id="summary")`` and ``finalize:*``
    to the parsed source/id. The prompt text and display name are resolved via a
    PromptSource strategy (system vs. user).
    """

    name = "finalize"
    lane = None

    def __init__(self, source: str, id: str) -> None:
        self.source = source
        self.id = id

    def _paths(self, st: StepState) -> tuple[bool, Path, Path, Path]:
        is_summary = self.source == "system" and self.id == "summary"
        summary_dir = st.dirs["root"] / "summary"
        summary_dir.mkdir(parents=True, exist_ok=True)
        if is_summary:
            summary_json = summary_dir / "final.json"
            summary_md = summary_dir / "final.md"
        else:
            results_dir = summary_dir / "results"
            results_dir.mkdir(parents=True, exist_ok=True)
            summary_json = results_dir / f"{self.source}__{self.id}.json"
            summary_md = results_dir / f"{self.source}__{self.id}.md"
        return is_summary, summary_dir, summary_json, summary_md

    def _validate_id(self) -> None:
        # Defense-in-depth: validate the id BEFORE it is used to build any result
        # path. A user-source id must be a UUID; this rejects path-traversal ids
        # (e.g. "../../etc/passwd") regardless of downstream call ordering.
        if self.source == "user":
            try:
                uuid.UUID(self.id)
            except (ValueError, TypeError):
                raise RuntimeError(f"invalid user prompt id: {self.id!r}")

    async def _restore_if_present(self, ctx: "PipelineContext", st: StepState) -> bool:
        """Validate the id, and if the result files already exist, re-index them
        (summary_path for the system summary, prompt_results otherwise) and report
        completion. Shared by already_done (resume probe) and run (re-entry guard)
        so the pre-flight stays single-sourced."""
        self._validate_id()
        is_summary, _summary_dir, summary_json, summary_md = self._paths(st)
        if not (summary_json.exists() and summary_md.exists()):
            return False
        if is_summary:
            async with ctx.session_factory() as session:
                repo = Repo(session)
                task = await repo.get_task_by_id(st.task_id)
                if task is None:
                    raise RuntimeError("task not found during final summary restore")
                summary_path = str(summary_md)
                recording = await repo.recording_for_task(task.id)
                if recording is not None and recording.summary_path != summary_path:
                    await repo.set_task_content(task, summary_path=summary_path)
                    await session.commit()
        else:
            name = await prompt_source_for(self.source).display_name(ctx, self.id, st.user_id)
            await ctx.persist_prompt_result(st.task_id, self.source, self.id, name, str(summary_md))
        return True

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        return await self._restore_if_present(ctx, st)

    async def run(self, ctx: "PipelineContext", st: StepState) -> bool:
        """Render the final document for this step's prompt.

        Input is whichever of the two upstream artifacts exists:
        `packed_notes.json` when PackWindowNotesStep ran, else the window
        summaries. Both are reached through the same branch, so the fallback
        is not an error case — a task whose notes already fit produces no
        packed notes under the older artifact layout.

        A previous run's output is restored by `_restore_if_present` before
        anything else, which is what makes "restart final summary only" cheap:
        re-running this step alone does not re-summarize the windows.

        For the built-in summary prompt the result is also written back to the
        task row, so the API can serve it without touching the artifact dir.

        Returns True; failures raise.
        """
        source = self.source
        id = self.id
        if await self._restore_if_present(ctx, st):
            return True

        # id already validated in _restore_if_present; reuse the same path layout
        # for the fresh summarization below.
        is_summary, summary_dir, summary_json, summary_md = self._paths(st)
        output_language = effective_language(st.task_options, st.dirs)
        timeout_seconds = int(getattr(ctx.settings, "llm_final_timeout_seconds", 1800))
        budget_cfg = token_budget_config(ctx.settings, await ctx.get_n_ctx(st.task_id, st.logger))

        # Load packed notes if the packing step ran, else fall back to window summaries.
        # fallback_windows: list passed to _summarize_hierarchical if flat call fails.
        # merged: the user_prompt for the flat final call.
        packed_file = summary_dir / "packed_notes.json"
        if packed_file.exists():
            packed_payload = json.loads(packed_file.read_text(encoding="utf-8"))
            packed_notes: list[str] = packed_payload.get("notes", [])
            if not isinstance(packed_notes, list):
                packed_notes = []
            packing_triggered: bool = bool(packed_payload.get("packing_triggered", False))
            packing_pass_count: int = int(packed_payload.get("packing_pass_count", 0))
            merged = "\n\n".join(packed_notes)
            total_windows = len(packed_notes)
            total_parts = total_windows + 1
            st.logger.info(
                "final summary: using packed notes (%d) packing_triggered=%s",
                len(packed_notes),
                packing_triggered,
            )
        else:
            windows = load_window_summaries(summary_dir, st)
            # Build merged with [Segment N] prefix (same as original behaviour)
            parts: list[str] = []
            for w in windows:
                idx = w.get("window_index", "?")
                text = extract_window_text(w)
                parts.append(f"[Segment {idx}]\n{text}" if text else f"[Segment {idx}]")
            merged = "\n\n".join(parts)
            packing_triggered = False
            packing_pass_count = 0
            total_windows = len(windows)
            total_parts = total_windows + 1

        st.logger.info("final summary generation started: notes=%s", total_windows)
        await ctx.bus.publish_event(
            user_id=st.user_id,
            task_id=str(st.task_id),
            event="summary_progress",
            data={"current": total_windows, "total": total_parts},
        )
        await ctx.persist_summary_progress(st.task_id, total_windows, total_parts)

        global_prompt_base = await prompt_source_for(source).load_text(
            ctx, id, output_language, st.user_id
        )
        # Stage C: adaptive token budget
        input_tokens = await count_tokens(ctx, merged, timeout_seconds=timeout_seconds)
        target_tokens, min_out, max_out = compute_final_budget(input_tokens, budget_cfg)
        final_prompt_tokens = await count_tokens(ctx, global_prompt_base, timeout_seconds=timeout_seconds)
        # global_prompt.md carries the participant lists too, so they must be
        # substituted here as well or the placeholder reaches the model raw.
        final_named, final_anonymous = await _participants_for_task(ctx, st, output_language)
        global_prompt = render_prompt_vars(
            global_prompt_base,
            input_tokens=input_tokens,
            target_tokens=target_tokens,
            target_ratio=budget_cfg.final_ratio,
            named_speakers=final_named,
            anonymous_speakers=final_anonymous,
        )
        st.logger.info(
            "final summary token_budget input=%d target=%d min=%d max=%d",
            input_tokens, target_tokens, min_out, max_out,
        )
        st.logger.info(
            "waiting for gpu slot: final summary (notes=%s payload_bytes=%s)",
            total_windows,
            len(merged.encode("utf-8")),
        )
        _fin_t_q0 = time.monotonic()
        async with ctx.gpu_slot(st.task_id, st.user_id, "llm"):
            _fin_t_q_ms = round((time.monotonic() - _fin_t_q0) * 1000)
            st.logger.info("gpu slot acquired: final summary")
            _fin_t0 = time.monotonic()
            raw = await ctx.llm.chat_completion(
                model=ctx.settings.llm_model,
                system_prompt=global_prompt,
                user_prompt=merged,
                timeout_seconds=timeout_seconds,
                temperature=ctx.settings.llm_temperature,
                top_p=ctx.settings.llm_top_p,
                min_p=ctx.settings.llm_min_p,
                repeat_penalty=ctx.settings.llm_repeat_penalty,
                use_json_format=False,
                thinking=ctx.settings.llm_thinking,
                num_ctx=budget_cfg.n_ctx,
                **stream_kwargs(ctx.settings, expected_output_tokens=max_out, input_tokens=input_tokens),
            )
            _fin_t_ms = round((time.monotonic() - _fin_t0) * 1000)

        actual_output_tokens = await count_tokens(ctx, raw, timeout_seconds=timeout_seconds)
        log_metrics(st.logger, SummarizationMetrics(
            stage_name="final",
            input_tokens=input_tokens,
            target_tokens=target_tokens,
            actual_output_tokens=actual_output_tokens,
            packing_triggered=packing_triggered,
            packing_pass_count=packing_pass_count,
        ))
        log_payload(st.logger, "llm final summary response", raw, max_chars=200)
        _fin_em = ctx.get_emitter(st.task_id)
        if _fin_em:
            _n_ctx = budget_cfg.n_ctx
            # Load transcript text for mismatch comparison
            _transcript_text = ""
            _transcript_json = st.dirs["outputs"] / "transcript.json"
            if _transcript_json.exists():
                try:
                    _transcript_text = json.loads(_transcript_json.read_text(encoding="utf-8")).get("text", "")
                except Exception:
                    pass
            _fin_em.emit({
                "stage": "summarize.global",
                "status": "ok",
                "t_wall_ms": _fin_t_ms,
                "t_queue_ms": _fin_t_q_ms,
                "llm_prompt_tokens": input_tokens,
                "llm_completion_tokens": actual_output_tokens,
                "llm_total_tokens": input_tokens + actual_output_tokens,
                "llm_tok_per_s": round(actual_output_tokens / (_fin_t_ms / 1000), 2) if _fin_t_ms > 0 else None,
                "llm_ctx_utilization": round(input_tokens / _n_ctx, 4) if _n_ctx > 0 else None,
                "packing_triggered": packing_triggered,
                "packing_pass_count": packing_pass_count,
                "retries": 0,
                **QualityAnalyzer(
                    shingle_n=ctx.settings.metrics_redundancy_shingle_n,
                    simhash_bits=ctx.settings.metrics_redundancy_simhash_bits,
                    max_hamming=ctx.settings.metrics_redundancy_max_hamming,
                ).analyze(
                    summary_text=raw,
                    transcript_text=_transcript_text or merged,
                    prompt_tokens=input_tokens,
                    completion_tokens=actual_output_tokens,
                ),
            })
        write_json(summary_json, {"raw": raw})
        summary_md.write_text(raw, encoding="utf-8")
        if is_summary:
            # Back-compat: the canonical summary mirrors into outputs/summary.*.
            write_json(st.dirs["outputs"] / "summary.json", {"raw": raw})
            (st.dirs["outputs"] / "summary.md").write_text(raw, encoding="utf-8")
        await ctx.bus.publish_event(
            user_id=st.user_id,
            task_id=str(st.task_id),
            event="summary_progress",
            data={"current": total_parts, "total": total_parts},
        )
        await ctx.persist_summary_progress(st.task_id, total_parts, total_parts)
        st.logger.info("final summary generated")

        if is_summary:
            async with ctx.session_factory() as session:
                repo = Repo(session)
                task = await repo.get_task_by_id(st.task_id)
                if task is None:
                    raise RuntimeError("task not found during final summary")
                await repo.set_task_content(task, summary_path=str(summary_md))
                await session.commit()
        name = await prompt_source_for(source).display_name(ctx, id, st.user_id)
        await ctx.persist_prompt_result(st.task_id, source, id, name, str(summary_md))
        return True
