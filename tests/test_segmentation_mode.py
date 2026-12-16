"""Skip-segmentation feature (vts-o51): summary.segmentation = always|never|auto.

prepare_summary_chunks decides whole-vs-split from the context window;
summarize_windows honors the whole mode (long timeout) and falls back to
segmentation on a context-overflow error in auto mode, or fails explicitly
in never mode.

Token counting in fakes: 1 token per whitespace-separated word.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from vts.pipeline.steps.base import StepState
from vts.pipeline.steps.summarization import (
    PrepareSummaryChunksStep,
    SummarizeWindowsStep,
)


class _DummyBus:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def publish_event(self, **kwargs: object) -> None:
        self.events.append(kwargs)

    async def is_pause_requested(self, task_id: object) -> bool:
        return False


class _DummyLanes:
    def slot(self, lane, task_id, cls="main", *, on_wait=None, on_grant=None):
        class _CM:
            async def __aenter__(self_inner):
                return self_inner

            async def __aexit__(self_inner, *a):
                return False

        return _CM()


class _FakeLLM:
    """Word-count tokenizer; scripted chat responses; recording chunker."""

    def __init__(self, chat_results: list[object] | None = None, split_into: int = 2) -> None:
        self.chat_results = list(chat_results or [])
        self.split_into = split_into
        self.chat_calls: list[dict[str, object]] = []
        self.chunk_calls: list[dict[str, object]] = []

    async def count_tokens(self, *, text: str, **kwargs: object) -> int:
        return len(text.split())

    async def chunk_text(self, *, text: str, window_tokens: int, **kwargs: object) -> list[str]:
        self.chunk_calls.append({"window_tokens": window_tokens, "text": text})
        words = text.split()
        n = max(1, self.split_into)
        size = max(1, (len(words) + n - 1) // n)
        return [" ".join(words[i : i + size]) for i in range(0, len(words), size)]

    async def chat_completion(self, **kwargs: object) -> str:
        self.chat_calls.append(kwargs)
        if not self.chat_results:
            return "REWRITTEN"
        result = self.chat_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return str(result)


def _make_dirs(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "task"
    outputs = root / "outputs"
    (root / "summary").mkdir(parents=True, exist_ok=True)
    outputs.mkdir(parents=True, exist_ok=True)
    return {"root": root, "outputs": outputs}


def _make_processor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    n_ctx: int,
    segmentation: str = "auto",
    fake_llm: _FakeLLM | None = None,
) -> tuple[SimpleNamespace, _FakeLLM]:
    lanes = _DummyLanes()
    llm = fake_llm or _FakeLLM()

    async def _noop_progress(*a: object, **k: object) -> None:
        return None

    async def _noop_check_paused(task_id: object) -> None:
        return None

    async def _stub_get_n_ctx(task_id: object, logger: object) -> int:
        return n_ctx

    async def _noop_persist_content(*args: object, **kwargs: object) -> None:
        return None

    ctx = SimpleNamespace(
        persist_content=_noop_persist_content,
        settings=SimpleNamespace(
            prompts_dir=tmp_path / "prompts",
            llm_url="http://llm.local/v1",
            llm_model="test-model",
            llm_api_key=None,
            llm_temperature=0.2,
            llm_top_p=None,
            llm_min_p=None,
            llm_repeat_penalty=None,
            llm_thinking=None,
            llm_tokenizer_path=None,
            llm_chat_timeout_seconds=600,
            llm_final_timeout_seconds=1800,
            llm_stream_idle_timeout_seconds=120,
            llm_stream_first_chunk_timeout_seconds=300,
            llm_min_tokens_per_second=3.0,
            llm_ceiling_slack_multiplier=1.5,
            llm_ceiling_floor_seconds=300,
            llm_ceiling_cap_seconds=3600,
            summary_segmentation=segmentation,
            summary_segment_window_cap=8192,
            summary_n_ctx=n_ctx,
        ),
        bus=_DummyBus(),
        lanes=lanes,
        llm=llm,
        gpu_slot=lambda task_id, user_id, cls: lanes.slot("gpu", task_id, cls),
        get_emitter=lambda task_id: None,
        check_paused=_noop_check_paused,
        persist_summary_progress=_noop_progress,
        get_n_ctx=_stub_get_n_ctx,
    )

    monkeypatch.setattr(
        "vts.pipeline.steps.summarization.load_prompt",
        lambda *a, **k: "SEGMENT PROMPT " + " ".join(["p"] * 98),  # 100 tokens
    )
    return ctx, llm


def _write_transcript(dirs: dict[str, Path], words: int) -> str:
    text = " ".join(f"w{i}" for i in range(words))
    (dirs["outputs"] / "transcript.json").write_text(
        json.dumps({"text": text}), encoding="utf-8"
    )
    return text


def _st(dirs: dict[str, Path]) -> StepState:
    return StepState(
        task_id=uuid.uuid4(),
        user_id="u1",
        dirs=dirs,
        logger=logging.getLogger("test_segmentation"),
        task_options={},
    )


def _run_prepare(ctx: SimpleNamespace, dirs: dict[str, Path]) -> bool:
    return asyncio.run(PrepareSummaryChunksStep().run(ctx, _st(dirs)))


def _run_windows(ctx: SimpleNamespace, dirs: dict[str, Path]) -> bool:
    return asyncio.run(SummarizeWindowsStep().run(ctx, _st(dirs)))


def _chunks_payload(dirs: dict[str, Path]) -> dict:
    return json.loads((dirs["root"] / "summary" / "chunks.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# prepare_summary_chunks decision
# ---------------------------------------------------------------------------


def test_prepare_auto_fitting_transcript_goes_whole(tmp_path, monkeypatch):
    dirs = _make_dirs(tmp_path)
    text = _write_transcript(dirs, words=500)  # 100 + 2*500 + 768 <= 5000
    processor, llm = _make_processor(tmp_path, monkeypatch, n_ctx=5000)

    assert _run_prepare(processor, dirs) is True
    payload = _chunks_payload(dirs)
    assert payload["segmentation"] == "whole"
    assert payload["chunks"] == [text]
    assert llm.chunk_calls == []  # no splitting happened


def test_prepare_auto_oversized_transcript_splits_with_derived_window(tmp_path, monkeypatch):
    dirs = _make_dirs(tmp_path)
    _write_transcript(dirs, words=60000)  # 100 + 120000 + 768 > 114688
    processor, llm = _make_processor(tmp_path, monkeypatch, n_ctx=114688)

    assert _run_prepare(processor, dirs) is True
    payload = _chunks_payload(dirs)
    assert payload["segmentation"] == "split"
    assert len(payload["chunks"]) == 2
    # (114688 - 100 - 768) / 2 = 56910 -> capped at 8192
    assert llm.chunk_calls[0]["window_tokens"] == 8192


def test_prepare_always_splits_even_when_fitting(tmp_path, monkeypatch):
    dirs = _make_dirs(tmp_path)
    _write_transcript(dirs, words=500)
    processor, llm = _make_processor(tmp_path, monkeypatch, n_ctx=5000, segmentation="always")

    assert _run_prepare(processor, dirs) is True
    payload = _chunks_payload(dirs)
    assert payload["segmentation"] == "split"
    assert len(llm.chunk_calls) == 1


def test_prepare_never_impossible_transcript_fails_before_llm(tmp_path, monkeypatch):
    dirs = _make_dirs(tmp_path)
    # hard check (min_ratio 0.65 default): 100 + 1300*1.65 + 768 = 3013 > 2000
    _write_transcript(dirs, words=1300)
    processor, llm = _make_processor(tmp_path, monkeypatch, n_ctx=2000, segmentation="never")

    with pytest.raises(RuntimeError, match="never"):
        _run_prepare(processor, dirs)
    assert llm.chat_calls == []
    assert llm.chunk_calls == []
    assert not (dirs["root"] / "summary" / "chunks.json").exists()


def test_prepare_never_goes_whole_even_when_conservative_check_fails(tmp_path, monkeypatch):
    dirs = _make_dirs(tmp_path)
    # conservative: 100 + 2000 + 768 = 2868 > 2600 -> auto would split;
    # hard (min_ratio 0.65): 100 + 1000*1.65 + 768 = 2518 <= 2600 -> never sends whole
    text = _write_transcript(dirs, words=1000)
    processor, llm = _make_processor(tmp_path, monkeypatch, n_ctx=2600, segmentation="never")

    assert _run_prepare(processor, dirs) is True
    payload = _chunks_payload(dirs)
    assert payload["segmentation"] == "whole"
    assert payload["chunks"] == [text]


def test_prepare_already_done_treats_missing_diarized_key_as_not_done(tmp_path, monkeypatch):
    """Finding 2 regression: a chunks.json written before Task 8 shipped has no
    "diarized" key. already_done must NOT treat that as complete -- otherwise
    SummarizeWindowsStep reads diarized back as False (via .get("diarized",
    False)) and silently drops the keep-labels instruction for exactly the
    in-flight tasks caught mid-rollout.
    """
    dirs = _make_dirs(tmp_path)
    text = _write_transcript(dirs, words=500)
    processor, llm = _make_processor(tmp_path, monkeypatch, n_ctx=5000)

    chunks_file = dirs["root"] / "summary" / "chunks.json"
    stale_payload = {"chunks": [text], "segmentation": "whole"}  # no "diarized" key
    chunks_file.write_text(json.dumps(stale_payload), encoding="utf-8")

    st = _st(dirs)
    assert asyncio.run(PrepareSummaryChunksStep().already_done(processor, st)) is False

    # run() must recompute (not short-circuit on file existence alone) and
    # produce a payload that now carries "diarized" explicitly.
    assert asyncio.run(PrepareSummaryChunksStep().run(processor, st)) is True
    payload = _chunks_payload(dirs)
    assert "diarized" in payload
    assert payload["diarized"] is False  # single-block undiarized transcript

    # Idempotent: a freshly-written payload (with the key) IS already_done.
    assert asyncio.run(PrepareSummaryChunksStep().already_done(processor, st)) is True


# ---------------------------------------------------------------------------
# summarize_windows: whole mode behavior
# ---------------------------------------------------------------------------


def _write_chunks(dirs: dict[str, Path], chunks: list[str], segmentation: str) -> None:
    (dirs["root"] / "summary" / "chunks.json").write_text(
        json.dumps({"chunks": chunks, "segmentation": segmentation}), encoding="utf-8"
    )


def test_windows_whole_mode_uses_final_timeout(tmp_path, monkeypatch):
    dirs = _make_dirs(tmp_path)
    _write_chunks(dirs, [" ".join(["w"] * 300)], "whole")
    processor, llm = _make_processor(tmp_path, monkeypatch, n_ctx=5000)

    assert _run_windows(processor, dirs) is True
    assert len(llm.chat_calls) == 1
    assert llm.chat_calls[0]["timeout_seconds"] == 1800
    windows = json.loads((dirs["root"] / "summary" / "windows.json").read_text())["windows"]
    assert len(windows) == 1


def test_windows_split_mode_keeps_chat_timeout(tmp_path, monkeypatch):
    dirs = _make_dirs(tmp_path)
    _write_chunks(dirs, ["chunk one", "chunk two"], "split")
    processor, llm = _make_processor(tmp_path, monkeypatch, n_ctx=5000)

    assert _run_windows(processor, dirs) is True
    assert [c["timeout_seconds"] for c in llm.chat_calls] == [600, 600]


def test_windows_whole_overflow_auto_falls_back_to_split(tmp_path, monkeypatch):
    dirs = _make_dirs(tmp_path)
    text = " ".join(f"w{i}" for i in range(400))
    _write_chunks(dirs, [text], "whole")
    overflow = RuntimeError(
        "llama chat completion failed with HTTP 400 for http://x/v1/chat/completions: "
        "the request exceeds the available context size"
    )
    llm = _FakeLLM(chat_results=[overflow, "PART ONE", "PART TWO"])
    processor, llm = _make_processor(tmp_path, monkeypatch, n_ctx=5000, fake_llm=llm)

    assert _run_windows(processor, dirs) is True
    payload = _chunks_payload(dirs)
    assert payload["segmentation"] == "split"
    assert len(payload["chunks"]) == 2
    windows = json.loads((dirs["root"] / "summary" / "windows.json").read_text())["windows"]
    assert [w["summary"] for w in windows] == ["PART ONE", "PART TWO"]
    # progress reset announced with the new total (2 windows + final = 3)
    resets = [
        e for e in processor.bus.events
        if e.get("event") == "summary_progress" and e.get("data", {}).get("current") == 0
    ]
    assert any(e["data"]["total"] == 3 for e in resets)
    redacted = (dirs["outputs"] / "redacted_transcript.txt").read_text()
    assert "PART ONE" in redacted and "PART TWO" in redacted


def test_windows_whole_overflow_never_raises_explicit_error(tmp_path, monkeypatch):
    dirs = _make_dirs(tmp_path)
    _write_chunks(dirs, [" ".join(["w"] * 400)], "whole")
    overflow = RuntimeError("This model's maximum context length is 5000 tokens")
    llm = _FakeLLM(chat_results=[overflow])
    processor, llm = _make_processor(
        tmp_path, monkeypatch, n_ctx=5000, segmentation="never", fake_llm=llm
    )

    with pytest.raises(RuntimeError, match="one piece"):
        _run_windows(processor, dirs)
    assert llm.chunk_calls == []  # no fallback in never mode


def test_windows_non_overflow_error_propagates_unchanged(tmp_path, monkeypatch):
    dirs = _make_dirs(tmp_path)
    _write_chunks(dirs, [" ".join(["w"] * 400)], "whole")
    llm = _FakeLLM(chat_results=[RuntimeError("connection refused")])
    processor, llm = _make_processor(tmp_path, monkeypatch, n_ctx=5000, fake_llm=llm)

    with pytest.raises(RuntimeError, match="connection refused"):
        _run_windows(processor, dirs)
    assert llm.chunk_calls == []


# ---------------------------------------------------------------------------
# participant list wiring (vts-552)
# ---------------------------------------------------------------------------


class _FakeNameRepo:
    """Stand-in for Repo exposing only speaker_names_for_recording."""

    def __init__(self, session: object, names: dict[str, str]) -> None:
        self._names = names

    async def speaker_names_for_recording(self, user_id, recording_id) -> dict[str, str]:
        return self._names


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _wire_registry(monkeypatch: pytest.MonkeyPatch, ctx, names: dict[str, str]) -> None:
    ctx.session_factory = lambda: _FakeSession()
    monkeypatch.setattr(
        "vts.pipeline.steps.summarization.Repo",
        lambda session: _FakeNameRepo(session, names),
    )


def _write_diarized_transcript(dirs: dict[str, Path]) -> None:
    """A two-speaker transcript with technical tags in entries, as
    MergeTranscriptStep writes it."""
    (dirs["outputs"] / "transcript.json").write_text(
        json.dumps(
            {
                "text": "Вася: привет мир\n\nГолос 2: и тебе привет",
                "entries": [
                    {"start": 0.0, "end": 2.0, "text": "привет мир", "speaker": "SPEAKER_00"},
                    {"start": 2.0, "end": 4.0, "text": "и тебе привет", "speaker": "SPEAKER_01"},
                ],
            }
        ),
        encoding="utf-8",
    )


def test_participant_wiring_puts_names_in_the_window_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window prompt must carry the registry name of a matched voice and
    the rendered label of an unmatched one — end to end through the step."""
    dirs = _make_dirs(tmp_path)
    ctx, llm = _make_processor(tmp_path, monkeypatch, n_ctx=4096, segmentation="auto")
    _wire_registry(monkeypatch, ctx, {"SPEAKER_00": "Вася"})
    _write_diarized_transcript(dirs)

    # a prompt template that surfaces both participant vars
    monkeypatch.setattr(
        "vts.pipeline.steps.summarization.load_prompt",
        lambda *a, **k: "NAMED=${NAMED_SPEAKERS} ANON=${ANONYMOUS_SPEAKERS}",
    )

    st = StepState(
        task_id=uuid.uuid4(),
        user_id=str(uuid.uuid4()),
        dirs=dirs,
        logger=logging.getLogger("test_participants"),
        task_options={"language": "ru"},
        recording_id=uuid.uuid4(),
    )
    assert asyncio.run(PrepareSummaryChunksStep().run(ctx, st)) is True
    assert asyncio.run(SummarizeWindowsStep().run(ctx, st)) is True

    prompts = [str(c.get("system_prompt", "")) for c in llm.chat_calls]
    assert prompts, "no chat call recorded"
    assert any('NAMED=["Вася"]' in p for p in prompts), prompts[:1]
    assert any('ANON=["Голос 2"]' in p for p in prompts), prompts[:1]
    # no placeholder may leak to the model
    assert all("${NAMED_SPEAKERS}" not in p for p in prompts)


def test_participant_wiring_empty_for_undiarized_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An undiarized transcript (no entries) substitutes empty arrays rather
    than leaking the raw placeholder."""
    dirs = _make_dirs(tmp_path)
    ctx, llm = _make_processor(tmp_path, monkeypatch, n_ctx=4096, segmentation="auto")
    _wire_registry(monkeypatch, ctx, {})
    _write_transcript(dirs, 50)

    monkeypatch.setattr(
        "vts.pipeline.steps.summarization.load_prompt",
        lambda *a, **k: "NAMED=${NAMED_SPEAKERS} ANON=${ANONYMOUS_SPEAKERS}",
    )

    st = StepState(
        task_id=uuid.uuid4(),
        user_id=str(uuid.uuid4()),
        dirs=dirs,
        logger=logging.getLogger("test_participants"),
        task_options={"language": "ru"},
        recording_id=uuid.uuid4(),
    )
    assert asyncio.run(PrepareSummaryChunksStep().run(ctx, st)) is True
    assert asyncio.run(SummarizeWindowsStep().run(ctx, st)) is True

    prompts = [str(c.get("system_prompt", "")) for c in llm.chat_calls]
    assert prompts
    assert any("NAMED=[] ANON=[]" in p for p in prompts), prompts[:1]
