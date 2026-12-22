"""A step interrupted by the worker ends only once its thread work has ended
(vts-6ybt).

The worker pool interrupts a run with `atask.cancel()` (a cancel, a delete, a
pause past its grace window). The media steps run ffmpeg and yt-dlp under
`asyncio.to_thread`, and cancelling abandons only the await: the thread, and
the child it started, go on writing into the recording's directory. The pool
reaps the run as soon as its coroutine returns, and a requested delete then
restores the previous version, so a file written after that sat next to the
restored ones. These pin that the interrupted step returns only after its
thread is done. That the children themselves are killed is pinned in
test_children_die_with_their_run.py.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from vts.pipeline.steps.base import StepState
from vts.services.child_process import ProcessStopped


def _dirs(tmp_path: Path) -> dict[str, Path]:
    names = ("media", "outputs", "segments", "logs")
    for name in names:
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    return {name: tmp_path / name for name in names}


def _state(dirs: dict[str, Path], options: dict | None = None) -> StepState:
    return StepState(
        task_id=uuid.uuid4(),
        user_id=str(uuid.uuid4()),
        dirs=dirs,
        logger=logging.getLogger("test-step-threads"),
        task_options=options or {},
    )


class _Bus:
    async def publish_event(self, **kwargs) -> None:
        return None

    async def is_cancel_requested(self, task_id) -> bool:
        return False

    async def is_pause_requested(self, task_id) -> bool:
        return False


async def _wait_for(event: threading.Event, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not event.is_set():
        assert time.monotonic() < deadline, "the thread never started"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_a_cancelled_trim_returns_only_after_its_thread_wrote(tmp_path, monkeypatch):
    from vts.pipeline.steps import media as media_steps

    dirs = _dirs(tmp_path)
    (dirs["media"] / "audio_16k.wav").write_bytes(b"wav")
    entered = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def slow_trim(source, output, log_path, **kwargs):
        entered.set()
        release.wait(10)
        Path(output).write_bytes(b"trimmed")
        order.append("thread wrote")
        return 0.0

    monkeypatch.setattr(media_steps, "trim_initial_silence", slow_trim)
    ctx = SimpleNamespace(
        bus=_Bus(),
        settings=SimpleNamespace(
            trim_silence_threshold_db=-50, trim_silence_min_duration_sec=1,
            trim_silence_max_seconds=10,
        ),
    )
    step = asyncio.create_task(media_steps.TrimInitialSilenceStep().run(ctx, _state(dirs)))
    await _wait_for(entered)
    step.cancel()
    await asyncio.sleep(0.2)

    assert step.done() is False
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await step
    order.append("step ended")
    assert order == ["thread wrote", "step ended"]
    # The step was interrupted: its marker is not written, so it runs again.
    assert (dirs["outputs"] / "audio_preprocess.json").exists() is False


@pytest.mark.asyncio
async def test_a_cancelled_segment_cut_starts_no_further_segment(tmp_path, monkeypatch):
    from vts.pipeline.steps import media as media_steps
    from vts.services import media as media_service

    dirs = _dirs(tmp_path)
    (dirs["media"] / "audio_16k_trimmed.wav").write_bytes(b"wav")
    entered = threading.Event()
    release = threading.Event()
    cut: list[str] = []

    def fake_child(command, *, stop):
        # Finishes its file although it was told to stop, as one that was
        # through with it anyway would; then nothing is started any more.
        if stop.is_set():
            raise ProcessStopped("ffmpeg")
        target = Path(command[-1])
        cut.append(target.name)
        entered.set()
        release.wait(10)
        target.write_bytes(b"segment")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(media_service, "run_child", fake_child)
    monkeypatch.setattr(media_steps, "probe_duration", lambda path, *, stop: 50.0)
    monkeypatch.setattr(media_steps, "detect_silence_points", lambda *args, stop: [])
    ctx = SimpleNamespace(
        bus=_Bus(),
        settings=SimpleNamespace(
            segment_search_window_seconds=1, segment_target_seconds=10,
            segment_overlap_seconds=0,
        ),
        transcribe_audio_path=lambda dirs: dirs["media"] / "audio_16k_trimmed.wav",
    )
    step = asyncio.create_task(media_steps.SegmentAudioStep().run(ctx, _state(dirs)))
    await _wait_for(entered)
    step.cancel()
    await asyncio.sleep(0.2)

    assert step.done() is False
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await step
    assert cut == ["pending.0001.wav"]
    assert sorted(p.name for p in dirs["segments"].iterdir()) == ["0001.wav"]
    assert (dirs["outputs"] / "segments_manifest.json").exists() is False
