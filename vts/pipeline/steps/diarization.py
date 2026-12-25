from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from vts.pipeline.steps.base import Step, StepState, run_stoppable
from vts.services.media import probe_duration, run_ffmpeg
from vts.services.redis_outage import ask
from vts.services.source_timeline import shift_spans, source_offset
from vts.services.storage import pending_output, write_json

if TYPE_CHECKING:
    from vts.pipeline.context import PipelineContext


class DiarizationCancelled(Exception):
    """The task was cancelled while its diarization was still running."""


def diarize_enabled(task_options: dict, default: bool) -> bool:
    """Per-task `diarize`, falling back to the configured default."""
    value = task_options.get("diarize")
    if value is None:
        return default
    return bool(value)


def select_preview_spans(
    segments: list[dict], speaker: str, *, count: int, clip_seconds: float, min_segment: float,
) -> list[dict]:
    """Pick up to `count` clip spans of `clip_seconds` for one speaker.

    Prefers spreading clips across distinct segments (longest first), cutting each
    from the segment's middle. When usable segments run out, takes additional
    non-overlapping clips from the longest one so a monologue still yields variety.
    """
    own = [s for s in segments if str(s["speaker"]) == speaker
           and (float(s["end"]) - float(s["start"])) >= min_segment]
    own.sort(key=lambda s: float(s["end"]) - float(s["start"]), reverse=True)

    def middle_clip(seg: dict, offset: float = 0.0) -> dict:
        start, end = float(seg["start"]), float(seg["end"])
        length = end - start
        clip = min(clip_seconds, length)
        mid = start + (length - clip) / 2 + offset
        mid = max(start, min(mid, end - clip))
        return {"start": round(mid, 3), "end": round(mid + clip, 3)}

    spans: list[dict] = []
    for seg in own:
        if len(spans) >= count:
            break
        spans.append(middle_clip(seg))
    # Scarce case: refill from the longest segment with additional non-overlapping
    # clips, tiled sequentially from its start (skipping past whatever spans are
    # already placed) so a monologue still yields several distinct-sounding clips.
    if len(spans) < count and own:
        longest = own[0]
        start, end = float(longest["start"]), float(longest["end"])
        cursor = start
        while len(spans) < count and cursor + clip_seconds <= end:
            candidate = {"start": round(cursor, 3), "end": round(cursor + clip_seconds, 3)}
            if not any(candidate["start"] < s["end"] and s["start"] < candidate["end"] for s in spans):
                spans.append(candidate)
            cursor += clip_seconds
    return spans[:count]


def _cut_wav(
    src: Path, dst: Path, start: float, end: float, *, stop: threading.Event | None = None,
) -> None:
    """Cut a preview clip from `src` into `dst` via ffmpeg.

    Re-encodes (not `-c copy`): a stream copy at an arbitrary cut point on wav
    PCM data is not guaranteed to land on a clean sample boundary.
    """
    duration = max(0.0, end - start)
    with pending_output(dst) as pending:
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(src),
            "-ss",
            str(start),
            "-t",
            str(duration),
            "-ar",
            "16000",
            "-ac",
            "1",
            str(pending),
        ]
        run_ffmpeg(cmd, stop=stop)


class DiarizeStep(Step):
    name = "diarize"
    # Its own lane, not `gpu`: the sidecar runs pyannote on the CPU, so it
    # contends with other diarizations rather than with Whisper. Without a lane
    # the worker's four in-flight tasks could start four of them at once, each
    # wanting 8 threads — they would finish slower than if they had queued.
    lane = "diarize"

    async def already_done(self, ctx: "PipelineContext", st: StepState) -> bool:
        return (st.dirs["outputs"] / "diarization.json").exists()

    async def run(self, ctx: "PipelineContext", st: StepState) -> bool:
        default = bool(getattr(ctx.settings, "diarization_enabled_default", False))
        if not diarize_enabled(st.task_options, default):
            st.logger.info("diarization skipped: disabled for this task")
            return True

        output = st.dirs["outputs"] / "diarization.json"
        previews_index = st.dirs["outputs"] / "speaker_previews.json"
        # The whole audio, never the per-chunk WAVs: chunks are cut by duration
        # for parallel transcription, so the same person in two chunks would get
        # two different speaker tags.
        audio_path = ctx.transcribe_audio_path(st.dirs)
        if output.exists():
            # Without the index an earlier run was interrupted while cutting
            # the preview clips (vts-xc5l): cut them, the diarization stands.
            if not previews_index.exists():
                if audio_path.exists():
                    stored = json.loads(output.read_text(encoding="utf-8"))
                    # Back into the working audio's time, see below.
                    offset = source_offset(st.dirs["outputs"])
                    try:
                        await self._cut_previews(
                            ctx, st, audio_path,
                            shift_spans(stored.get("segments") or [], -offset),
                        )
                    except Exception:  # noqa: BLE001 - logged
                        # They help to name voices, and nothing else needs
                        # them. Every Retry of the run comes back here, so a
                        # clip that cannot be cut would fail it for good.
                        st.logger.warning(
                            "could not cut the voice preview clips", exc_info=True,
                        )
                else:
                    st.logger.warning("no audio to cut the voice preview clips from")
            return True

        if not audio_path.exists():
            raise RuntimeError(f"Missing audio for diarization: {audio_path}")

        async def report(step: str, completed: int, total: int) -> None:
            # Cancellation is checked here because this is the only place that
            # runs during diarization: the processor only tests between steps,
            # so a task deleted mid-run used to leave the sidecar grinding for
            # the rest of its 25 minutes with nobody left to want the answer.
            if await ask(ctx.bus.is_cancel_requested(st.task_id)):
                await ctx.diarization.cancel(str(st.task_id))
                raise DiarizationCancelled
            # A pause has to stop the sidecar for exactly the same reason, and
            # the worker pool's atask.cancel() cannot do it: the job runs in
            # another process, so cancelling this coroutine abandons the await
            # and leaves the job computing for the rest of its 25 minutes. That
            # is the very bug this release fixes for the GPU, reproduced one
            # step over.
            #
            # The distinction from the branch above is what happens to the
            # task, so a pause must NOT reuse DiarizationCancelled: that path
            # means "the user discarded this" and exits without writing any
            # status, which for a pause would strand the row in `running`.
            # TaskPaused is the exception that already carries the intended
            # outcome, and the finished steps are protected by already_done, so
            # resuming re-runs only this one.
            if await ask(ctx.bus.is_pause_requested(st.task_id)):
                # Imported here, not at module scope: processor imports this
                # module, so the reverse edge is a cycle at import time. Same
                # dodge as speaker_match.py uses for TaskAwaitingInput.
                from vts.pipeline.processor import TaskPaused

                await ctx.diarization.cancel(str(st.task_id))
                raise TaskPaused()
            await ctx.bus.publish_event(
                user_id=st.user_id,
                task_id=str(st.task_id),
                event="diarize_progress",
                data={"step": step, "completed": completed, "total": total},
                throttle_key="diarize_progress",
            )

        # The task id doubles as the job id: it is already persistent, so a
        # worker that restarts mid-run re-attaches to the job still running in
        # the sidecar instead of paying for the whole diarization twice.
        # RTF for diarization is a WHOLE-TASK number by necessity: the sidecar
        # gets the entire file in one pass (see above — chunking it would split
        # one speaker across tags), so there is no per-segment processing time
        # to measure. The segments it returns are speech boundaries, not units
        # of work.
        _di_t0 = time.monotonic()
        payload = await ctx.diarization.diarize(
            audio_path=audio_path,
            job_id=str(st.task_id),
            on_progress=report,
        )
        _di_wall_ms = round((time.monotonic() - _di_t0) * 1000)
        # getattr, not ctx.get_emitter directly: a metric must never be the
        # reason a step fails, and the step is constructed with a stripped
        # context in tests and in any caller that does not collect metrics.
        _get_emitter = getattr(ctx, "get_emitter", None)
        _di_emitter = _get_emitter(st.task_id) if callable(_get_emitter) else None
        if _di_emitter:
            # Probed rather than derived from the segments: the last segment
            # ends at the last speech, which is shorter than the audio whenever
            # a recording ends in silence — that would flatter the RTF.
            # In a thread, like every other call to it (media.py, and _cut_wav
            # below): probe_duration waits for a child, so calling it here
            # directly forked ffprobe on the event loop and stalled every other
            # task in flight — progress reports, heartbeat, SSE. A metric must
            # not be the reason a step fails, and no more may it be the reason
            # its neighbours stop (vts-p0mv).
            try:
                _di_audio_s = await run_stoppable(probe_duration, audio_path)
            except Exception:  # noqa: BLE001 - a metric must not fail the step
                _di_audio_s = 0.0
            _di_rtf = (
                (_di_wall_ms / 1000.0) / _di_audio_s if _di_audio_s > 0 else None
            )
            _di_segments = payload.get("segments") or []
            _di_emitter.emit({
                "stage": "diarize.run",
                # By fact, not by position. The guard below rejects an empty
                # result, but this row is already on disk by then (the emitter
                # writes JSONL synchronously), so a failed run used to be
                # recorded as a success with a flattering RTF — a broken
                # sidecar returns fast. The timing is kept: how long a failure
                # took is real data, it just is not a success (vts-i45s).
                "status": "ok" if _di_segments else "error",
                "audio_duration_s": round(_di_audio_s, 3),
                "t_wall_ms": _di_wall_ms,
                "rtf": round(_di_rtf, 4) if _di_rtf is not None else None,
                "speakers": len({s["speaker"] for s in _di_segments}),
                "segments": len(_di_segments),
            })

        # We sent audio and got no speakers back. This is NOT what a monologue
        # looks like — a real single-speaker result is one segment spanning the
        # audio, never zero. So this means the sidecar failed or returned
        # something unparseable, and normalize_output degraded it to empty.
        # Writing the artifact anyway would render flat text: a broken sidecar
        # would be indistinguishable from a genuine monologue — wrong, but not
        # obviously wrong, which is the worst failure shape to ship.
        if not payload.get("segments"):
            raise RuntimeError(
                "Diarization returned no speaker segments; refusing to write an "
                "empty artifact that would silently render as a monologue"
            )

        # The sidecar answered in the trimmed audio's time; the artifact is
        # read against the untrimmed media, so it carries the source time
        # (vts-kb4z). `payload` keeps the working-audio times for cutting the
        # preview clips below, which come out of that same trimmed file.
        offset = source_offset(st.dirs["outputs"])
        # A rerun leaves the previous run's index in place. It goes first: an
        # index next to diarization.json means that the clips are its own.
        previews_index.unlink(missing_ok=True)
        write_json(output, {**payload, "segments": shift_spans(payload["segments"], offset)})
        st.logger.info("diarization finished: speakers=%s", payload.get("num_speakers"))
        await self._cut_previews(ctx, st, audio_path, payload["segments"])
        return True

    async def _cut_previews(
        self, ctx: "PipelineContext", st: StepState, audio_path: Path, segments: list[dict],
    ) -> None:
        """Cut representative preview clips per speaker, so a human can later
        listen to who's who when naming voices (vts-80i), then write their
        index, last: it says that the clips are complete. `segments` are in
        the working audio's time."""
        previews: dict[str, list[dict]] = {}
        for label in {s["speaker"] for s in segments}:
            spans = select_preview_spans(
                segments, str(label),
                count=ctx.settings.speaker_preview_count,
                clip_seconds=ctx.settings.speaker_preview_seconds,
                min_segment=ctx.settings.speaker_preview_min_segment,
            )
            clips = []
            for i, span in enumerate(spans):
                clip_path = st.dirs["outputs"] / f"preview_{label}_{i}.wav"
                await run_stoppable(
                    _cut_wav, audio_path, clip_path, span["start"], span["end"],
                )
                clips.append({"path": str(clip_path), "start": span["start"], "end": span["end"]})
            previews[str(label)] = clips
        write_json(st.dirs["outputs"] / "speaker_previews.json", previews)
