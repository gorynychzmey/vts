"""A YouTube client that serves audio formats only does not mean the video has
no picture: the next client is asked before the run settles for the audio."""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

import pytest
from yt_dlp import YoutubeDL

from tests.test_downloader_audio_only_source import _files, _make_source, _streams
from vts.services import downloader
from vts.services.child_process import ProcessStopped

URL = "https://www.youtube.com/watch?v=abc"
CLIENTS = list(downloader.YOUTUBE_CLIENT_FALLBACK_ORDER)


@pytest.fixture
def youtube(tmp_path, monkeypatch):
    """`serve(client -> "audio" | "video" | an exception)`; returns the list of
    (phase, client) asked. Formats are picked by yt-dlp's own selector."""
    root = tmp_path / "served"
    root.mkdir()
    files = {"audio": root / _make_source(root, "opus"), "video": root / _make_source(root, "video")}
    formats = {
        "audio": [{"format_id": "a", "vcodec": "none", "acodec": "opus", "ext": "webm"}],
        "video": [
            {"format_id": "a", "vcodec": "none", "acodec": "opus", "ext": "webm"},
            {"format_id": "av", "vcodec": "avc1", "acodec": "mp4a", "ext": "mp4"},
        ],
    }
    asked: list[tuple[str, str]] = []

    def serve(answers: dict[str, object], default: object = "audio") -> list[tuple[str, str]]:
        def run_download(*, outtmpl, ydl_opts, phase, **_kwargs) -> None:
            client = ydl_opts["extractor_args"]["youtube"]["player_client"][0]
            asked.append((phase, client))
            answer = answers.get(client, default)
            if isinstance(answer, Exception):
                Path(outtmpl.replace("%(ext)s", "mp4.part")).write_bytes(b"half")
                raise answer
            served = formats[answer]
            select = YoutubeDL({"quiet": True}).build_format_selector(ydl_opts["format"])
            chosen = list(select({
                "formats": served,
                "incomplete_formats": all(f["vcodec"] == "none" for f in served),
            }))
            if not chosen:
                raise RuntimeError("Requested format is not available")
            has_video = chosen[0]["vcodec"] != "none"
            shutil.copy(files["video" if has_video else "audio"],
                        outtmpl.replace("%(ext)s", "mp4" if has_video else "opus"))

        monkeypatch.setattr(downloader, "_run_download", run_download)
        return asked

    return serve


def _download(media: Path, **options):
    return downloader.download_video_and_audio(
        source_url=URL, media_dir=media, progress_cb=lambda *_: None,
        phase_cb=lambda *_: None, logger=logging.getLogger("test"), **options,
    )


def test_the_next_client_is_asked_for_the_video(youtube, tmp_path):
    asked = youtube({CLIENTS[1]: RuntimeError("403"), CLIENTS[2]: "video"})
    media = tmp_path / "media"

    video, audio, client = _download(media)

    assert video == media / "video.mkv"
    assert sorted(_streams(video)) == ["audio", "video"]
    assert client == CLIENTS[2]
    assert _files(media) == [audio.name, "video.mkv"]
    assert [c for phase, c in asked if phase == "video"] == CLIENTS[:3]


def test_only_when_no_client_has_video_is_the_audio_kept(youtube, tmp_path):
    asked = youtube({CLIENTS[-1]: RuntimeError("403")})
    media = tmp_path / "media"

    video, audio, client = _download(media)

    assert (video, client) == (None, CLIENTS[0])
    assert _streams(audio) == ["audio"]
    assert _files(media) == ["audio.original.opus", downloader.NO_VIDEO_MARKER]
    assert asked == [("video", c) for c in CLIENTS]


def test_a_configured_client_is_the_only_one_asked(youtube, tmp_path):
    asked = youtube({}, default="audio")

    video, _audio, client = _download(tmp_path / "media", ytdlp_youtube_player_client="web")

    assert (video, client) == (None, "web")
    assert asked == [("video", "web")]


def test_stopping_the_search_ends_the_download(youtube, tmp_path):
    youtube({CLIENTS[1]: ProcessStopped("yt-dlp")})
    media = tmp_path / "media"

    with pytest.raises(ProcessStopped):
        _download(media)

    # Not taken for a finished run, and the next one leaves nothing of it.
    assert not (media / downloader.NO_VIDEO_MARKER).exists()
    youtube({}, default="video")
    _download(media)
    assert _files(media) == ["audio.original.opus", "video.mkv"]
