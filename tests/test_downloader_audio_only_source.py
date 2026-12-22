"""A link to a source without video, submitted without "Audio only" (vts-n4sq).

Real yt-dlp and real ffmpeg against small generated files on a local HTTP
server. yt-dlp runs in this process rather than in its child, whose egress guard
refuses loopback.
"""
from __future__ import annotations

import functools
import http.server
import logging
import subprocess
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from vts.api._helpers.base import _find_media_file
from vts.pipeline.steps.base import StepState
from vts.pipeline.steps.media import DownloadStep
from vts.services import downloader, ytdlp_runner
from vts.services.media_kind import media_kind


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True, capture_output=True)


_TONE = ("-f", "lavfi", "-i", "sine=frequency=440:duration=1")
_PICTURE = ("-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=1")


def _make_source(root: Path, kind: str) -> str:
    """One generated file of `kind` under `root`; returns its name."""
    if kind == "ogg":
        _ffmpeg(*_TONE, "-c:a", "libvorbis", str(root / "tone.ogg"))
        return "tone.ogg"
    if kind == "opus":
        _ffmpeg(*_TONE, "-c:a", "libopus", str(root / "tone.opus"))
        return "tone.opus"
    if kind == "mp3":
        _ffmpeg(*_TONE, "-c:a", "libmp3lame", str(root / "plain.mp3"))
        return "plain.mp3"
    if kind == "mp3 with cover art":
        cover = root / "cover.png"
        _ffmpeg(*_PICTURE, "-frames:v", "1", str(cover))
        _ffmpeg(*_TONE, "-i", str(cover), "-map", "0:a", "-map", "1:v", "-c:a", "libmp3lame",
                "-c:v", "copy", "-disposition:v", "attached_pic", str(root / "show.mp3"))
        return "show.mp3"
    if kind == "video":
        _ffmpeg(*_PICTURE, *_TONE, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                "-shortest", str(root / "clip.mp4"))
        return "clip.mp4"
    if kind == "silent video":
        _ffmpeg(*_PICTURE, "-c:v", "libx264", "-preset", "ultrafast", str(root / "mute.mp4"))
        return "mute.mp4"
    raise ValueError(kind)


def _run_in_process(*, url, outtmpl, ydl_opts, phase, progress_cb, logger, stop=None) -> None:
    code = ytdlp_runner.run(
        {"url": url, "outtmpl": outtmpl, "ydl_opts": ydl_opts, "phase": phase}
    )
    if code:
        raise RuntimeError("yt-dlp failed")


@pytest.fixture
def served(tmp_path, monkeypatch):
    """(make(kind) -> url, the paths requested so far)."""
    monkeypatch.setattr(downloader, "_run_download", _run_in_process)
    root = tmp_path / "served"
    root.mkdir()
    requests: list[str] = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            return

        def do_GET(self) -> None:  # noqa: N802 - the base class names it
            requests.append(self.path)
            super().do_GET()

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(root))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        yield (lambda kind: f"{base}/{_make_source(root, kind)}"), requests
    finally:
        server.shutdown()


def _download(url: str, media_dir: Path, *, audio_only: bool = False):
    phases: list[tuple[str, str]] = []
    result = downloader.download_video_and_audio(
        source_url=url,
        media_dir=media_dir,
        progress_cb=lambda phase, payload: None,
        phase_cb=lambda phase, status: phases.append((phase, status)),
        logger=logging.getLogger("test.audio_only_source"),
        audio_only=audio_only,
    )
    return result, phases


def _streams(path: Path) -> list[str]:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
         str(path)],
        check=True, capture_output=True, text=True,
    )
    return proc.stdout.split()


def _files(media_dir: Path) -> list[str]:
    return sorted(p.name for p in media_dir.iterdir())


@pytest.mark.parametrize(
    ("kind", "audio_name"),
    [
        ("ogg", "audio.original.ogg"),
        ("opus", "audio.original.opus"),
        # An mp3 stays an mp3: Safari does not play it in Matroska (vts-r6wh).
        ("mp3", "audio.original.mp3"),
        ("mp3 with cover art", "audio.original.mp3"),
    ],
)
def test_a_source_without_video_becomes_an_audio_only_download(
    served, tmp_path, kind, audio_name
):
    make, requests = served
    url = make(kind)
    _download(url, tmp_path / "asked", audio_only=True)
    asked_for = len(requests)
    requests.clear()

    (video, audio, _), phases = _download(url, tmp_path / "media")

    assert video is None
    assert audio == tmp_path / "media" / audio_name
    assert _streams(audio) == ["audio"]
    assert _files(tmp_path / "media") == sorted([audio_name, downloader.NO_VIDEO_MARKER])
    # No more was fetched than for a person who had ticked "Audio only".
    assert len(requests) == asked_for, requests
    started = {phase for phase, status in phases if status == "running"}
    assert started == {phase for phase, status in phases if status == "done"}
    assert media_kind(_find_media_file(str(tmp_path))) == "audio"


def test_a_video_is_still_downloaded_and_merged(served, tmp_path):
    make, _ = served

    (video, audio, _), _ = _download(make("video"), tmp_path / "media")

    assert video == tmp_path / "media" / "video.mkv"
    assert sorted(_streams(video)) == ["audio", "video"]
    assert _files(tmp_path / "media") == ["audio.original.m4a", "video.mkv"]


def test_a_download_replaces_the_audio_of_an_earlier_one(served, tmp_path):
    """An "Audio only" run of before stored an mp3 as .mka. Downloading again
    must not leave both: extraction takes the first audio.original.*, playback
    the last (vts-r6wh)."""
    make, _ = served
    media = tmp_path / "media"
    media.mkdir()
    (media / "audio.original.mka").write_bytes(b"old")
    (media / "audio.original.mka.probe.json").write_text("{}")

    _download(make("mp3"), media)

    assert _files(media) == ["audio.original.mp3", downloader.NO_VIDEO_MARKER]


def test_a_video_without_sound_says_so(served, tmp_path):
    make, _ = served

    with pytest.raises(RuntimeError, match="The source has no sound"):
        _download(make("silent video"), tmp_path / "media")

    assert not (tmp_path / "media" / "video.mkv").exists()
    assert not list((tmp_path / "media").glob("audio.original.*"))


def _step_state(tmp_path: Path, *, audio_only: bool) -> tuple[SimpleNamespace, StepState]:
    ctx = SimpleNamespace(task_flag=lambda options, key, *, default: options.get(key, default))
    st = StepState(
        task_id=uuid.uuid4(),
        user_id=str(uuid.uuid4()),
        dirs={"media": tmp_path / "media", "outputs": tmp_path / "outputs",
              "segments": tmp_path / "segments"},
        logger=logging.getLogger("test.audio_only_source"),
        task_options={"audio_only": audio_only},
    )
    return ctx, st


@pytest.mark.asyncio
async def test_a_source_found_to_have_no_video_is_not_downloaded_again(served, tmp_path):
    """A resumed run or a reprocess from Download must not need the link again."""
    make, _ = served
    _download(make("ogg"), tmp_path / "media")

    ctx, st = _step_state(tmp_path, audio_only=False)

    assert await DownloadStep().already_done(ctx, st)
    assert await DownloadStep().run(ctx, st)


@pytest.mark.asyncio
async def test_unticking_audio_only_still_fetches_the_video(served, tmp_path):
    make, _ = served
    _download(make("video"), tmp_path / "media", audio_only=True)

    ctx, st = _step_state(tmp_path, audio_only=False)

    assert not await DownloadStep().already_done(ctx, st)
