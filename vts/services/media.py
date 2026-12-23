from __future__ import annotations

import json
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, TypedDict

from vts.services.child_process import run_child
from vts.services.storage import pending_output

# `stop`, wherever a function here takes one: set by another thread, it kills
# the ffmpeg or ffprobe in hand, starts no further one, and the call raises
# ProcessStopped. No output is left under its final name.


class SegmentSpec(TypedDict):
    segment_index: int
    start: float
    end: float
    file: str


def run_ffmpeg(
    command: list[str], log_path: Path | None = None, *, stop: threading.Event | None = None,
) -> None:
    proc = run_child(command, stop=stop)
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            if proc.stdout:
                f.write(proc.stdout + "\n")
            if proc.stderr:
                f.write(proc.stderr + "\n")
    if proc.returncode != 0:
        # Include the tail of stderr: without it the exception said only that
        # ffmpeg failed, and the actual reason lived in a log file that the
        # error message did not name (vts-c58).
        tail = "\n".join((proc.stderr or "").strip().splitlines()[-5:])
        detail = f"\n{tail}" if tail else ""
        raise RuntimeError(f"ffmpeg failed: {' '.join(command)}{detail}")


def probe_duration(path: Path, *, stop: threading.Event | None = None) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        str(path),
    ]
    proc = run_child(cmd, stop=stop)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}")
    payload = json.loads(proc.stdout)
    # A zero-sample WAV (e.g. silenceremove stripped all audio) yields
    # {"format": {}} with no "duration" key. Treat that as zero length so
    # callers' empty-output guards can engage instead of crashing.
    raw = payload.get("format", {}).get("duration")
    if raw is None:
        return 0.0
    return float(raw)


@dataclass(frozen=True)
class MediaProbe:
    """What one ffprobe call tells us about an uploaded file (vts-vm0).

    Ordering wants `creation_time`; video concat compatibility wants the stream
    parameters. One probe serves both.
    """

    duration_sec: float
    creation_time: str | None
    has_video: bool
    video_codec: str | None
    width: int | None
    height: int | None
    frame_rate: str | None
    audio_codec: str | None
    sample_rate: int | None
    channels: int | None
    audio_time_base: str | None = None

    def video_signature(self) -> tuple:
        return (self.video_codec, self.width, self.height, self.frame_rate)

    def audio_signature(self) -> tuple:
        return (self.audio_codec, self.sample_rate, self.channels)


def real_streams(streams: list[dict]) -> list[dict]:
    """ffprobe's streams without the cover art: a picture attached to an audio
    file is a video stream to ffmpeg, but not a video to anyone else. The probe
    must ask for `stream_disposition=attached_pic`."""
    return [s for s in streams if not (s.get("disposition") or {}).get("attached_pic")]


def probe_media(path: Path, *, stop: threading.Event | None = None) -> MediaProbe:
    """Inspect `path` with a single ffprobe call.

    Raises RuntimeError when ffprobe cannot read the file — the caller turns
    that into a task failure naming the file (vts-vm0).
    """
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration:format_tags=creation_time"
                         ":stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels,time_base"
                         ":stream_disposition=attached_pic",
        "-of", "json", str(path),
    ]
    proc = run_child(cmd, stop=stop)
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").strip().splitlines()[-3:])
        raise RuntimeError(f"ffprobe failed for {path.name}{': ' + tail if tail else ''}")
    payload = json.loads(proc.stdout or "{}")
    fmt = payload.get("format", {}) or {}
    streams = real_streams(payload.get("streams", []) or [])

    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    raw_duration = fmt.get("duration")
    try:
        duration = float(raw_duration) if raw_duration is not None else 0.0
    except (TypeError, ValueError):
        duration = 0.0

    def _int(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    return MediaProbe(
        duration_sec=duration,
        creation_time=(fmt.get("tags") or {}).get("creation_time"),
        has_video=video is not None,
        video_codec=(video or {}).get("codec_name"),
        width=_int((video or {}).get("width")),
        height=_int((video or {}).get("height")),
        frame_rate=(video or {}).get("r_frame_rate"),
        audio_codec=(audio or {}).get("codec_name"),
        sample_rate=_int((audio or {}).get("sample_rate")),
        channels=_int((audio or {}).get("channels")),
        audio_time_base=(audio or {}).get("time_base"),
    )


def extract_audio_16k_mono(
    input_file: Path, output_wav: Path, log_path: Path, *, stop: threading.Event | None = None,
) -> None:
    if output_wav.exists():
        return
    # The first sound track is the one a browser plays, whatever the tracks'
    # "default" marks say, and the one the joined video takes. ffmpeg's own
    # choice may be another, and the transcript would then be of that
    # (vts-1hy7).
    timeline = _keep_time(input_file, stop=stop)
    with pending_output(output_wav) as pending:

        def _extract(track: int) -> bool:
            run_ffmpeg(
                ["ffmpeg", "-y", "-i", str(input_file), "-map", f"0:a:{track}", "-vn",
                 *timeline,
                 "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(pending)],
                log_path, stop=stop,
            )
            return probe_duration(pending, stop=stop) > 0

        if _extract(0):
            return
        # A track with nothing in it plays as silence; the sound is in another.
        for track in range(1, _count_sound_tracks(input_file, stop=stop)):
            if _extract(track):
                return


# A longer pause is taken for a jump in the timestamps of a damaged file: filled,
# it makes hours of silence and gigabytes.
_LONGEST_PAUSE_S = 3600


def _keep_time(path: Path, *, stop: threading.Event | None = None) -> list[str]:
    """Arguments that keep the sound where the player has it (vts-ine0).

    A WAV has no timestamps: sound that starts after the picture, or pauses,
    keeps its place only if the gap is filled.
    """
    proc = run_child(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=format_name,start_time:stream=codec_type,start_time",
         "-of", "json", str(path)], stop=stop,
    )
    payload = json.loads(proc.stdout or "{}")
    fmt = payload.get("format") or {}

    def _seconds(value) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    wait = 0.0
    if fmt.get("format_name") == "mpegts":
        # Here ffmpeg counts from the start of the streams it reads, so the
        # wait for the sound is not in the timestamps it gives.
        sound = next((s for s in payload.get("streams") or [] if s.get("codec_type") == "audio"), {})
        wait = max(0.0, _seconds(sound.get("start_time")) - _seconds(fmt.get("start_time")))
    # aresample not only fills gaps but also cuts sound whose timestamps lie
    # behind it, as they do where they come in bursts. So none is let through
    # that is earlier than the end of the sound so far. The variables: 0 that
    # end, 1 this frame's time, 2 what jumps have added.
    times = (
        f"st(1,PTS+{wait:.6f}/TB-ld(2));"
        f"if(gt(ld(1)-ld(0),{_LONGEST_PAUSE_S}/TB),st(2,ld(2)+ld(1)-ld(0));st(1,ld(0)));"
        "st(1,max(ld(1),ld(0)));st(0,ld(1)+NB_SAMPLES);ld(1)"
    )
    return ["-af", f"asetpts='{times}',aresample=async=1:min_hard_comp=0.3:first_pts=0"]


def _count_sound_tracks(path: Path, *, stop: threading.Event | None = None) -> int:
    proc = run_child(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
         "-of", "json", str(path)], stop=stop,
    )
    return len(json.loads(proc.stdout or "{}").get("streams", []) or [])


def trim_initial_silence(
    input_wav: Path,
    output_wav: Path,
    log_path: Path,
    *,
    threshold_db: float,
    min_duration_sec: float,
    max_trim_seconds: float,
    stop: threading.Event | None = None,
) -> float:
    input_duration = probe_duration(input_wav, stop=stop)
    if output_wav.exists():
        output_duration = probe_duration(output_wav, stop=stop)
        return max(0.0, input_duration - output_duration)
    # Moved into place only once judged: a cut that took too much must not lie
    # there for the repeated step to take over.
    with pending_output(output_wav) as pending:
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(input_wav),
            "-af",
            (
                "silenceremove="
                f"start_periods=1:start_duration={min_duration_sec}:start_threshold={threshold_db}dB:start_mode=all"
            ),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(pending),
        ]
        run_ffmpeg(cmd, log_path, stop=stop)
        output_duration = probe_duration(pending, stop=stop)
        trimmed = max(0.0, input_duration - output_duration)
        if output_duration <= 0.0 or trimmed > max_trim_seconds:
            shutil.copy2(input_wav, pending)
            trimmed = 0.0
    return trimmed


def detect_silence_points(
    audio_wav: Path, log_path: Path, search_window: int, *, stop: threading.Event | None = None,
) -> list[float]:
    cmd = [
        "ffmpeg",
        "-i",
        str(audio_wav),
        "-af",
        "silencedetect=noise=-30dB:d=1.0",
        "-f",
        "null",
        "-",
    ]
    proc = run_child(cmd, stop=stop)
    with log_path.open("a", encoding="utf-8") as logf:
        if proc.stderr:
            logf.write(proc.stderr + "\n")
    silence_points: list[float] = []
    pattern = re.compile(r"silence_end:\s*(\d+(?:\.\d+)?)")
    for line in (proc.stderr or "").splitlines():
        match = pattern.search(line)
        if match:
            point = float(match.group(1))
            silence_points.append(point)
    # Keep only points that can be useful for adjustment around target windows.
    deduped: list[float] = []
    for point in silence_points:
        if not deduped or abs(point - deduped[-1]) > max(search_window / 10.0, 1.0):
            deduped.append(point)
    return deduped


def build_segments(
    *,
    duration_sec: float,
    target_seconds: int,
    search_window_seconds: int,
    overlap_seconds: int,
    silence_points: list[float],
) -> list[tuple[float, float]]:
    if duration_sec <= 0:
        return []
    boundaries = [0.0]
    cursor = float(target_seconds)
    while cursor < duration_sec:
        lower = max(0.0, cursor - search_window_seconds)
        upper = min(duration_sec, cursor + search_window_seconds)
        candidates = [p for p in silence_points if lower <= p <= upper]
        chosen = min(candidates, key=lambda p: abs(p - cursor)) if candidates else cursor
        if chosen - boundaries[-1] < 45:
            chosen = min(duration_sec, boundaries[-1] + target_seconds)
        boundaries.append(chosen)
        cursor = chosen + target_seconds
    boundaries.append(duration_sec)

    segments: list[tuple[float, float]] = []
    for idx in range(len(boundaries) - 1):
        start = boundaries[idx]
        end = boundaries[idx + 1]
        ext_start = max(0.0, start - (overlap_seconds if idx > 0 else 0))
        ext_end = min(duration_sec, end + (overlap_seconds if idx < len(boundaries) - 2 else 0))
        segments.append((ext_start, ext_end))
    return segments


def export_segments(
    audio_wav: Path,
    segments: list[tuple[float, float]],
    segment_dir: Path,
    log_path: Path,
    progress_cb: Callable[[int, int], None] | None = None,
    *,
    stop: threading.Event | None = None,
) -> list[SegmentSpec]:
    segment_dir.mkdir(parents=True, exist_ok=True)
    specs: list[SegmentSpec] = []
    total = len(segments)
    for idx, (start, end) in enumerate(segments, start=1):
        segment_file = segment_dir / f"{idx:04d}.wav"
        if not segment_file.exists():
            with pending_output(segment_file) as pending:
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(audio_wav),
                    "-ss",
                    str(start),
                    "-to",
                    str(end),
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    str(pending),
                ]
                run_ffmpeg(cmd, log_path, stop=stop)
        specs.append(
            SegmentSpec(
                segment_index=idx,
                start=start,
                end=end,
                file=str(segment_file.name),
            )
        )
        if progress_cb is not None:
            progress_cb(idx, total)
    return specs


def _write_concat_list(inputs: list[Path], list_path: Path) -> None:
    """ffmpeg's concat demuxer input list. Single quotes are escaped per its
    own quoting rules, so a filename containing one cannot break the list."""
    lines = []
    for item in inputs:
        escaped = str(item.resolve()).replace("'", r"'\''")
        lines.append(f"file '{escaped}'")
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# The three joins below write `output` directly: their caller gives them a name
# in its work directory and moves the file into place itself.


@dataclass(frozen=True)
class PartPlace:
    """Where one part lies in the joined video."""

    # From the part's start there to the part's own zero: what a trimmed clip
    # hides comes first, since pictures cannot be cut without re-encoding.
    lead_sec: float
    # To the start of the next part.
    length_sec: float


def _place_sound(
    source: Path, place: PartPlace, target: Path, log_path: Path,
    *, stop: threading.Event | None = None,
) -> None:
    """Give a part's sound the start and the length the part has in the video."""
    lead = max(0, round(place.lead_sec * 1000))
    with pending_output(target) as pending:
        run_ffmpeg(
            ["ffmpeg", "-y", "-i", str(source),
             "-af", f"adelay={lead}:all=1,apad=whole_dur={place.length_sec:.6f}",
             "-t", f"{place.length_sec:.6f}", "-c:a", "pcm_s16le", str(pending)],
            log_path, stop=stop,
        )


def concat_to_audio_16k_mono(
    inputs: list[Path], output_wav: Path, log_path: Path, work_dir: Path,
    *, places: list[PartPlace] | None = None, stop: threading.Event | None = None,
) -> list[float]:
    """Normalise each input to 16 kHz mono PCM, then join in the given order.

    `places`, from `concat_video_stream_copy`, puts each part's sound where the
    part is in the joined video, so that the transcript follows the player.

    Returns each input's duration, in the same order, so the caller can record
    file-boundary offsets. Normalising first is what makes heterogeneous
    sources safe to concatenate: verified, mp3 44.1k stereo + wav 48k mono +
    ogg 22k stereo of 2+3+1s produce exactly 6.000s (vts-vm0).
    """
    if not inputs:
        raise RuntimeError("No input files to concatenate")

    work_dir.mkdir(parents=True, exist_ok=True)
    normalized: list[Path] = []
    durations: list[float] = []
    for index, item in enumerate(inputs):
        target = work_dir / f"norm_{index:03d}.wav"
        if not target.exists():
            extract_audio_16k_mono(item, target, log_path, stop=stop)
        # An unknown length is no reason to cut the sound to nothing.
        if places is not None and places[index].length_sec > 0:
            placed = work_dir / f"placed_{index:03d}.wav"
            if not placed.exists():
                _place_sound(target, places[index], placed, log_path, stop=stop)
            target = placed
        normalized.append(target)
        durations.append(probe_duration(target, stop=stop))

    if len(normalized) == 1:
        shutil.copyfile(normalized[0], output_wav)
        return durations

    list_path = work_dir / "concat_audio.txt"
    _write_concat_list(normalized, list_path)
    run_ffmpeg(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
         "-c", "copy", str(output_wav)],
        log_path, stop=stop,
    )
    return durations


def concat_video_stream_copy(
    inputs: list[Path], output: Path, log_path: Path, work_dir: Path,
    *, stop: threading.Event | None = None,
) -> list[PartPlace]:
    """Join video parts without re-encoding, and say where each one lies.

    Callers MUST have verified parameter compatibility first
    (vts.services.upload_set.verify_probes): stream-copying mismatched inputs
    silently produces a wrong-duration file, and for differing audio sample
    rates ffmpeg does not even report an error (vts-vm0).
    """
    if not inputs:
        raise RuntimeError("No input files to concatenate")

    work_dir.mkdir(parents=True, exist_ok=True)
    layouts = [_picture_and_sound(item, stop=stop) for item in inputs]
    chosen = [layout.streams for layout in layouts]
    if len(inputs) == 1:
        _copy_picture_and_sound(inputs[0], layouts[0], output, log_path, stop=stop)
        return [_place_of_copy(inputs[0], layouts[0], output, stop=stop)]

    lengths = [probe_duration(item, stop=stop) for item in inputs]
    if (
        len(set(layouts)) > 1
        or layouts[0].lacks_pts
        # A recording written live, or cut off, does not say how long it is.
        or min(lengths) <= 0
        or any(_hides_a_start(item, layout, stop=stop) for item, layout in zip(inputs, layouts))
    ):
        # The join takes a stream by its number in every part and reads every
        # part's timestamps in the first one's time base: mp4 and mkv together
        # gave 3 or 265 seconds for 6 (vts-mu9k). So parts that differ in
        # either are first copied, these two streams alone, into one format.
        # So are clips trimmed on a phone, whose hidden start would otherwise
        # lie over the end of the part before it (vts-ine0).
        alike = []
        places = []
        for index, (item, layout) in enumerate(zip(inputs, layouts)):
            part = work_dir / f"video_part_{index:03d}.mkv"
            _copy_picture_and_sound(item, layout, part, log_path, stop=stop)
            alike.append(part)
            places.append(_place_of_copy(item, layout, part, stop=stop))
        inputs = alike
        chosen = [tuple(range(len(streams))) for streams in chosen]
    else:
        # The join starts a part where the length of the one before it ends.
        places = [PartPlace(0.0, length) for length in lengths]

    list_path = work_dir / "concat_video.txt"
    _write_concat_list(inputs, list_path)
    run_ffmpeg(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
         *_map(chosen[0]), "-c", "copy", str(output)],
        log_path, stop=stop,
    )
    return places


def _first_pts(path: Path, stream: int, *, stop: threading.Event | None = None) -> float | None:
    """Presentation time of the stream's first packet, hidden or not."""
    proc = run_child(
        ["ffprobe", "-v", "error", "-select_streams", str(stream), "-read_intervals", "%+#1",
         "-show_entries", "packet=pts_time", "-of", "json", str(path)], stop=stop,
    )
    packets = json.loads(proc.stdout or "{}").get("packets", []) or []
    try:
        return float(packets[0]["pts_time"])
    except (IndexError, KeyError, ValueError):
        return None


def _hides_a_start(
    path: Path, layout: _Layout, *, stop: threading.Event | None = None,
) -> bool:
    """Whether the file holds pictures from before its own zero."""
    pts = _first_pts(path, layout.streams[0], stop=stop)
    return pts is not None and pts < 0


def _place_of_copy(
    source: Path, layout: _Layout, copy: Path, *, stop: threading.Event | None = None,
) -> PartPlace:
    """Judged by one picture, the first, and its time in both files."""
    before = _first_pts(source, layout.streams[0], stop=stop)
    after = _first_pts(copy, 0, stop=stop)
    lead = after - before if before is not None and after is not None else 0.0
    return PartPlace(max(0.0, lead), probe_duration(copy, stop=stop))


@dataclass(frozen=True)
class _Layout:
    """What has to be the same in all parts of a join."""

    streams: tuple[int, ...]
    time_bases: tuple[str, ...]
    # AVI stores no presentation times, and mkv takes no packet without one.
    lacks_pts: bool
    video_codec: str | None


def _copy_picture_and_sound(
    source: Path, layout: _Layout, target: Path, log_path: Path,
    *, stop: threading.Event | None = None,
) -> None:
    read, write = [], []
    if layout.lacks_pts:
        read = ["-fflags", "+genpts"]
        if layout.video_codec in ("h264", "hevc"):
            # genpts alone shows the B-frames of these in the wrong order.
            write = ["-bsf:v", "dts2pts"]
    elif len(layout.streams) > 1 and _hides_a_start(source, layout, stop=stop):
        # The hidden pictures have to come along, the next ones are built on
        # them. The hidden sound does not: the user cut it away.
        write = ["-bsf:a", "noise=drop=lt(pts\\,0)"]
    run_ffmpeg(
        ["ffmpeg", "-y", *read, "-i", str(source), *_map(layout.streams),
         "-c", "copy", *write, str(target)],
        log_path, stop=stop,
    )


def _picture_and_sound(path: Path, *, stop: threading.Event | None = None) -> _Layout:
    """The first video stream that is not cover art and, if there is one, the
    first audio stream.

    Judged on the file itself: a joined input no longer says which stream is
    cover art, and left to choose, ffmpeg takes the larger picture.
    """
    proc = run_child(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=format_name:stream=index,codec_type,codec_name,time_base:stream_disposition=attached_pic",
         "-of", "json", str(path)],
        stop=stop,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path.name}")
    payload = json.loads(proc.stdout or "{}")
    first: dict = {}
    for stream in real_streams(payload.get("streams", []) or []):
        first.setdefault(stream.get("codec_type"), stream)
    if "video" not in first:
        raise RuntimeError(f"{path.name} has no video stream")
    kept = [first[kind] for kind in ("video", "audio") if kind in first]
    return _Layout(
        streams=tuple(int(stream["index"]) for stream in kept),
        time_bases=tuple(str(stream.get("time_base")) for stream in kept),
        lacks_pts=(payload.get("format") or {}).get("format_name") == "avi",
        video_codec=first["video"].get("codec_name"),
    )


def _map(streams: tuple[int, ...]) -> list[str]:
    return [arg for index in streams for arg in ("-map", f"0:{index}")]


def concat_audio_stream_copy(
    inputs: list[Path], output: Path, log_path: Path, work_dir: Path,
    *, stop: threading.Event | None = None,
) -> None:
    """Join audio parts without re-encoding, preserving the original quality.

    The transcription pipeline needs 16 kHz mono, but that is not what the user
    uploaded and not what they should have to listen to. When the parts share a
    codec this joins them as-is, so the player serves the original encoding
    (vts-08q).

    Checked here rather than by a caller — unlike `concat_video_stream_copy`,
    whose compatibility gate runs at finalize — because ffmpeg reports none of
    it. Measured on real files:

      - DIFFERENT codecs (opus + mp3): 1181 seconds of output for 4 seconds of
        input.
      - same codec, differing sample rate or channels: the parts after the
        first play in the first one's rate, some 9% off in length and pitch
        with m4a, wav and vorbis. Only mp3 and opus describe themselves in
        every packet and come out right.
      - same codec in different containers (m4a + aac): the timestamps of the
        parts are read in the first one's time base.
      - flac: the joined header keeps the first part's length, and a part in
        another rate is not played at all. So flac is encoded anew, which
        loses nothing when the parts are alike; otherwise the first one sets
        rate, channels and depth (vts-oyww).

    Callers are expected to catch ValueError and fall back to the normalised
    16 kHz mono concat — a mismatch is a quality question for audio, never a
    reason to reject the upload.
    """
    if not inputs:
        raise RuntimeError("No input files to concatenate")

    first, *others = [(item, probe_media(item, stop=stop)) for item in inputs]
    codec = first[1].audio_codec
    for item, probe in others:
        if probe.audio_codec != codec:
            raise ValueError(
                f"{item.name} is {probe.audio_codec}, but {first[0].name} is {codec}. "
                "Audio parts must share a codec to be joined without re-encoding."
            )
        if codec == "flac":
            continue
        if codec not in ("mp3", "opus") and probe.audio_signature() != first[1].audio_signature():
            raise ValueError(
                f"{item.name} is {probe.sample_rate} Hz {probe.channels}ch, but "
                f"{first[0].name} is {first[1].sample_rate} Hz {first[1].channels}ch. "
                f"{codec} parts must share both to be joined without re-encoding."
            )
        if probe.audio_time_base != first[1].audio_time_base and codec != "mp3":
            raise ValueError(
                f"{item.name} counts time in {probe.audio_time_base}, but {first[0].name} "
                f"in {first[1].audio_time_base}. Audio parts must share it to be joined "
                "without re-encoding."
            )

    work_dir.mkdir(parents=True, exist_ok=True)
    if len(inputs) == 1:
        shutil.copyfile(inputs[0], output)
        return

    if codec == "flac":
        sounds = "".join(f"[{index}:a:0]" for index in range(len(inputs)))
        run_ffmpeg(
            ["ffmpeg", "-y", *(arg for item in inputs for arg in ("-i", str(item))),
             "-filter_complex", f"{sounds}concat=n={len(inputs)}:v=0:a=1[joined]",
             "-map", "[joined]", "-c:a", "flac", str(output)],
            log_path, stop=stop,
        )
        return

    list_path = work_dir / "concat_audio_copy.txt"
    _write_concat_list(inputs, list_path)
    # The first audio stream only: the parts' cover art would be copied along,
    # and not every container takes it (.m4a refuses a PNG).
    run_ffmpeg(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
         "-map", "0:a:0", "-c", "copy", str(output)],
        log_path, stop=stop,
    )
