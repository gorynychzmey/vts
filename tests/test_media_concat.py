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
    extract_audio_16k_mono,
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
    """Opus describes itself in every packet, so mono and stereo parts join as
    they are, far better than 16 kHz mono for the whole set (vts-08q)."""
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


def _heard(path: Path, seconds: float) -> int:
    """The pitch at that moment of what a player hears, within 10 Hz."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", "16000",
         "-f", "s16le", "-"], capture_output=True, check=True,
    ).stdout
    samples = memoryview(raw).cast("h")[int(seconds * 16000):int((seconds + 0.5) * 16000)]
    ups = sum(1 for a, b in zip(samples, samples[1:]) if a < 0 <= b)
    return round(ups * 2 / 10) * 10


@pytest.mark.parametrize("second", [(44100, 1), (48000, 2)], ids=["same", "other rate"])
def test_flac_parts_are_all_there_and_the_header_says_so(tmp_path, second):
    """vts-oyww: the header kept the first part's length, and a part in
    another rate was not played at all."""
    parts = [_audio(tmp_path / "a.flac", 2, 440, 44100, 1), _audio(tmp_path / "b.flac", 2, 880, *second)]
    out = tmp_path / "out.flac"
    concat_audio_stream_copy(parts, out, tmp_path / "log.txt", tmp_path / "work")
    assert abs(probe_duration(out) - 4.0) < 0.05
    assert (_heard(out, 1), _heard(out, 3)) == (440, 880)
    assert _audio_codec(out) == "flac"


@pytest.mark.parametrize("suffix", ["m4a", "wav", "ogg"])
def test_parts_in_another_rate_are_not_joined_as_they_are(tmp_path, suffix):
    """They played some 9% off in length and pitch; the caller falls back."""
    parts = [_audio(tmp_path / f"a.{suffix}", 1, 440, 44100, 1), _audio(tmp_path / f"b.{suffix}", 1, 440, 48000, 1)]
    with pytest.raises(ValueError, match="48000 Hz"):
        concat_audio_stream_copy(parts, tmp_path / f"out.{suffix}", tmp_path / "log.txt", tmp_path / "work")


def test_one_codec_in_two_containers_is_not_joined_as_it_is(tmp_path):
    parts = [_audio(tmp_path / "a.m4a", 1, 440, 44100, 1), _audio(tmp_path / "b.aac", 1, 440, 44100, 1)]
    with pytest.raises(ValueError, match="counts time"):
        concat_audio_stream_copy(parts, tmp_path / "out.m4a", tmp_path / "log.txt", tmp_path / "work")


def test_mp3_parts_in_another_rate_join_as_they_are(tmp_path):
    parts = [_audio(tmp_path / "a.mp3", 2, 440, 44100, 1), _audio(tmp_path / "b.mp3", 2, 880, 48000, 2)]
    out = tmp_path / "out.mp3"
    concat_audio_stream_copy(parts, out, tmp_path / "log.txt", tmp_path / "work")
    assert (_heard(out, 1), _heard(out, 3)) == (440, 880)


def _frame_times(path: Path) -> list[float]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
         "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True,
    ).stdout
    return sorted(float(line.strip(",")) for line in out.split())


def _b_frames(path: Path, freq: int, *extra: str) -> Path:
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=2:sample_rate=44100",
            "-c:v", "libx264", "-bf", "3", "-b_strategy", "0", "-pix_fmt", "yuv420p", *extra, "-shortest", str(path))
    return path


@pytest.mark.parametrize("names", [
    ("a.mp4", "b.mkv"), ("a.mkv", "b.mp4"), ("a.mp4", "b.90k.mp4"), ("a.avi", "b.avi"), ("a.avi",),
])
def test_video_parts_follow_each_other_whatever_their_containers(tmp_path, names):
    """vts-mu9k: the second part's times were read in the first one's time
    base, so it lay over the first or minutes behind it. AVI has no
    presentation times, and its B-frames failed the join."""
    parts = []
    for name, freq in zip(names, (440, 880)):
        extra = ["-video_track_timescale", "90000"] if ".90k." in name else []
        extra += ["-c:a", "libmp3lame"] if name.endswith(".avi") else ["-c:a", "aac"]
        parts.append(_b_frames(tmp_path / name, freq, *extra))
    out = tmp_path / "out.mkv"
    concat_video_stream_copy(parts, out, tmp_path / "log.txt", tmp_path / "work")

    times = _frame_times(out)
    assert len(times) == len(set(times)) == 50 * len(names)
    assert max(b - a for a, b in zip(times, times[1:])) < 0.15
    assert abs(probe_duration(out) - 2 * len(names)) < 0.2
    # Shown in order: the decoder gives the frames in the order of the picture.
    shown = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(out), "-map", "0:v", "-fps_mode", "passthrough",
         "-f", "framemd5", "-"], capture_output=True, text=True, check=True,
    ).stdout
    at = [int(line.split(",")[2]) for line in shown.splitlines() if not line.startswith("#")]
    # One frame of an AVI part may be off; without dts2pts every group was.
    assert sum(b < a for a, b in zip(at, at[1:])) <= sum(n.endswith(".avi") for n in names)
    assert _heard(out, 1) == 440
    if len(names) > 1:
        assert _heard(out, 3) == 880


def test_the_transcript_is_of_the_track_the_player_plays(tmp_path):
    """vts-1hy7: ffmpeg's own choice is the track with more channels."""
    source = tmp_path / "two.mkv"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
            "-map", "0:v", "-map", "1:a", "-map", "2:a", "-ac:a:0", "1", "-ac:a:1", "2",
            "-disposition:a", "0", str(source))
    wav = tmp_path / "out.wav"
    extract_audio_16k_mono(source, wav, tmp_path / "log.txt")
    assert _heard(wav, 1) == 440
    joined = tmp_path / "joined.mkv"
    concat_video_stream_copy([source, source], joined, tmp_path / "log.txt", tmp_path / "work")
    assert _heard(joined, 1) == 440


def test_an_empty_first_track_does_not_hide_the_sound(tmp_path):
    source = tmp_path / "empty-first.mkv"
    silent = tmp_path / "none.wav"
    _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0", str(silent))
    _ffmpeg("-i", str(silent), "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
            "-map", "0:a", "-map", "1:a", "-c:a", "pcm_s16le", str(source))
    wav = tmp_path / "out.wav"
    extract_audio_16k_mono(source, wav, tmp_path / "log.txt")
    assert _heard(wav, 1) == 880


_TONES = (440, 660, 880)


def _sound_by_time(path: Path) -> list[int]:
    """What is heard in each tenth of a second, as a player times it: one of
    _TONES, or 0 for silence."""
    import array
    import math

    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
         "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
        capture_output=True, check=True,
    ).stdout
    samples = array.array("h", raw)
    heard = []
    for start in range(0, len(samples) - 799, 800):
        window = samples[start:start + 800]
        power = {
            tone: math.hypot(
                sum(v * math.cos(2 * math.pi * tone * i / 8000) for i, v in enumerate(window)),
                sum(v * math.sin(2 * math.pi * tone * i / 8000) for i, v in enumerate(window)),
            ) / 800
            for tone in _TONES
        }
        loudest = max(power, key=power.__getitem__)
        heard.append(loudest if power[loudest] > 300 else 0)
    return heard


def _plain_clip(path: Path) -> Path:
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3:sample_rate=44100",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path))
    return path


def _trimmed_clip(path: Path) -> Path:
    """Cut the way a phone cuts: the file keeps 2.3 s that are not shown."""
    whole = path.with_name("whole-" + path.name)
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=5",
            "-f", "lavfi", "-i", "sine=frequency=660:duration=5:sample_rate=44100",
            "-c:v", "libx264", "-g", "125", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", str(whole))
    _ffmpeg("-ss", "2.3", "-i", str(whole), "-c", "copy", str(path))
    return path


def _late_sound_clip(path: Path) -> Path:
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=5",
            "-itsoffset", "2", "-f", "lavfi", "-i", "sine=frequency=880:duration=3:sample_rate=44100",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path))
    return path


_CLIPS = {"plain": _plain_clip, "trimmed": _trimmed_clip, "late": _late_sound_clip}


@pytest.mark.parametrize("kinds", [
    ("trimmed", "plain"), ("plain", "trimmed", "plain"), ("late", "plain"),
    ("plain", "late", "plain"), ("trimmed", "late", "trimmed", "plain"), ("trimmed",),
])
def test_the_transcript_keeps_time_with_the_joined_video(tmp_path, kinds):
    """vts-ine0: the hidden start of a trimmed clip came back in the video, and
    the wait for a late sound was missing in the WAV, so everything after
    either was at another time in the transcript than in the player."""
    parts = [_CLIPS[kind](tmp_path / f"{i}-{kind}.mp4") for i, kind in enumerate(kinds)]
    video, wav = tmp_path / "video.mkv", tmp_path / "audio.wav"
    log, work = tmp_path / "log.txt", tmp_path / "work"
    places = concat_video_stream_copy(parts, video, log, work)
    lengths = concat_to_audio_16k_mono(parts, wav, log, work, places=places)

    shown, transcribed = _sound_by_time(video), _sound_by_time(wav)
    # Two tenths at a boundary may fall to either side.
    apart = [i for i, (a, b) in enumerate(zip(shown, transcribed)) if a != b]
    assert all(i + 1 not in apart or i + 2 not in apart for i in apart), (shown, transcribed)
    assert len(apart) <= 2 * len(kinds), (shown, transcribed)
    assert abs(len(shown) - len(transcribed)) <= 1
    # Each part's own sound, whole: 3 s, the 2.7 s left of the trimmed one, 3 s.
    expected = {"plain": (440, 30), "trimmed": (660, 27), "late": (880, 30)}
    for tone in _TONES:
        count = sum(expected[k][1] for k in kinds if expected[k][0] == tone)
        assert abs(transcribed.count(tone) - count) <= 2 * len(kinds), transcribed
    # The pictures follow each other, none over another's time.
    times = _frame_times(video)
    assert len(times) == len(set(times))
    assert max(b - a for a, b in zip(times, times[1:])) < 0.15
    assert abs(sum(lengths) - probe_duration(video)) < 0.15


def test_sound_that_starts_late_stays_late_in_a_single_file(tmp_path):
    clip = _late_sound_clip(tmp_path / "late.mp4")
    wav = tmp_path / "out.wav"
    extract_audio_16k_mono(clip, wav, tmp_path / "log.txt")
    heard = _sound_by_time(wav)
    assert heard.index(880) in (19, 20)
    assert set(heard[:19]) == {0}


@pytest.mark.parametrize("live", [(0, 1), (1,)], ids=["all", "second"])
def test_a_part_that_does_not_say_its_length_keeps_its_sound(tmp_path, live):
    """A recording made in a browser, or cut off, has no duration in its header."""
    parts = []
    for index, tone in enumerate((440, 880, 660)):
        parts.append(tmp_path / f"{index}.webm")
        _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2",
                "-f", "lavfi", "-i", f"sine=frequency={tone}:duration=2:sample_rate=48000",
                "-c:v", "libvpx", "-deadline", "realtime", "-c:a", "libopus",
                *(["-live", "1"] if index in live else []), str(parts[-1]))
    assert probe_duration(parts[1]) == 0
    video, wav = tmp_path / "video.mkv", tmp_path / "audio.wav"
    log, work = tmp_path / "log.txt", tmp_path / "work"
    places = concat_video_stream_copy(parts, video, log, work)
    concat_to_audio_16k_mono(parts, wav, log, work, places=places)
    for file in (video, wav):
        assert [_heard(file, at) for at in (0.7, 2.7, 4.7)] == [440, 880, 660]


def _with_timestamps(path: Path, setts: str) -> Path:
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=10:sample_rate=48000",
            "-c:a", "libopus", "-bsf:a", f"setts=ts={setts}", str(path))
    return path


@pytest.mark.parametrize("packets", [20, 150])
def test_sound_that_arrives_in_bursts_is_not_cut(tmp_path, packets):
    # Packets of 20 ms: so many with almost one time, then a step.
    clip = _with_timestamps(
        tmp_path / "bursts.mkv", f"floor(N/{packets})*{packets * 0.02}/TB+mod(N\\,{packets})*0.001/TB")
    wav = tmp_path / "out.wav"
    extract_audio_16k_mono(clip, wav, tmp_path / "log.txt")
    assert _sound_by_time(wav).count(440) >= 98


def test_a_jump_in_the_timestamps_does_not_make_a_day_of_silence(tmp_path):
    clip = _with_timestamps(tmp_path / "jump.mkv", "PTS+gte(N\\,250)*36000/TB")
    assert probe_duration(clip) > 36000
    wav = tmp_path / "out.wav"
    extract_audio_16k_mono(clip, wav, tmp_path / "log.txt")
    assert abs(probe_duration(wav) - 10) < 0.2


def test_sound_that_starts_late_stays_late_in_a_transport_stream(tmp_path):
    clip = tmp_path / "late.ts"
    _ffmpeg("-i", str(_late_sound_clip(tmp_path / "late.mp4")), "-c", "copy", str(clip))
    wav = tmp_path / "out.wav"
    extract_audio_16k_mono(clip, wav, tmp_path / "log.txt")
    assert _sound_by_time(wav).index(880) in (19, 20, 21)


def test_sparse_speech_keeps_its_times(tmp_path):
    """A participant's track of a call: silence is not stored, only skipped."""
    clip = _with_timestamps(tmp_path / "sparse.mkv", "PTS+floor(N/50)*300/TB")
    wav = tmp_path / "out.wav"
    extract_audio_16k_mono(clip, wav, tmp_path / "log.txt")
    # A second of sound, 300 s of nothing, and so on.
    assert abs(probe_duration(wav) - 10 * 301) < 1
    assert _heard(wav, 5 * 301 + 0.3) == 440
    assert _heard(wav, 5 * 301 + 150) == 0


@pytest.mark.parametrize("suffix", [".mp3", ".wav"])
def test_tags_that_are_not_utf8_do_not_stop_the_extraction(tmp_path, suffix):
    """ffmpeg prints the tags as they are, here in cp1251 (vts-r29y)."""
    title = "Лекция".encode("cp1251")
    source = tmp_path / f"old{suffix}"
    if suffix == ".mp3":
        _ffmpeg("-f", "lavfi", "-i", "sine=duration=1", "-map_metadata", "-1",
                "-id3v2_version", "0", "-write_xing", "0", str(source))
        # ID3v1: the last 128 bytes, fields of fixed length.
        source.write_bytes(source.read_bytes() + b"TAG" + title.ljust(124, b"\0") + b"\xff")
    else:
        _ffmpeg("-f", "lavfi", "-i", "sine=duration=1", "-metadata", "title=ABCDEF", str(source))
        data = source.read_bytes()
        assert data.count(b"ABCDEF") == 1
        source.write_bytes(data.replace(b"ABCDEF", title))
    printed = subprocess.run(["ffmpeg", "-i", str(source)], capture_output=True).stderr
    assert title in printed, "ffmpeg no longer prints the tag; the test proves nothing"

    output = tmp_path / "audio_16k.wav"
    extract_audio_16k_mono(source, output, tmp_path / "log.txt")

    assert output.stat().st_size > 30_000  # one second of it
