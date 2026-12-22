"""Concatenating uploaded parts into the single artefacts the pipeline uses.

Durations are the assertion that matters: stream-copy concat of mismatched
inputs produces a WRONG DURATION without ffmpeg raising an error, so a test
that only checked the exit code would pass on a broken file (vts-vm0).
"""
from __future__ import annotations

import pytest
import subprocess
from pathlib import Path

from vts.services.media import (
    concat_audio_stream_copy,
    concat_to_audio_16k_mono,
    concat_video_stream_copy,
    probe_duration,
)


def _audio(path: Path, seconds: int, freq: int, sample_rate: int, channels: int) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi",
         "-i", f"sine=frequency={freq}:duration={seconds}:sample_rate={sample_rate}",
         "-ac", str(channels), str(path)],
        capture_output=True, check=True,
    )
    return path


def _video(path: Path, seconds: int, freq: int) -> Path:
    subprocess.run(
        ["ffmpeg", "-y",
         "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=25:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}:sample_rate=44100",
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-ar", "44100",
         "-shortest", str(path)],
        capture_output=True, check=True,
    )
    return path


def test_audio_concat_sums_durations_across_formats(tmp_path):
    """Heterogeneous inputs join losslessly once normalised — 2+3+1 = 6."""
    a = _audio(tmp_path / "a.mp3", 2, 440, 44100, 2)
    b = _audio(tmp_path / "b.wav", 3, 880, 48000, 1)
    c = _audio(tmp_path / "c.ogg", 1, 660, 22050, 2)
    out = tmp_path / "audio_16k.wav"

    durations = concat_to_audio_16k_mono([a, b, c], out, tmp_path / "log.txt", tmp_path)

    assert out.exists()
    assert abs(probe_duration(out) - 6.0) < 0.2
    assert len(durations) == 3
    assert abs(durations[0] - 2.0) < 0.2
    assert abs(sum(durations) - 6.0) < 0.2


def test_audio_concat_output_is_16k_mono(tmp_path):
    a = _audio(tmp_path / "a.mp3", 1, 440, 44100, 2)
    out = tmp_path / "audio_16k.wav"
    concat_to_audio_16k_mono([a], out, tmp_path / "log.txt", tmp_path)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=sample_rate,channels",
         "-of", "csv=p=0", str(out)],
        capture_output=True, text=True, check=True,
    )
    assert "16000" in probe.stdout and probe.stdout.strip().endswith("1")


def test_video_concat_sums_durations(tmp_path):
    a = _video(tmp_path / "a.mp4", 2, 440)
    b = _video(tmp_path / "b.mp4", 2, 880)
    out = tmp_path / "video.mkv"

    concat_video_stream_copy([a, b], out, tmp_path / "log.txt", tmp_path)

    assert out.exists()
    assert abs(probe_duration(out) - 4.0) < 0.3


def test_video_concat_preserves_the_video_stream(tmp_path):
    a = _video(tmp_path / "a.mp4", 1, 440)
    out = tmp_path / "video.mkv"
    concat_video_stream_copy([a], out, tmp_path / "log.txt", tmp_path)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
         "-of", "csv=p=0", str(out)],
        capture_output=True, text=True, check=True,
    )
    assert "video" in probe.stdout


def _with_cover(source: Path, target: Path, *, first: bool = False) -> Path:
    """`source` with cover art larger than its picture. `first`: ffmpeg lists
    the cover before the video, as it does when the file's header names it
    before the tracks."""
    cover = source.with_suffix(".jpg")
    _ffmpeg("-f", "lavfi", "-i", "color=red:size=1280x1280:rate=1", "-frames:v", "1", str(cover))
    _ffmpeg("-i", str(source), "-i", str(cover), "-map", "0", "-map", "1", "-c", "copy",
            "-disposition:v:1", "attached_pic", str(target))
    if first:
        target.write_bytes(_tags_before_tracks(target.read_bytes()))
    return target


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", *args], capture_output=True, check=True)


def _boxes(data: bytes) -> list[tuple[bytes, bytes]]:
    out, at = [], 0
    while at < len(data):
        size = int.from_bytes(data[at:at + 4], "big")
        out.append((data[at + 4:at + 8], data[at:at + size]))
        at += size
    return out


def _tags_before_tracks(mp4: bytes) -> bytes:
    top = _boxes(mp4)
    names = [name for name, _ in top]
    # The media data lies before the header, so its offsets stay right.
    assert names.index(b"mdat") < names.index(b"moov")
    order = {b"mvhd": 0, b"udta": 1}
    return b"".join(
        box if name != b"moov" else box[:8] + b"".join(
            inner for _, inner in sorted(_boxes(box[8:]), key=lambda b: order.get(b[0], 2))
        )
        for name, box in top
    )


def _streams(path: Path) -> list[str]:
    """codec, width and packet count of each stream."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-count_packets", "-show_entries",
         "stream=codec_name,width,nb_read_packets", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    )
    return probe.stdout.split()


@pytest.mark.parametrize("covers", [
    ("last", "last"), ("first", "first"), ("last", None), ("first", None), (None, "first"),
    ("first", "last"), ("last",), ("first",),
])
def test_video_concat_joins_the_video_not_its_cover(tmp_path, covers):
    parts = []
    for index, cover in enumerate(covers):
        part = _video(tmp_path / f"plain{index}.mp4", 2, 440)
        if cover:
            part = _with_cover(part, tmp_path / f"part{index}.mp4", first=cover == "first")
        parts.append(part)
    whole = _streams(parts[-1] if covers[-1] is None else tmp_path / f"plain{len(covers) - 1}.mp4")
    assert whole == ["h264,320,50", "aac,88"]
    out = tmp_path / "video.mkv"

    concat_video_stream_copy(parts, out, tmp_path / "log.txt", tmp_path / "work")

    count = len(parts)
    assert _streams(out) == [f"h264,320,{50 * count}", f"aac,{88 * count}"]
    assert abs(probe_duration(out) - 2.0 * count) < 0.1


@pytest.mark.parametrize("count", [1, 2])
def test_video_concat_takes_parts_without_sound(tmp_path, count):
    parts = []
    for index in range(count):
        part = tmp_path / f"part{index}.mp4"
        _ffmpeg("-i", str(_video(tmp_path / f"plain{index}.mp4", 2, 440)), "-an", "-c", "copy", str(part))
        parts.append(part)
    out = tmp_path / "video.mkv"

    concat_video_stream_copy(parts, out, tmp_path / "log.txt", tmp_path / "work")

    assert _streams(out) == [f"h264,320,{50 * count}"]


def test_video_concat_joins_parts_that_list_their_streams_differently(tmp_path):
    first = _video(tmp_path / "a.mp4", 2, 440)
    second = tmp_path / "b.mp4"
    _ffmpeg("-i", str(first), "-map", "0:a", "-map", "0:v", "-c", "copy", str(second))
    out = tmp_path / "video.mkv"

    concat_video_stream_copy([first, second], out, tmp_path / "log.txt", tmp_path / "work")

    assert _streams(out) == ["h264,320,100", "aac,176"]
    assert abs(probe_duration(out) - 4.0) < 0.1


def test_audio_concat_respects_input_order(tmp_path):
    """Order in equals order out — the whole ordering feature depends on it."""
    short = _audio(tmp_path / "short.wav", 1, 440, 16000, 1)
    long = _audio(tmp_path / "long.wav", 3, 880, 16000, 1)
    out = tmp_path / "audio_16k.wav"
    durations = concat_to_audio_16k_mono([long, short], out, tmp_path / "log.txt", tmp_path)
    assert abs(durations[0] - 3.0) < 0.2
    assert abs(durations[1] - 1.0) < 0.2


def _audio_codec(path: Path) -> str:
    return subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def test_audio_stream_copy_preserves_the_original_encoding(tmp_path):
    """A set of same-codec parts joins without re-encoding (vts-08q).

    Measured: opus 48k stereo parts of 1+2+3s stream-copy to 6.026s with the
    codec, sample rate and channel count intact. That is the whole point —
    the player should serve what the user uploaded, not the 16 kHz mono copy
    the transcription pipeline needs.
    """
    inputs = []
    for index, seconds in enumerate((1, 2), start=1):
        path = tmp_path / f"p{index}.opus"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi",
             "-i", f"sine=frequency={440 * index}:duration={seconds}:sample_rate=48000",
             "-ac", "2", "-c:a", "libopus", "-b:a", "64k", str(path)],
            capture_output=True, check=True,
        )
        inputs.append(path)

    out = tmp_path / "combined.opus"
    concat_audio_stream_copy(inputs, out, tmp_path / "log.txt", tmp_path)

    assert out.exists()
    # Duration, not the exit code: ffmpeg stays silent on a broken concat.
    assert abs(probe_duration(out) - 3.0) < 0.2
    assert _audio_codec(out) == "opus"


def test_audio_stream_copy_rejects_mixed_codecs(tmp_path):
    """Refuse rather than produce the silent catastrophe.

    Measured: concatenating opus with mp3 by stream copy yields 1181 seconds
    for 4 seconds of input, and ffmpeg reports NO error at all. So the guard
    must be a parameter check, never a returncode check.
    """
    opus = tmp_path / "a.opus"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-c:a", "libopus", str(opus)],
        capture_output=True, check=True,
    )
    mp3 = tmp_path / "b.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=660:duration=2",
         "-c:a", "libmp3lame", str(mp3)],
        capture_output=True, check=True,
    )

    with pytest.raises(ValueError, match="b.mp3"):
        concat_audio_stream_copy([opus, mp3], tmp_path / "out.opus",
                                 tmp_path / "log.txt", tmp_path)


def test_audio_stream_copy_allows_differing_sample_rate(tmp_path):
    """Codec is the only hard requirement (vts-08q).

    Differing sample rate/channels shifts pitch by ~0.7% (measured: an 880 Hz
    tone came back at 874 Hz) — below the threshold of noticing, and far
    better than falling back to 16 kHz mono for the whole set.
    """
    parts = []
    for index, (rate, channels) in enumerate(((48000, 2), (44100, 1)), start=1):
        path = tmp_path / f"r{index}.opus"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi",
             "-i", f"sine=frequency=440:duration=2:sample_rate={rate}",
             "-ac", str(channels), "-c:a", "libopus", str(path)],
            capture_output=True, check=True,
        )
        parts.append(path)

    out = tmp_path / "mixed.opus"
    concat_audio_stream_copy(parts, out, tmp_path / "log.txt", tmp_path)
    assert abs(probe_duration(out) - 4.0) < 0.2
