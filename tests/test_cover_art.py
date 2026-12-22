"""The cover art of an audio file is a video stream to ffmpeg, but not a video
(vts-qb8s). Real ffmpeg on generated files."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from vts.services.media import probe_duration, probe_media
from vts.services.storage import ensure_task_dirs

# Fixtures and helpers of the multi-file tests.
from tests.test_extract_audio_multi import _Ctx, _State
from tests.test_uploads_multi_finalize import (  # noqa: F401
    _HEADERS,
    _tmp_artifacts,
    _upload_set,
    _wire_redis,
)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True, capture_output=True)


def _mp3_with_cover(path: Path, seconds: int, freq: int) -> Path:
    cover = path.with_suffix(".png")
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x64", "-frames:v", "1", str(cover))
    _ffmpeg("-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}", "-i", str(cover),
            "-map", "0:a", "-map", "1:v", "-c:a", "libmp3lame", "-c:v", "copy",
            "-disposition:v", "attached_pic", str(path))
    cover.unlink()
    return path


def _m4a_with_cover(path: Path, seconds: int, freq: int) -> Path:
    cover = path.with_suffix(".png")
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x64", "-frames:v", "1", str(cover))
    # The ipod muxer (ffmpeg's choice for .m4a) takes no picture; mp4 does.
    _ffmpeg("-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}", "-i", str(cover),
            "-map", "0:a", "-map", "1:v", "-c:v", "copy", "-disposition:v", "attached_pic",
            "-f", "mp4", str(path))
    cover.unlink()
    return path


def _stream_types(path: Path) -> list[str]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return [s["codec_type"] for s in json.loads(out)["streams"]]


def test_cover_art_is_not_video(tmp_path):
    source = _mp3_with_cover(tmp_path / "show.mp3", 1, 440)
    assert _stream_types(source) == ["audio", "video"]  # what ffmpeg sees

    probe = probe_media(source)

    assert probe.has_video is False
    assert probe.video_signature() == (None, None, None, None)
    assert probe.audio_codec == "mp3"


def test_a_video_with_cover_art_is_still_described_by_its_picture_track(tmp_path):
    cover = tmp_path / "cover.png"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=32x32", "-frames:v", "1", str(cover))
    source = tmp_path / "clip.mp4"
    _ffmpeg("-i", str(cover), "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=1",
            "-map", "0:v", "-map", "1:v", "-c:v:0", "png", "-c:v:1", "libx264",
            "-disposition:v:0", "attached_pic", str(source))

    probe = probe_media(source)

    assert probe.has_video is True
    assert probe.video_signature() == ("h264", 64, 48, "10/1")


@pytest.mark.asyncio
async def test_a_set_of_mp3_files_with_cover_art_is_accepted(client, tmp_path):
    files = [
        (name, _mp3_with_cover(tmp_path / name, 1, freq).read_bytes())
        for name, freq in (("one.mp3", 440), ("two.mp3", 880))
    ]
    upload_id = await _upload_set(client, files)

    r = await client.post(f"/api/uploads/{upload_id}/finalize", headers=_HEADERS)

    assert r.status_code == 200, r.text
    assert r.json()["options"]["source_files_kind"] == "audio"


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix,make", [("mp3", _mp3_with_cover), ("m4a", _m4a_with_cover)])
async def test_a_set_with_cover_art_is_joined_into_audio_only(tmp_path, suffix, make):
    from vts.pipeline.steps.media import ExtractAudioStep

    dirs = ensure_task_dirs(tmp_path)
    parts = [
        make(dirs["media"] / f"audio.original.{i:03d}.{suffix}", seconds, freq)
        for i, (seconds, freq) in enumerate(((2, 440), (3, 880)))
    ]
    durations = sum(probe_duration(p) for p in parts)
    state = _State(dirs, {
        "source_files": [{"name": p.name} for p in parts],
        "source_files_kind": "audio",
    })

    assert await ExtractAudioStep().run(_Ctx(), state) is True

    combined = dirs["media"] / f"audio.combined.{suffix}"
    assert _stream_types(combined) == ["audio"]
    assert probe_duration(combined) == pytest.approx(durations, abs=0.1)
    assert not (dirs["media"] / "video.mkv").exists()
