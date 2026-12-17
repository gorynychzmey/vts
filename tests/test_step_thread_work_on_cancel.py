"""A step interrupted by the worker ends only once its thread work has ended
(vts-6ybt).

The worker pool interrupts a run with `atask.cancel()` (a cancel, a delete, a
pause past its grace window). The media steps run ffmpeg and yt-dlp under
`asyncio.to_thread`, and cancelling abandons only the await: the thread, and
the child it started, go on writing into the recording's directory. The pool
reaps the run as soon as its coroutine returns, and a requested delete then
restores the previous version, so a file written after that sat next to the
restored ones. These pin that the interrupted step returns only after its
thread is done, and that it stops what it can stop.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from vts.pipeline.steps.base import StepState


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
async def test_a_cancelled_segment_cut_stops_after_the_segment_in_hand(tmp_path, monkeypatch):
    from vts.pipeline.steps import media as media_steps
    from vts.services import media as media_service

    dirs = _dirs(tmp_path)
    (dirs["media"] / "audio_16k_trimmed.wav").write_bytes(b"wav")
    entered = threading.Event()
    release = threading.Event()
    cut: list[str] = []

    def fake_ffmpeg(command, log_path=None):
        target = Path(command[-1])
        if not cut:
            entered.set()
            release.wait(10)
        target.write_bytes(b"segment")
        cut.append(target.name)

    monkeypatch.setattr(media_service, "run_ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(media_steps, "probe_duration", lambda path: 50.0)
    monkeypatch.setattr(media_steps, "detect_silence_points", lambda *args: [])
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
    await asyncio.sleep(0.3)
    # The segment being cut when the cancel landed is finished; no other is
    # started, before or after the step ends.
    assert cut == ["0001.wav"]
    assert sorted(p.name for p in dirs["segments"].iterdir()) == ["0001.wav"]
    assert (dirs["outputs"] / "segments_manifest.json").exists() is False


_SLOW_YTDLP = """
import time


class YoutubeDL:
    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def download(self, urls):
        for _ in range(240):
            for hook in self.options.get("progress_hooks", []):
                hook({
                    "status": "downloading",
                    "downloaded_bytes": 2,
                    "total_bytes": 1000,
                    "filename": "/tmp/video.source.mp4",
                    "info_dict": {"title": "Slow", "_filename": "/tmp/video.source.mp4"},
                })
            time.sleep(0.1)
"""


@pytest.mark.asyncio
async def test_a_cancelled_download_kills_its_child_before_the_step_ends(tmp_path, monkeypatch):
    """No cancel or pause flag is set: the worker cancelled the coroutine
    (and has cleared the cancel flag by the time it reaps the run)."""
    import textwrap

    from vts.pipeline.steps.media import DownloadStep
    from vts.services import downloader

    stub_dir = tmp_path / "slow-stub"
    stub_dir.mkdir()
    (stub_dir / "yt_dlp.py").write_text(textwrap.dedent(_SLOW_YTDLP))
    repo_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", f"{stub_dir}:{repo_root}")

    def live_children() -> list:
        with downloader._CHILDREN_LOCK:
            return [p for p in downloader._CHILDREN if p.poll() is None]

    async def none(*args, **kwargs):
        return None

    dirs = _dirs(tmp_path)
    ctx = SimpleNamespace(
        bus=_Bus(),
        settings=SimpleNamespace(
            ytdlp_cookies_file=None, ytdlp_cookies_from_browser=None,
            ytdlp_youtube_player_client=None, ytdlp_youtube_po_token=None,
            ytdlp_verbose=False,
        ),
        task_flag=lambda options, key, *, default: bool(options.get(key, default)),
        task_url=lambda task_id: none(),
        get_user_preferred_ytdlp_client=none,
        set_user_preferred_ytdlp_client=none,
        save_task_source_title=none,
    )

    async def task_url(task_id):
        return "https://example.com/slow"

    ctx.task_url = task_url
    st = _state(dirs, {"source_url": "https://example.com/slow", "audio_only": False})
    step = asyncio.create_task(DownloadStep().run(ctx, st))
    deadline = time.monotonic() + 15
    while not live_children():
        assert time.monotonic() < deadline, "the download child never started"
        await asyncio.sleep(0.05)
    step.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(step), timeout=15)
    assert live_children() == []
