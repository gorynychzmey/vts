from __future__ import annotations

import glob
import json
import logging
import queue
import re
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from vts.core.failures import classify_failure_code
from vts.services.child_process import STOP_POLL_S, ProcessStopped, kill_child, run_child
from vts.services.media import real_streams
from vts.services.storage import pending_output


ProgressCallback = Callable[[str, dict[str, Any]], None]
PhaseCallback = Callable[[str, str], None]
# The dict yt-dlp hands its progress hooks; now rebuilt from the child process.
ProgressHook = Callable[[dict[str, Any]], None]
# How long the download child has to exit once it has closed its output.
_CHILD_EXIT_TIMEOUT = 10.0
# And its pipes to reach their end once it is gone.
_READER_EXIT_TIMEOUT = 2.0
# How many trailing stderr lines to keep for the failure message. Bounded
# because ffmpeg can write megabytes there on a long HLS download (vts-u9ap),
# and only the tail ever reaches a human.
_STDERR_TAIL_LINES = 200
# Left in a media directory whose source turned out to have no video, so that a
# later run does not take the missing video.mkv for an unfinished download and
# fetch the link again.
NO_VIDEO_MARKER = "source.no-video"
# The audio-only file one YouTube client delivered, while others are asked for
# the video.
_AUDIO_KEPT_PREFIX = "audio-only."
# "default" is yt-dlp's own client set, which each release adjusts to what
# YouTube currently serves; it goes first. The named clients after it are
# fallbacks seen to return formats when the default set did not (vts-fv6c).
YOUTUBE_CLIENT_FALLBACK_ORDER = ("default", "android_vr", "web_embedded", "mweb", "tv", "web")
_PERCENT_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*%")


class _YdlLogger:
    def __init__(self, logger: logging.Logger) -> None:
        self.logger = logger

    def debug(self, msg: str) -> None:
        self.logger.info("yt-dlp %s", msg)

    def info(self, msg: str) -> None:
        self.logger.info("yt-dlp %s", msg)

    def warning(self, msg: str) -> None:
        self.logger.warning("yt-dlp %s", msg)

    def error(self, msg: str) -> None:
        self.logger.error("yt-dlp %s", msg)


def _extract_download_progress(data: dict[str, Any]) -> tuple[float, int | float, int | float]:
    total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
    downloaded = data.get("downloaded_bytes") or 0
    if total:
        progress = float(downloaded) / float(total)
        return max(0.0, min(1.0, progress)), downloaded, total

    percent_raw = data.get("_percent_str")
    if isinstance(percent_raw, str):
        match = _PERCENT_RE.search(percent_raw)
        if match:
            try:
                progress = float(match.group(1)) / 100.0
                return max(0.0, min(1.0, progress)), downloaded, total
            except ValueError:
                pass
    return 0.0, downloaded, total


def _run_download(
    *,
    url: str,
    outtmpl: str,
    ydl_opts: dict[str, Any],
    phase: str,
    progress_cb: ProgressCallback,
    logger: logging.Logger,
    stop: threading.Event | None = None,
) -> None:
    def hook(data: dict[str, Any]) -> None:
        status = data.get("status", "")
        info_dict = data.get("info_dict") if isinstance(data.get("info_dict"), dict) else {}
        media_title = str(info_dict.get("title", "")).strip() if info_dict else ""
        raw_filename = data.get("filename") or info_dict.get("_filename")
        media_filename = Path(raw_filename).name if isinstance(raw_filename, str) and raw_filename.strip() else ""
        meta = {}
        if media_title:
            meta["media_title"] = media_title
        if media_filename:
            meta["media_filename"] = media_filename
        if status == "finished":
            progress_cb(phase, {"phase": phase, "progress": 1.0, **meta})
            return
        if status != "downloading":
            return
        progress, downloaded, total = _extract_download_progress(data)
        progress_cb(
            phase,
            {
                "phase": phase,
                "progress": progress,
                "downloaded_bytes": downloaded,
                "total_bytes": total,
                **meta,
            },
        )

    _run_download_subprocess(
        url=url,
        outtmpl=outtmpl,
        ydl_opts=ydl_opts,
        phase=phase,
        hook=hook,
        logger=logger,
        stop=stop,
    )


def _run_download_subprocess(
    *,
    url: str,
    outtmpl: str,
    ydl_opts: dict[str, Any],
    phase: str,
    hook: ProgressHook,
    logger: logging.Logger,
    stop: threading.Event | None = None,
) -> None:
    """Run yt-dlp in a child process, replaying its progress and logs here.

    Isolating the download (vts-xkx4) needs an egress rule, and the kernel can
    only name a process — not the asyncio.to_thread thread this used to be.
    The child is otherwise ordinary: same options, same progress hook, same
    exception text, so _run_download_with_client_resolution above keeps
    classifying failures exactly as before.

    Setting `stop` kills this child (and an ffmpeg it started), whether or not
    it is saying anything, and raises ProcessStopped (vts-efd0).
    """
    stop = stop or threading.Event()
    if stop.is_set():
        raise ProcessStopped("yt-dlp")
    request = json.dumps(
        {
            "url": url,
            "outtmpl": outtmpl,
            # cookiesfrombrowser arrives as a tuple; JSON makes it a list, and
            # yt-dlp accepts either.
            "ydl_opts": ydl_opts,
            "phase": phase,
        }
    )
    command = [sys.executable, "-m", "vts.services.ytdlp_runner"]
    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        # The ffmpeg that yt-dlp starts prints tags in any encoding.
        encoding="utf-8",
        errors="replace",
        # A group of its own, so that the ffmpeg yt-dlp starts dies with it.
        start_new_session=True,
    )
    assert proc.stdin is not None and proc.stdout is not None
    stdout_stream = proc.stdout

    # stdout too is read on a thread of its own: a stalled download says
    # nothing, and a thread blocked in reading could not notice `stop`.
    # None ends the queue.
    lines: queue.SimpleQueue[str | None] = queue.SimpleQueue()

    def _read_stdout() -> None:
        try:
            for out_line in stdout_stream:
                lines.put(out_line)
        except (ValueError, OSError):
            # Closed from under us while the child was being killed.
            pass
        finally:
            lines.put(None)

    stdout_reader = threading.Thread(target=_read_stdout, name="ytdlp-stdout", daemon=True)
    stdout_reader.start()

    # Drain stderr on its own thread rather than after the stdout loop (vts-u9ap).
    # stderr is a ~64KB pipe. yt-dlp's own logger is captured into the stdout
    # protocol, so the normal case is quiet — but on HLS/DASH/live sources
    # yt-dlp shells out to ffmpeg, which inherits fd 2 and reports progress
    # there, outside that logger. Once the pipe fills the child blocks in
    # write(), so it never closes stdout and the read loop below waits forever.
    # Only the tail is kept: it exists for the error message, and an ffmpeg-
    # chatty download would otherwise buffer megabytes to no purpose.
    stderr_tail_lines: deque[str] = deque(maxlen=_STDERR_TAIL_LINES)
    stderr_reader: threading.Thread | None = None
    if proc.stderr is not None:
        stderr_stream = proc.stderr

        def _drain_stderr() -> None:
            try:
                for err_line in stderr_stream:
                    stderr_tail_lines.append(err_line)
            except (ValueError, OSError):
                # Closed from under us while the child was being killed.
                pass

        stderr_reader = threading.Thread(
            target=_drain_stderr, name="ytdlp-stderr", daemon=True
        )
        stderr_reader.start()

    failure: str | None = None
    try:
        proc.stdin.write(request)
        proc.stdin.close()
        # Read as it arrives rather than communicate(): progress must reach SSE
        # while the download runs, not after it ends.
        while True:
            if stop.is_set():
                raise ProcessStopped("yt-dlp")
            try:
                received = lines.get(timeout=STOP_POLL_S)
            except queue.Empty:
                continue
            if received is None:
                break
            line = received.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                logger.warning("yt-dlp runner emitted non-JSON line: %s", line[:200])
                continue
            kind = message.get("t")
            if kind == "progress":
                hook(_rehydrate_progress(message.get("payload") or {}))
            elif kind == "log":
                _log_from_child(logger, message)
            elif kind == "error":
                failure = str(message.get("message") or "yt-dlp failed")
        # The child has closed stdout, so this ends promptly.
        deadline = time.monotonic() + _CHILD_EXIT_TIMEOUT
        while proc.poll() is None:
            if stop.is_set():
                raise ProcessStopped("yt-dlp")
            if time.monotonic() > deadline:
                logger.warning("yt-dlp runner did not exit after stdout closed; killing")
                kill_child(proc)
                break
            try:
                proc.wait(timeout=STOP_POLL_S)
            except subprocess.TimeoutExpired:
                continue
    except BaseException:
        # `stop`, or a callback that raised, or the parent dying mid-read.
        kill_child(proc)
        raise
    finally:
        # The child has exited by now, so its end of the pipes is closed and
        # the readers are at EOF; the timeout is only a backstop so a wedged
        # reader cannot pin the worker thread. Such a pipe is left open:
        # closing it would wait for the reader.
        for reader, stream in ((stdout_reader, stdout_stream), (stderr_reader, proc.stderr)):
            if reader is None or stream is None:
                continue
            reader.join(timeout=_READER_EXIT_TIMEOUT)
            if not reader.is_alive():
                stream.close()
        stderr_tail = "".join(stderr_tail_lines).strip()

    if failure is not None:
        # Re-raised as a plain RuntimeError carrying the child's message: the
        # caller only ever reads str(exc), via classify_failure_code().
        raise RuntimeError(failure)
    if proc.returncode != 0:
        detail = stderr_tail[-500:] if stderr_tail else f"exit code {proc.returncode}"
        raise RuntimeError(f"yt-dlp runner failed: {detail}")


def _rehydrate_progress(payload: dict[str, Any]) -> dict[str, Any]:
    """Rebuild the shape yt-dlp's own progress hook would have passed.

    The child cannot ship info_dict wholesale (it holds arbitrary objects), so
    it sends the handful of fields the hook actually reads and they are put
    back into place here — keeping _extract_download_progress and the title
    capture working on the structure they already expect.
    """
    info_dict = {}
    if payload.get("info_title"):
        info_dict["title"] = payload["info_title"]
    if payload.get("info_filename"):
        info_dict["_filename"] = payload["info_filename"]
    return {
        "status": payload.get("status", ""),
        "downloaded_bytes": payload.get("downloaded_bytes"),
        "total_bytes": payload.get("total_bytes"),
        "total_bytes_estimate": payload.get("total_bytes_estimate"),
        "_percent_str": payload.get("_percent_str"),
        "filename": payload.get("filename"),
        "info_dict": info_dict,
    }


def _log_from_child(logger: logging.Logger, message: dict[str, Any]) -> None:
    text = str(message.get("msg") or "")
    level = message.get("level")
    if level == "error":
        logger.error("yt-dlp %s", text)
    elif level == "warning":
        logger.warning("yt-dlp %s", text)
    else:
        logger.info("yt-dlp %s", text)


def _is_youtube_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if host == "youtu.be":
        return True
    return (
        host == "youtube.com"
        or host.endswith(".youtube.com")
        or host == "youtube-nocookie.com"
        or host.endswith(".youtube-nocookie.com")
    )


def _build_youtube_client_candidates(
    *,
    preferred_client: str | None,
    configured_client: str | None,
) -> list[str]:
    if configured_client and configured_client.strip():
        return [configured_client.strip()]
    candidates: list[str] = []
    if preferred_client and preferred_client.strip():
        candidates.append(preferred_client.strip())
    for candidate in YOUTUBE_CLIENT_FALLBACK_ORDER:
        if candidate not in candidates:
            candidates.append(candidate)
    return candidates


def _with_youtube_player_client(ydl_opts: dict[str, Any], player_client: str | None) -> dict[str, Any]:
    if not player_client:
        return dict(ydl_opts)
    options = dict(ydl_opts)
    extractor_args = dict(options.get("extractor_args") or {})
    youtube_args = dict(extractor_args.get("youtube") or {})
    youtube_args["player_client"] = [player_client]
    extractor_args["youtube"] = youtube_args
    options["extractor_args"] = extractor_args
    return options


def _run_download_with_client_resolution(
    *,
    url: str,
    outtmpl: str,
    ydl_opts: dict[str, Any],
    phase: str,
    progress_cb: ProgressCallback,
    logger: logging.Logger,
    preferred_youtube_client: str | None,
    configured_youtube_client: str | None,
    stop: threading.Event | None = None,
) -> str | None:
    if not _is_youtube_url(url):
        _discard_partials(outtmpl)
        _run_download(
            url=url,
            outtmpl=outtmpl,
            ydl_opts=ydl_opts,
            phase=phase,
            progress_cb=progress_cb,
            logger=logger,
            stop=stop,
        )
        return None

    candidates = _build_youtube_client_candidates(
        preferred_client=preferred_youtube_client,
        configured_client=configured_youtube_client,
    )
    last_error: Exception | None = None
    for index, candidate in enumerate(candidates, start=1):
        options = _with_youtube_player_client(ydl_opts, candidate)
        logger.info("yt-dlp youtube player client attempt %s/%s: %s", index, len(candidates), candidate)
        _discard_partials(outtmpl)
        try:
            _run_download(
                url=url,
                outtmpl=outtmpl,
                ydl_opts=options,
                phase=phase,
                progress_cb=progress_cb,
                logger=logger,
                stop=stop,
            )
            return candidate
        except ProcessStopped:
            # Not a failure of this client: there is nothing to try next.
            raise
        except Exception as exc:
            last_error = exc
            failure_code = classify_failure_code(str(exc))
            if failure_code == "download_live_not_started":
                logger.warning("yt-dlp non-retriable youtube error (%s): %s", failure_code, exc)
                raise
            if index >= len(candidates):
                raise
            logger.warning("yt-dlp youtube player client %s failed: %s", candidate, exc)
            logger.info("yt-dlp retrying with next youtube player client")

    if last_error:
        raise last_error
    return None


def _build_ytdlp_base_opts(
    *,
    ytdlp_cookies_file: Path | None,
    ytdlp_cookies_from_browser: list[str],
    ytdlp_youtube_po_token: str | None,
    ytdlp_verbose: bool,
) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "noplaylist": True,
        "quiet": not ytdlp_verbose,
        "verbose": ytdlp_verbose,
        # yt-dlp's default skips a fragment it cannot fetch and reports
        # success: the recording would be transcribed with silent holes. An
        # unavailable fragment fails the attempt instead (the next player
        # client is tried, then the step fails).
        "skip_unavailable_fragments": False,
    }
    if ytdlp_cookies_file:
        opts["cookiefile"] = str(ytdlp_cookies_file)
    browser_spec = tuple(item.strip() for item in ytdlp_cookies_from_browser if item.strip())
    if browser_spec:
        opts["cookiesfrombrowser"] = browser_spec
    youtube_args: dict[str, list[str]] = {}
    if ytdlp_youtube_po_token and ytdlp_youtube_po_token.strip():
        youtube_args["po_token"] = [ytdlp_youtube_po_token.strip()]
    if youtube_args:
        opts["extractor_args"] = {"youtube": youtube_args}
    return opts


def _run_process(
    command: list[str], logger: logging.Logger, *, stop: threading.Event | None = None,
) -> None:
    proc = run_child(command, stop=stop)
    if proc.stdout:
        for line in proc.stdout.splitlines():
            if line.strip():
                logger.info("ffmpeg %s", line)
    if proc.stderr:
        for line in proc.stderr.splitlines():
            if line.strip():
                logger.info("ffmpeg %s", line)
    if proc.returncode != 0:
        raise RuntimeError(f"Process failed ({proc.returncode}): {' '.join(command)}")


def _is_partial_download(path: Path) -> bool:
    """A file yt-dlp is still writing, or left behind when it was killed:
    `<name>.part`, `<name>.ytdl` (its resume state), the fragments of a
    segmented download (`<name>.part-Frag<N>`) and the copy its ffmpeg repairs
    a finished file into (`<name>.temp.<ext>`, which then replaces the file)."""
    return (
        path.name.endswith((".part", ".ytdl"))
        or ".part-Frag" in path.name
        or path.suffixes[-2:-1] == [".temp"]
    )


def _discard_partials(outtmpl: str) -> None:
    """Remove what an earlier attempt left of the download `outtmpl` names:
    `.part`, `.ytdl`, `.temp` and fragment files, never a finished file.

    Called before every attempt, so each one starts clean. Another player
    client serves another stream (another format, other fragment URLs): a
    `.part` or `.ytdl` of the first would be continued with bytes of the
    second. And a state left by a run that skipped a fragment (older versions
    did) would resume past the hole instead of re-fetching it. The price is
    that a restarted step downloads the stream again from its start."""
    template = Path(outtmpl)
    stem = template.name.split(".%(ext)s")[0]
    if not template.parent.is_dir():
        return
    for path in template.parent.glob(f"{glob.escape(stem)}.*"):
        if _is_partial_download(path):
            path.unlink(missing_ok=True)


def _find_single(media_dir: Path, pattern: str) -> Path:
    """The downloaded file matching `pattern`. A partial file left by a killed
    yt-dlp is not one: a resumed run that got another container (webm, then
    mp4) would otherwise merge the stale, truncated one."""
    matches = sorted(p for p in media_dir.glob(pattern) if not _is_partial_download(p))
    if not matches:
        raise RuntimeError(f"Expected file matching {pattern}")
    return matches[-1]


def _probe_audio_codec(path: Path, *, stop: threading.Event | None = None) -> str:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=codec_name",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    proc = run_child(cmd, stop=stop)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}")
    codec = proc.stdout.strip().splitlines()
    if not codec:
        raise RuntimeError(f"Unable to detect audio codec for {path}")
    return codec[0].strip().lower()


def _codec_extension(codec: str) -> str:
    mapping = {
        "aac": "m4a",
        "opus": "opus",
        "vorbis": "ogg",
        "flac": "flac",
        "alac": "m4a",
        "mp3": "mp3",
    }
    # Matroska takes any codec; browsers support it less widely, so it is only
    # for what has no container above.
    return mapping.get(codec, "mka")


def _stream_kinds(path: Path, *, stop: threading.Event | None = None) -> set[str]:
    """The kinds of stream in `path`: "video", "audio". Cover art is neither
    (`real_streams`)."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type:stream_disposition=attached_pic",
        "-of",
        "json",
        str(path),
    ]
    proc = run_child(cmd, stop=stop)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path}")
    return {s.get("codec_type") for s in real_streams(json.loads(proc.stdout).get("streams", []))}


def _extract_original_audio(
    source: Path, media_dir: Path, logger: logging.Logger, *, stop: threading.Event | None,
) -> Path:
    """`source`'s first audio stream, copied into `audio.original.<ext>`, which
    replaces what an earlier download left under another extension."""
    codec = _probe_audio_codec(source, stop=stop)
    audio_original = media_dir / f"audio.original.{_codec_extension(codec)}"
    logger.info("extracting original audio stream with copy codec -> %s", audio_original.name)
    with pending_output(audio_original) as pending:
        _run_process(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(source),
                "-vn",
                "-map",
                "0:a:0",
                "-c",
                "copy",
                str(pending),
            ],
            logger,
            stop=stop,
        )
    for other in media_dir.glob("audio.original.*"):
        if other != audio_original:
            other.unlink(missing_ok=True)
    return audio_original


def _require_sound(path: Path, *, stop: threading.Event | None = None) -> None:
    if "audio" not in _stream_kinds(path, stop=stop):
        raise RuntimeError("The source has no sound: there is nothing to transcribe")


def _ask_other_clients_for_video(
    *,
    video_source: Path,
    outtmpl: str,
    asked: str,
    url: str,
    ydl_opts: dict[str, Any],
    progress_cb: ProgressCallback,
    logger: logging.Logger,
    preferred_youtube_client: str | None,
    configured_youtube_client: str | None,
    stop: threading.Event | None,
) -> tuple[Path, str]:
    """`video_source`, which client `asked` delivered, holds no video. A
    YouTube client may serve audio formats only for a video that others serve
    whole, so those after it are asked too. Returns the file to go on with and
    its client: `video_source` itself when none of them has video."""
    candidates = _build_youtube_client_candidates(
        preferred_client=preferred_youtube_client,
        configured_client=configured_youtube_client,
    )
    kept = video_source.with_name(_AUDIO_KEPT_PREFIX + video_source.name)
    video_source.replace(kept)
    for candidate in candidates[candidates.index(asked) + 1:]:
        logger.info("no video from youtube player client %s: trying %s", asked, candidate)
        try:
            _run_download_with_client_resolution(
                url=url,
                outtmpl=outtmpl,
                # Not a second copy of the audio: without video this fails
                # before it downloads anything.
                ydl_opts={**ydl_opts, "format": "bestvideo/best[vcodec!=none]"},
                phase="video",
                progress_cb=progress_cb,
                logger=logger,
                preferred_youtube_client=None,
                configured_youtube_client=candidate,
                stop=stop,
            )
            found = _find_single(video_source.parent, "video.source.*")
            if "video" in _stream_kinds(found, stop=stop):
                kept.unlink(missing_ok=True)
                return found, candidate
            found.unlink(missing_ok=True)
        except ProcessStopped:
            raise
        except Exception as exc:  # noqa: BLE001 - the audio is there already
            logger.warning("no video from youtube player client %s: %s", candidate, exc)
    _discard_partials(outtmpl)
    kept.replace(video_source)
    return video_source, asked


def download_video_and_audio(
    *,
    source_url: str,
    media_dir: Path,
    progress_cb: ProgressCallback,
    phase_cb: PhaseCallback,
    logger: logging.Logger,
    audio_only: bool = False,
    preferred_youtube_client: str | None = None,
    ytdlp_cookies_file: Path | None = None,
    ytdlp_cookies_from_browser: list[str] | None = None,
    ytdlp_youtube_player_client: str | None = None,
    ytdlp_youtube_po_token: str | None = None,
    ytdlp_verbose: bool = False,
    stop: threading.Event | None = None,
) -> tuple[Path | None, Path, str | None]:
    """Download `source_url` into `media_dir`. Setting `stop` kills the child
    in hand, yt-dlp or ffmpeg, and raises ProcessStopped. It is this call's
    own: other runs' downloads go on (vts-efd0). The sources downloaded so far
    stay (`*.source.*`); `video.mkv` and `audio.original.*`, which mean "done",
    appear only complete.

    A source without video gives what `audio_only` would, plus
    `NO_VIDEO_MARKER`: the returned video path is None."""
    media_dir.mkdir(parents=True, exist_ok=True)
    video_source_out = media_dir / "video.source.%(ext)s"
    audio_source_out = media_dir / "audio.source.%(ext)s"
    video_merged = media_dir / "video.mkv"
    # Left by a run that was stopped while it asked for the video.
    for leftover in media_dir.glob(f"{_AUDIO_KEPT_PREFIX}*"):
        leftover.unlink(missing_ok=True)
    common_ydl_opts = _build_ytdlp_base_opts(
        ytdlp_cookies_file=ytdlp_cookies_file,
        ytdlp_cookies_from_browser=ytdlp_cookies_from_browser or [],
        ytdlp_youtube_po_token=ytdlp_youtube_po_token,
        ytdlp_verbose=ytdlp_verbose,
    )

    if audio_only:
        phase_cb("audio", "running")
        logger.info("downloading audio stream")
        selected_client = _run_download_with_client_resolution(
            url=source_url,
            outtmpl=str(audio_source_out),
            ydl_opts={
                **common_ydl_opts,
                "format": "bestaudio/best",
            },
            phase="audio",
            progress_cb=progress_cb,
            logger=logger,
            preferred_youtube_client=preferred_youtube_client,
            configured_youtube_client=ytdlp_youtube_player_client,
            stop=stop,
        )
        phase_cb("audio", "done")
        audio_source = _find_single(media_dir, "audio.source.*")
        phase_cb("postprocess", "running")
        audio_original = _extract_original_audio(audio_source, media_dir, logger, stop=stop)
        phase_cb("postprocess", "done")
        audio_source.unlink(missing_ok=True)
        return None, audio_original, selected_client

    phase_cb("video", "running")
    logger.info("downloading video stream")
    selected_video_client = _run_download_with_client_resolution(
        url=source_url,
        outtmpl=str(video_source_out),
        ydl_opts={
            **common_ydl_opts,
            "format": "bestvideo/best",
        },
        phase="video",
        progress_cb=progress_cb,
        logger=logger,
        preferred_youtube_client=preferred_youtube_client,
        configured_youtube_client=ytdlp_youtube_player_client,
        stop=stop,
    )

    # "bestvideo/best" takes what there is, so for a source without video this
    # is already its audio: it is not downloaded a second time.
    video_source = _find_single(media_dir, "video.source.*")
    has_video = "video" in _stream_kinds(video_source, stop=stop)
    if not has_video and selected_video_client:
        video_source, selected_video_client = _ask_other_clients_for_video(
            video_source=video_source,
            outtmpl=str(video_source_out),
            asked=selected_video_client,
            url=source_url,
            ydl_opts=common_ydl_opts,
            progress_cb=progress_cb,
            logger=logger,
            preferred_youtube_client=preferred_youtube_client,
            configured_youtube_client=ytdlp_youtube_player_client,
            stop=stop,
        )
        has_video = "video" in _stream_kinds(video_source, stop=stop)
    phase_cb("video", "done")
    if not has_video:
        logger.info("the source has no video: keeping its audio only")
        _require_sound(video_source, stop=stop)
        phase_cb("postprocess", "running")
        audio_original = _extract_original_audio(video_source, media_dir, logger, stop=stop)
        (media_dir / NO_VIDEO_MARKER).touch()
        phase_cb("postprocess", "done")
        video_source.unlink(missing_ok=True)
        return None, audio_original, selected_video_client

    phase_cb("audio", "running")
    logger.info("downloading audio stream")
    selected_audio_client = _run_download_with_client_resolution(
        url=source_url,
        outtmpl=str(audio_source_out),
        ydl_opts={
            **common_ydl_opts,
            "format": "bestaudio/best",
        },
        phase="audio",
        progress_cb=progress_cb,
        logger=logger,
        preferred_youtube_client=selected_video_client or preferred_youtube_client,
        configured_youtube_client=ytdlp_youtube_player_client,
        stop=stop,
    )
    phase_cb("audio", "done")

    audio_source = _find_single(media_dir, "audio.source.*")
    _require_sound(audio_source, stop=stop)

    phase_cb("merge", "running")
    logger.info("merging downloaded streams into %s", video_merged.name)
    with pending_output(video_merged) as pending:
        _run_process(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(video_source),
                "-i",
                str(audio_source),
                "-map",
                # V, not v: never the cover art.
                "0:V:0",
                "-map",
                "1:a:0",
                "-c",
                "copy",
                str(pending),
            ],
            logger,
            stop=stop,
        )
    phase_cb("merge", "done")

    phase_cb("postprocess", "running")
    audio_original = _extract_original_audio(video_merged, media_dir, logger, stop=stop)
    phase_cb("postprocess", "done")

    video_source.unlink(missing_ok=True)
    audio_source.unlink(missing_ok=True)
    selected_client = selected_audio_client or selected_video_client
    return video_merged, audio_original, selected_client
