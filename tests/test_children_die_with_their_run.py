"""An interrupted run takes its own child processes with it, and only those
(vts-efd0).

The worker interrupts a run with `atask.cancel()` and then waits for the
step's thread (`run_in_thread`), so nothing writes into the directory once the
run is reaped. The thread, though, waited for ffmpeg to finish, minutes on a
long recording, and for a stalled yt-dlp until its socket timed out: a cancel
held the worker's slot, and a shutdown ran into the stop timeout. A download
was killed by killing every download in the process, other runs' included.

Real children throughout: `ffmpeg` is a script ahead of the real one that
hands over to it, or, for the command named by FAKE_FFMPEG_HANGS_ON, writes
half an output and sleeps; yt-dlp is a stub on the runner's import path. What
is asserted is that the process is gone and what lies in the directory.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import textwrap
import threading
import time
import uuid
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from vts.pipeline.steps.base import StepState

_FFMPEG = """\
#!/bin/sh
case "$*" in
  *"$FAKE_FFMPEG_HANGS_ON"*) ;;
  *) exec {real} "$@" ;;
esac
for out; do :; done
[ "$out" = "-" ] || printf 'half a file' > "$out"
[ -z "$FAKE_FFMPEG_IGNORES_TERM" ] || trap '' TERM
echo $$ > "$FAKE_PIDS/tmp" && mv "$FAKE_PIDS/tmp" "$FAKE_PIDS/ffmpeg"
exec sleep 60
"""

# Stalls without a word: no progress callback ever runs in the worker. Its own
# child stands for the ffmpeg yt-dlp starts for HLS and live sources.
_YTDLP = """
import os
import subprocess
import time
from pathlib import Path

PIDS = Path(os.environ["FAKE_PIDS"])


def note(name, pid):
    (PIDS / f"{name}.tmp").write_text(str(pid))
    (PIDS / f"{name}.tmp").rename(PIDS / name)


class YoutubeDL:
    def __init__(self, options):
        self.options = options

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def download(self, urls):
        name = urls[0].rsplit("/", 1)[1]
        with (PIDS / f"{name}.starts").open("a") as starts:
            starts.write("x")
        if name.startswith("ready"):
            import shutil
            shutil.copy(PIDS / "source.wav", self.options["outtmpl"].replace("%(ext)s", "wav"))
            return
        Path(self.options["outtmpl"].replace("%(ext)s", "mp4.part")).write_bytes(b"half")
        note(f"{name}.child", subprocess.Popen(["sleep", "60"]).pid)
        note(name, os.getpid())
        time.sleep(60)
"""


def _wav(path: Path, seconds: float = 2.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\x10\x27\xf0\xd8" * int(8000 * seconds))
    return path


def _alive(pid: int) -> bool:
    """Whether the process still runs. A zombie does not: a grandchild is
    reaped by whoever adopts it, in its own time."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


@pytest.fixture
def pids(tmp_path, monkeypatch) -> Path:
    """The directory the children write their pids to. Whatever of them a
    failed test leaves is killed here."""
    pids = tmp_path / "pids"
    pids.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ffmpeg = bin_dir / "ffmpeg"
    ffmpeg.write_text(_FFMPEG.replace("{real}", shutil.which("ffmpeg") or "false"))
    ffmpeg.chmod(0o755)
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    (stub_dir / "yt_dlp.py").write_text(textwrap.dedent(_YTDLP))
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", f"{stub_dir}:{Path(__file__).resolve().parents[1]}")
    monkeypatch.setenv("FAKE_PIDS", str(pids))
    monkeypatch.setenv("FAKE_FFMPEG_HANGS_ON", "nothing hangs by default")
    monkeypatch.setenv("FAKE_FFMPEG_IGNORES_TERM", "")
    yield pids
    for path in pids.iterdir():
        text = path.read_text() if path.suffix in ("", ".child") else ""
        if text.strip().isdigit() and _alive(int(text)):
            os.kill(int(text), signal.SIGKILL)


async def _pid(pids: Path, name: str, timeout: float = 10.0) -> int:
    deadline = time.monotonic() + timeout
    while not (pids / name).exists():
        assert time.monotonic() < deadline, f"{name} never started"
        await asyncio.sleep(0.01)
    return int((pids / name).read_text())


def _dirs(root: Path) -> dict[str, Path]:
    dirs = {name: root / name for name in ("media", "outputs", "segments", "logs")}
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    return dirs


def _state(dirs: dict[str, Path], options: dict | None = None) -> StepState:
    return StepState(
        task_id=uuid.uuid4(), user_id=str(uuid.uuid4()), dirs=dirs,
        logger=logging.getLogger("test-children"), task_options=options or {},
        recording_id=uuid.uuid4(),
    )


def _files(dirs: dict[str, Path]) -> list[str]:
    root = dirs["media"].parent
    return sorted(
        str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and p.parent != dirs["logs"]
    )


class _Bus:
    def __init__(self, *, cancel: bool = False) -> None:
        self.cancel = cancel

    async def publish_event(self, **kwargs) -> None:
        return None

    async def is_cancel_requested(self, task_id) -> bool:
        return self.cancel

    async def is_pause_requested(self, task_id) -> bool:
        return False


class _Diarization:
    async def diarize(self, **kwargs) -> dict:
        return {"segments": [{"speaker": "SPEAKER_00", "start": 0.0, "end": 2.0}]}


def _ctx(url: str = "", bus: _Bus | None = None) -> SimpleNamespace:
    async def none(*args, **kwargs):
        return None

    async def task_url(task_id) -> str:
        return url

    return SimpleNamespace(
        bus=bus or _Bus(),
        diarization=_Diarization(),
        settings=SimpleNamespace(
            trim_silence_threshold_db=-50, trim_silence_min_duration_sec=0,
            trim_silence_max_seconds=10,
            segment_search_window_seconds=1, segment_target_seconds=60, segment_overlap_seconds=0,
            speaker_preview_count=1, speaker_preview_seconds=1.0, speaker_preview_min_segment=0.5,
            ytdlp_cookies_file=None, ytdlp_cookies_from_browser=None,
            ytdlp_youtube_player_client=None, ytdlp_youtube_po_token=None, ytdlp_verbose=False,
        ),
        transcribe_audio_path=lambda dirs: dirs["media"] / "audio_16k.wav",
        task_flag=lambda options, key, *, default: bool(options.get(key, default)),
        task_url=task_url,
        get_user_preferred_ytdlp_client=none,
        set_user_preferred_ytdlp_client=none,
        save_task_source_title=none,
        persist_task_options=none,
    )


def _step(name: str, dirs: dict[str, Path], pids: Path):
    """A step about to run ffmpeg: (the step's coroutine, the state)."""
    from vts.pipeline.steps.diarization import DiarizeStep
    from vts.pipeline.steps.media import (
        DownloadStep,
        ExtractAudioStep,
        SegmentAudioStep,
        TrimInitialSilenceStep,
    )

    media, url, options = dirs["media"], "", {}
    if name == "extract":
        _wav(media / "audio.original.wav")
        step = ExtractAudioStep()
    elif name in ("concat", "normalize"):
        _wav(media / "audio.original.000.wav")
        _wav(media / "audio.original.001.wav")
        options = {"source_files": [{"name": "a"}, {"name": "b"}], "source_files_kind": "audio"}
        step = ExtractAudioStep()
    elif name == "postprocess":
        _wav(pids / "source.wav")
        url, options = "https://example.com/ready", {"audio_only": True}
        step = DownloadStep()
    else:
        _wav(media / "audio_16k.wav")
        options = {"diarize": True}
        step = {
            "trim": TrimInitialSilenceStep, "silence": SegmentAudioStep,
            "segment": SegmentAudioStep, "preview": DiarizeStep,
        }[name]()
    return step.run(_ctx(url), _state(dirs, options))


@pytest.mark.asyncio
@pytest.mark.parametrize("name, hangs_on, left", [
    ("extract", "audio.original.wav", ["media/audio.original.wav"]),
    ("trim", "silenceremove", ["media/audio_16k.wav"]),
    ("silence", "silencedetect", ["media/audio_16k.wav"]),
    ("segment", "0001.wav", ["media/audio_16k.wav"]),
    ("normalize", "audio.original.001.wav",
     ["media/audio.original.000.wav", "media/audio.original.001.wav"]),
    ("concat", "concat_audio.txt",
     ["media/audio.original.000.wav", "media/audio.original.001.wav"]),
    ("preview", "preview_SPEAKER_00_0", ["media/audio_16k.wav", "outputs/diarization.json"]),
    # The download's own file stays: only the copy out of it was cut short.
    ("postprocess", "audio.original.", ["media/audio.source.wav"]),
])
async def test_a_cancelled_step_kills_its_ffmpeg_and_leaves_no_half_file(
    tmp_path, pids, monkeypatch, name, hangs_on, left,
):
    monkeypatch.setenv("FAKE_FFMPEG_HANGS_ON", hangs_on)
    dirs = _dirs(tmp_path / "art")
    step = asyncio.ensure_future(_step(name, dirs, pids))
    pid = await _pid(pids, "ffmpeg")
    step.cancel()

    done, _ = await asyncio.wait({step}, timeout=1.0)

    assert done == {step}, "the step still waits for ffmpeg"
    assert step.cancelled()
    assert not _alive(pid)
    assert _files(dirs) == left


@pytest.mark.asyncio
async def test_a_step_interrupted_by_a_kill_runs_through_the_next_time(
    tmp_path, pids, monkeypatch,
):
    """Nothing it left makes the repeated step believe it is done."""
    dirs = _dirs(tmp_path / "art")
    monkeypatch.setenv("FAKE_FFMPEG_HANGS_ON", "silenceremove")
    step = asyncio.ensure_future(_step("trim", dirs, pids))
    await _pid(pids, "ffmpeg")
    step.cancel()
    await asyncio.wait({step}, timeout=1.0)
    monkeypatch.setenv("FAKE_FFMPEG_HANGS_ON", "nothing")

    assert await _step("trim", dirs, pids) is True

    with wave.open(str(dirs["media"] / "audio_16k_trimmed.wav")) as trimmed:
        assert trimmed.getnframes() == 32000
    assert _files(dirs) == ["media/audio_16k_trimmed.wav", "outputs/audio_preprocess.json"]


def test_an_ffmpeg_that_ignores_sigterm_is_killed(tmp_path, pids, monkeypatch):
    from vts.services.child_process import ProcessStopped
    from vts.services.media import extract_audio_16k_mono

    monkeypatch.setenv("FAKE_FFMPEG_HANGS_ON", "in.wav")
    monkeypatch.setenv("FAKE_FFMPEG_IGNORES_TERM", "1")
    stop = threading.Event()
    ended: list[BaseException] = []

    def _extract() -> None:
        try:
            extract_audio_16k_mono(
                tmp_path / "in.wav", tmp_path / "out.wav", tmp_path / "log", stop=stop,
            )
        except BaseException as exc:  # noqa: BLE001 - asserted below
            ended.append(exc)

    thread = threading.Thread(target=_extract, daemon=True)
    thread.start()
    pid = asyncio.run(_pid(pids, "ffmpeg"))
    stop.set()
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert [type(exc) for exc in ended] == [ProcessStopped]
    assert not _alive(pid)
    assert not (tmp_path / "out.wav").exists()


def _download(dirs: dict[str, Path], url: str, bus: _Bus | None = None):
    from vts.pipeline.steps.media import DownloadStep

    return DownloadStep().run(_ctx(url, bus), _state(dirs, {"audio_only": True}))


@pytest.mark.asyncio
async def test_cancelling_one_run_leaves_the_other_runs_download_alone(tmp_path, pids):
    """Both are stalled: the kill does not wait for a progress line."""
    dirs_a, dirs_b = _dirs(tmp_path / "a"), _dirs(tmp_path / "b")
    step_a = asyncio.ensure_future(_download(dirs_a, "https://example.com/run-a"))
    step_b = asyncio.ensure_future(_download(dirs_b, "https://example.com/run-b"))
    a, a_child = await _pid(pids, "run-a"), await _pid(pids, "run-a.child")
    b, b_child = await _pid(pids, "run-b"), await _pid(pids, "run-b.child")

    step_a.cancel()
    done, _ = await asyncio.wait({step_a}, timeout=1.0)

    assert done == {step_a} and step_a.cancelled()
    assert (_alive(a), _alive(a_child)) == (False, False)
    assert (_alive(b), _alive(b_child)) == (True, True)
    assert not step_b.done()

    step_b.cancel()
    done, _ = await asyncio.wait({step_b}, timeout=1.0)
    assert done == {step_b} and step_b.cancelled()
    assert (_alive(b), _alive(b_child)) == (False, False)


@pytest.mark.asyncio
async def test_a_cancelled_youtube_download_is_not_tried_with_the_next_client(tmp_path, pids):
    """A failed client is followed by the next one; a stopped download is not
    a failure."""
    dirs = _dirs(tmp_path / "art")
    step = asyncio.ensure_future(_download(dirs, "https://www.youtube.com/stalled"))
    pid = await _pid(pids, "stalled")
    step.cancel()

    done, _ = await asyncio.wait({step}, timeout=1.0)

    assert done == {step} and step.cancelled()
    assert not _alive(pid)
    assert (pids / "stalled.starts").read_text() == "x"


@pytest.mark.asyncio
async def test_a_shutdown_does_not_wait_for_the_children(tmp_path, pids, monkeypatch):
    """`cancel_all` at the worker's stop, with an ffmpeg that ignores SIGTERM
    and a stalled download."""
    from vts.worker.main import WorkerPool

    monkeypatch.setenv("FAKE_FFMPEG_HANGS_ON", "audio.original.wav")
    monkeypatch.setenv("FAKE_FFMPEG_IGNORES_TERM", "1")
    pool = WorkerPool(session_factory=None, bus=_Bus(), processor=None, max_active=2)
    pool._active = {
        uuid.uuid4(): asyncio.ensure_future(_step("extract", _dirs(tmp_path / "a"), pids)),
        uuid.uuid4(): asyncio.ensure_future(
            _download(_dirs(tmp_path / "b"), "https://example.com/stalled"),
        ),
    }
    ffmpeg, ytdlp = await _pid(pids, "ffmpeg"), await _pid(pids, "stalled")

    # Not wait_for: cancel_all swallows the cancellation it would send.
    stopped = asyncio.ensure_future(pool.cancel_all())
    done, _ = await asyncio.wait({stopped}, timeout=5.0)

    assert done == {stopped}, "the shutdown still waits for a child"
    assert (_alive(ffmpeg), _alive(ytdlp)) == (False, False)
