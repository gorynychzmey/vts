from __future__ import annotations

import asyncio
import os
import shutil
import threading
import time
import uuid
from typing import TYPE_CHECKING, Any

from vts.db.repo import Repo
from vts.services.downloader import download_video_and_audio, kill_active_downloads
from vts.services.media import (
    build_segments,
    concat_audio_stream_copy,
    concat_to_audio_16k_mono,
    concat_video_stream_copy,
    detect_silence_points,
    export_segments,
    extract_audio_16k_mono,
    probe_duration,
    trim_initial_silence,
)
from vts.services.source_timeline import source_offset
from vts.services.storage import task_log_path, write_json
from vts.pipeline.steps.base import Step, StepState, run_in_thread

if TYPE_CHECKING:
    from vts.pipeline.context import PipelineContext


# How often the download's progress callback asks Redis whether the task was
# cancelled. Progress hooks fire far too often to check on every one.
_CANCEL_POLL_INTERVAL_S = 1.0


class DownloadCancelled(Exception):
    """The task was cancelled while its download was still running."""


class _CutStopped(Exception):
    """Raised in the segment cutter's thread once its run was interrupted."""


# Progress callbacks below run on a worker thread (asyncio.to_thread) and hand
# the publish back to the loop. Two footguns live in that handoff, both fixed
# here rather than repeated at each call site (vts-c58):
#
#  1. The event loop holds only WEAK references to tasks, so a bare
#     `asyncio.create_task(...)` with nothing keeping the result alive can be
#     garbage-collected mid-publish. Keeping a strong reference until the task
#     finishes is the documented remedy.
#  2. A `lambda` closing over the callback's arguments captures them by
#     reference. These callbacks fire repeatedly and rapidly, so the next call
#     could rebind the name before the scheduled lambda ran, publishing the
#     wrong payload. Passing the coroutine in as a default argument binds it at
#     schedule time instead.
_background_publishes: set[asyncio.Task] = set()


def _publish_soon(loop: asyncio.AbstractEventLoop, make_coro) -> None:
    """Schedule `make_coro()` on `loop` from a worker thread, safely."""

    def _schedule(make_coro=make_coro) -> None:
        task = asyncio.create_task(make_coro())
        _background_publishes.add(task)
        task.add_done_callback(_background_publishes.discard)

    loop.call_soon_threadsafe(_schedule)


class DownloadStep(Step):
    name = "download"
    lane = "network"

    def _done(self, ctx: "PipelineContext", st: StepState) -> bool:
        audio_only = ctx.task_flag(st.task_options, "audio_only", default=False)
        video_file = st.dirs["media"] / "video.mkv"
        audio_file = next(st.dirs["media"].glob("audio.original.*"), None)
        if audio_only and audio_file:
            return True
        if not audio_only and video_file.exists() and audio_file:
            return True
        return False

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        if self._done(ctx, st):
            return True
        # Media files may have been cleaned up after a completed run.
        # If transcript or audio segments already exist, download is not needed.
        transcript_json = st.dirs["outputs"] / "transcript.json"
        return transcript_json.exists() or any(st.dirs["segments"].glob("*.wav"))

    async def run(self, ctx: "PipelineContext", st: StepState) -> bool:
        audio_only = ctx.task_flag(st.task_options, "audio_only", default=False)
        video_file = st.dirs["media"] / "video.mkv"
        audio_file = next(st.dirs["media"].glob("audio.original.*"), None)
        if audio_only and audio_file:
            return True
        if not audio_only and video_file.exists() and audio_file:
            return True

        source_url = await ctx.task_url(st.task_id)

        # Uploaded file: already in place, skip yt-dlp download entirely.
        if source_url.startswith("file://"):
            audio_file = next(st.dirs["media"].glob("audio.original.*"), None)
            if audio_file:
                st.logger.info("skipping download — using uploaded file: %s", source_url)
                return True
            raise RuntimeError(f"Uploaded file not found in media dir: {st.dirs['media']}")

        user_uuid = uuid.UUID(st.user_id)
        preferred_youtube_client = await ctx.get_user_preferred_ytdlp_client(user_uuid)
        if preferred_youtube_client:
            st.logger.info("using saved yt-dlp youtube client for user: %s", preferred_youtube_client)
        loop = asyncio.get_running_loop()
        captured_title: list[str] = []
        # Set from the loop, read from the download's worker thread. A plain
        # flag is enough: it only ever goes False->True, and a check that is one
        # progress tick late costs nothing.
        cancel_seen = threading.Event()
        # Pause gets its own flag rather than reusing cancel_seen: the two lead
        # to different outcomes for the task (discarded vs resumable), and only
        # the flag tells them apart by the time the exception is caught.
        pause_seen = threading.Event()
        # yt-dlp fires progress hooks many times a second and the publish
        # throttle does not cover this path, so the Redis lookup is rate-limited
        # here instead. A cancel noticed up to a second late is still orders of
        # magnitude better than one noticed when the download ends.
        last_cancel_poll = 0.0

        async def _poll_cancel() -> None:
            if await ctx.bus.is_cancel_requested(st.task_id):
                cancel_seen.set()
            elif await ctx.bus.is_pause_requested(st.task_id):
                pause_seen.set()

        def sync_progress(phase: str, payload: dict[str, Any]) -> None:
            # Cancellation is checked here for the same reason diarization
            # checks it in its own progress callback: the processor only tests
            # between steps, and a download is the other step long enough to be
            # worth interrupting. Killing the child is what actually stops it —
            # asyncio.to_thread abandons only the await, so without this the
            # download runs to completion with nobody left to want the file.
            if cancel_seen.is_set():
                kill_active_downloads(st.logger)
                raise DownloadCancelled
            # A pause must kill the child for the same reason a cancel does.
            # The worker pool's atask.cancel() cannot: yt-dlp runs under
            # asyncio.to_thread, which abandons only the await, so without this
            # the download keeps running — and downloading — for a task nobody
            # is waiting on. Killing it is what actually stops it.
            #
            # Deliberately NOT DownloadCancelled: that exception means the user
            # discarded the task and the processor exits quietly without
            # writing any status, which for a pause would leave the row stuck
            # in `running`. TaskPaused carries the outcome the user asked for,
            # and the partial download is discarded either way — the step has
            # no resume point, so a resumed task re-downloads from scratch.
            if pause_seen.is_set():
                from vts.pipeline.processor import TaskPaused

                kill_active_downloads(st.logger)
                raise TaskPaused()
            # is_cancel_requested is async and this runs off-loop, so the check
            # is one tick behind: ask now, act on the answer next time round.
            nonlocal last_cancel_poll
            now = time.monotonic()
            if now - last_cancel_poll >= _CANCEL_POLL_INTERVAL_S:
                last_cancel_poll = now
                _publish_soon(loop, _poll_cancel)
            if not captured_title:
                title = payload.get("media_title")
                if title and isinstance(title, str):
                    captured_title.append(title.strip())
            merged_data = {"phase": phase, **payload}
            _publish_soon(
                loop,
                lambda data=merged_data: ctx.bus.publish_event(
                    user_id=st.user_id,
                    task_id=str(st.task_id),
                    event="media_progress",
                    data=data,
                    throttle_key="media_progress",
                ),
            )

        def sync_phase(phase: str, status: str) -> None:
            _publish_soon(
                loop,
                lambda phase=phase, status=status: ctx.bus.publish_event(
                    user_id=st.user_id,
                    task_id=str(st.task_id),
                    event="phase",
                    data={"phase": phase, "status": status},
                ),
            )

        _, _, selected_youtube_client = await run_in_thread(
            download_video_and_audio,
            source_url=source_url,
            media_dir=st.dirs["media"],
            progress_cb=sync_progress,
            phase_cb=sync_phase,
            logger=st.logger,
            audio_only=audio_only,
            preferred_youtube_client=preferred_youtube_client,
            ytdlp_cookies_file=ctx.settings.ytdlp_cookies_file,
            ytdlp_cookies_from_browser=ctx.settings.ytdlp_cookies_from_browser,
            ytdlp_youtube_player_client=ctx.settings.ytdlp_youtube_player_client,
            ytdlp_youtube_po_token=ctx.settings.ytdlp_youtube_po_token,
            ytdlp_verbose=ctx.settings.ytdlp_verbose,
            # Interrupted by the worker: the next progress callback kills
            # the child, as for a cancel noticed through the flag.
            on_cancel=cancel_seen.set,
        )
        if selected_youtube_client and selected_youtube_client != preferred_youtube_client:
            await ctx.set_user_preferred_ytdlp_client(user_uuid, selected_youtube_client)
            st.logger.info("saved yt-dlp youtube client for user: %s", selected_youtube_client)
        if captured_title:
            await ctx.save_task_source_title(st.task_id, captured_title[0])
        st.logger.info("download finished")
        return True


class ExtractAudioStep(Step):
    name = "extract_audio"
    lane = "ffmpeg"

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        output = st.dirs["media"] / "audio_16k.wav"
        trimmed = st.dirs["media"] / "audio_16k_trimmed.wav"
        # After trim step we remove audio_16k.wav, so resume from later stages
        # must treat the trimmed WAV as a valid completion marker too.
        if trimmed.exists():
            return True
        if output.exists():
            return True
        # Media files may have been cleaned up after a completed run.
        transcript_json = st.dirs["outputs"] / "transcript.json"
        return transcript_json.exists() or any(st.dirs["segments"].glob("*.wav"))

    async def run(self, ctx: "PipelineContext", st: StepState) -> bool:
        output = st.dirs["media"] / "audio_16k.wav"
        trimmed = st.dirs["media"] / "audio_16k_trimmed.wav"
        # After trim step we remove audio_16k.wav, so resume from later stages
        # must treat the trimmed WAV as a valid completion marker too.
        if trimmed.exists():
            return True
        if output.exists():
            return True

        log_path = task_log_path(st.dirs["logs"], st.task_id, st.task_options)
        source_files = (st.task_options or {}).get("source_files") or []

        if source_files:
            # A multi-file set (vts-vm0). Parts are named audio.original.NNN.*
            # where NNN is the concat order, so sorting by name IS the order.
            parts = sorted(
                p for p in st.dirs["media"].glob("audio.original.*")
                if not p.name.endswith(".probe.json") and not p.name.endswith(".part")
            )
            if len(parts) != len(source_files):
                raise RuntimeError(
                    f"Expected {len(source_files)} uploaded parts, found {len(parts)}"
                )

            work = st.dirs["media"] / "concat_work"
            try:
                # Build everything under `work` first. The final artefacts
                # (audio_16k.wav, video.mkv) must appear only once ALL of the
                # work below has succeeded — a partial failure (ffmpeg error,
                # disk full, OOM kill) must leave no completion marker behind,
                # or a retry's already_done()/early-return guard would declare
                # the step done while video.mkv is missing and the DB still
                # has Task 7's 0.0 offset placeholders (vts-vm0).
                # ffmpeg infers container format from the extension, so the
                # pending name keeps .wav/.mkv and puts the "not final yet"
                # marker in the stem instead (a ".pending" suffix breaks
                # ffmpeg's muxer auto-detection).
                pending_audio = work / "pending.audio_16k.wav"
                durations = await run_in_thread(
                    concat_to_audio_16k_mono, parts, pending_audio, log_path, work
                )

                # Record real boundaries now that the durations are known.
                offset = 0.0
                updated = []
                for entry, duration in zip(source_files, durations):
                    item = dict(entry)
                    item["offset_sec"] = round(offset, 3)
                    item["duration_sec"] = round(duration, 3)
                    updated.append(item)
                    offset += duration
                # JSON column: reassign, never mutate in place.
                options = dict(st.task_options or {})
                options["source_files"] = updated
                st.task_options = options

                if options.get("source_files_kind") == "video":
                    # The player resolves media via _find_media_file, which
                    # prefers video.mkv — without this a video set would play
                    # one part. Build into a pending name in the same dir so
                    # the final os.replace below is atomic.
                    pending_video = work / "pending.video.mkv"
                    await run_in_thread(
                        concat_video_stream_copy, parts, pending_video, log_path, work
                    )
                    os.replace(pending_video, st.dirs["media"] / "video.mkv")
                else:
                    # An AUDIO set has no combined playable artefact otherwise:
                    # _find_media_file would fall back to globbing the raw
                    # `audio.original.NNN.*` parts and return only the
                    # highest-numbered one (blocker 1, vts-vm0 final review).
                    # pending_audio (the concat of all parts, normalised to
                    # 16 kHz mono for transcription) already covers the whole
                    # set, so copy it into a name _find_media_file prefers
                    # over the raw parts. It is a transcription-quality copy
                    # (16 kHz mono), not the original recording quality, but
                    # it is the only artefact that already spans every part
                    # without re-deriving one from originals that verify_probes
                    # never checked for matching sample rate/codec (unlike the
                    # video branch, which is safe to stream-copy because
                    # verify_probes enforces a matching audio_signature there).
                    # Prefer a stream copy of the originals: that is what the
                    # user uploaded and what they should hear. Codec must match
                    # (a mismatch silently yields a wrong-duration file, so
                    # concat_audio_stream_copy checks it rather than trusting
                    # ffmpeg's exit code). On any mismatch fall back to the
                    # 16 kHz mono concat — a quality question for audio, never
                    # a reason to reject the upload (vts-08q).
                    suffix = parts[0].suffix.lower()
                    pending_combined = work / f"pending.audio.combined{suffix}"
                    try:
                        await run_in_thread(
                            concat_audio_stream_copy,
                            parts, pending_combined, log_path, work,
                        )
                        combined_name = f"audio.combined{suffix}"
                    except ValueError as exc:
                        # Same phrase as the video rejection in the API layer,
                        # so both cases are greppable when we measure how often
                        # mixed-format sets actually occur (vts-3ow).
                        st.logger.warning(
                            "upload set rejected as incompatible: kind=audio "
                            "files=%d reason=%s (falling back to the 16 kHz "
                            "mono concat, upload not rejected)",
                            len(parts), exc,
                        )
                        pending_combined = work / "pending.audio.combined.wav"
                        shutil.copyfile(pending_audio, pending_combined)
                        combined_name = "audio.combined.wav"
                    os.replace(pending_combined, st.dirs["media"] / combined_name)

                # Persist before the final audio move: if this fails, the
                # audio still doesn't exist at its final name, so a retry
                # redoes the whole branch (idempotent — same offsets result).
                await ctx.persist_task_options(st.task_id, options)

                # Move the combined audio into place last: this is the file
                # already_done()/run()'s own early-return guard checks, so
                # its presence is the actual completion marker for this step.
                os.replace(pending_audio, output)
            finally:
                shutil.rmtree(work, ignore_errors=True)

            st.logger.info("audio extraction finished (multi-file set, %d parts)", len(parts))
            return True

        audio_file = next(st.dirs["media"].glob("audio.original.*"), None)
        if not audio_file:
            raise RuntimeError("Missing downloaded audio file")
        await run_in_thread(
            extract_audio_16k_mono,
            audio_file,
            output,
            log_path,
        )
        st.logger.info("audio extraction finished")
        await ctx.bus.publish_event(
            user_id=st.user_id,
            task_id=str(st.task_id),
            event="phase",
            data={"phase": "extract_audio", "status": "done"},
        )
        return True


class TrimInitialSilenceStep(Step):
    name = "trim_initial_silence"
    lane = "ffmpeg"

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        output = st.dirs["media"] / "audio_16k_trimmed.wav"
        marker = st.dirs["outputs"] / "audio_preprocess.json"
        if output.exists() and marker.exists():
            return True
        # Media files may have been cleaned up after a completed run.
        transcript_json = st.dirs["outputs"] / "transcript.json"
        return transcript_json.exists() or any(st.dirs["segments"].glob("*.wav"))

    async def run(self, ctx: "PipelineContext", st: StepState) -> bool:
        source = st.dirs["media"] / "audio_16k.wav"
        output = st.dirs["media"] / "audio_16k_trimmed.wav"
        marker = st.dirs["outputs"] / "audio_preprocess.json"
        if output.exists() and marker.exists():
            return True
        if not source.exists():
            raise RuntimeError("Missing extracted WAV")

        trimmed_seconds = await run_in_thread(
            trim_initial_silence,
            source,
            output,
            task_log_path(st.dirs["logs"], st.task_id, st.task_options),
            threshold_db=ctx.settings.trim_silence_threshold_db,
            min_duration_sec=ctx.settings.trim_silence_min_duration_sec,
            max_trim_seconds=ctx.settings.trim_silence_max_seconds,
        )
        payload = {
            "source": str(source),
            "output": str(output),
            "trimmed_seconds": round(trimmed_seconds, 3),
            "threshold_db": ctx.settings.trim_silence_threshold_db,
            "min_duration_sec": ctx.settings.trim_silence_min_duration_sec,
            "max_trim_seconds": ctx.settings.trim_silence_max_seconds,
        }
        write_json(marker, payload)
        source.unlink(missing_ok=True)
        st.logger.info("initial silence trim finished: trimmed=%.3fs", trimmed_seconds)
        await ctx.bus.publish_event(
            user_id=st.user_id,
            task_id=str(st.task_id),
            event="phase",
            data={"phase": "trim_initial_silence", "status": "done", "trimmed_seconds": round(trimmed_seconds, 3)},
        )
        return True


class SegmentAudioStep(Step):
    name = "segment_audio"
    lane = "ffmpeg"

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        manifest_path = st.dirs["outputs"] / "segments_manifest.json"
        if manifest_path.exists():
            return True
        # Transcript exists means segmentation output was already consumed.
        transcript_json = st.dirs["outputs"] / "transcript.json"
        return transcript_json.exists()

    async def run(self, ctx: "PipelineContext", st: StepState) -> bool:
        manifest_path = st.dirs["outputs"] / "segments_manifest.json"
        if manifest_path.exists():
            return True

        audio_wav = ctx.transcribe_audio_path(st.dirs)
        if not audio_wav.exists():
            raise RuntimeError("Missing extracted WAV")

        duration = await run_in_thread(probe_duration, audio_wav)
        silence_points = await run_in_thread(
            detect_silence_points,
            audio_wav,
            task_log_path(st.dirs["logs"], st.task_id, st.task_options),
            ctx.settings.segment_search_window_seconds,
        )
        segments = build_segments(
            duration_sec=duration,
            target_seconds=ctx.settings.segment_target_seconds,
            search_window_seconds=ctx.settings.segment_search_window_seconds,
            overlap_seconds=ctx.settings.segment_overlap_seconds,
            silence_points=silence_points,
        )
        total_segments = len(segments)
        await ctx.bus.publish_event(
            user_id=st.user_id,
            task_id=str(st.task_id),
            event="segment_progress",
            data={"current": 0, "total": total_segments},
        )
        loop = asyncio.get_running_loop()
        # Set when the run is interrupted: the cut stops after the segment in
        # hand rather than going on cutting into the directory (vts-6ybt).
        stop = threading.Event()

        def sync_segment_progress(current: int, total: int) -> None:
            if stop.is_set():
                raise _CutStopped
            _publish_soon(
                loop,
                lambda current=int(current), total=int(total): ctx.bus.publish_event(
                    user_id=st.user_id,
                    task_id=str(st.task_id),
                    event="segment_progress",
                    data={"current": current, "total": total},
                    throttle_key="segment_progress",
                ),
            )

        specs = await run_in_thread(
            export_segments,
            audio_wav,
            segments,
            st.dirs["segments"],
            task_log_path(st.dirs["logs"], st.task_id, st.task_options),
            sync_segment_progress,
            on_cancel=stop.set,
        )
        st.logger.info("segmentation finished with %s segments", len(specs))
        write_json(manifest_path, {"segments": specs})
        await ctx.bus.publish_event(
            user_id=st.user_id,
            task_id=str(st.task_id),
            event="phase",
            data={"phase": "segment_audio", "segments": len(specs)},
        )
        async with ctx.session_factory() as session:
            repo = Repo(session)
            # A fresh cut of the recording: none of its earlier segments,
            # whichever run wrote them, belong to the new transcription.
            if st.recording_id is None:
                raise RuntimeError(f"task {st.task_id} has no recording to hold its ASR segments")
            await repo.clear_asr_for_recording(st.recording_id)
            # The placeholders carry the source media's time, like the rows
            # transcription writes over them (vts-kb4z); the manifest keeps
            # the trimmed audio's, which is where the chunks were cut.
            offset = source_offset(st.dirs["outputs"])
            for spec in specs:
                await repo.upsert_asr_segment_payload(
                    recording_id=st.recording_id,
                    task_id=st.task_id,
                    segment_index=int(spec["segment_index"]),
                    start_sec=float(spec["start"]) + offset,
                    end_sec=float(spec["end"]) + offset,
                    text="",
                    raw_json={},
                )
            await session.commit()
        return True
