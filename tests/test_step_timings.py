"""How long each step takes on this server (vts-jc0q): what counts as a
measurement, how it is aggregated, and what the API gives out."""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from vts.api._helpers.serialization import _recording_seconds
from vts.db.models import Recording, Step, StepStatus, Task, TaskStatus, User
from vts.db.repo import Repo
from vts.metrics.step_weights import StepSample, aggregate_step_timings
from vts.services.step_timings import StepTimingsCache

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
HOUR = 3600.0


# ---- aggregation ----

def test_long_steps_are_the_mean_seconds_per_second_of_audio():
    samples = [
        StepSample("transcribe_segments", 360.0, HOUR),
        StepSample("transcribe_segments", 1440.0, 2 * HOUR),
        StepSample("transcribe_segments", 1080.0, HOUR / 2),
    ]
    timings = aggregate_step_timings(samples, min_samples=3)
    # rates 0.1, 0.2, 0.6: the median would be 0.2
    assert timings.per_audio_second == {"transcribe_segments": 0.3}
    assert timings.seconds == {}


def test_one_run_that_waited_all_night_counts_as_three_usual_ones():
    rates = [0.2] * 9 + [8.2]
    samples = [StepSample("transcribe_segments", rate * HOUR, HOUR) for rate in rates]
    timings = aggregate_step_timings(samples, min_samples=5)
    assert timings.per_audio_second == {"transcribe_segments": 0.24}


def test_other_steps_are_their_median_whatever_the_length():
    samples = [
        StepSample("download", 40.0, HOUR),
        StepSample("download", 55.0, 5 * HOUR),
        StepSample("download", 9000.0, None),
    ]
    timings = aggregate_step_timings(samples, min_samples=3)
    assert timings.seconds == {"download": 55.0}
    assert timings.per_audio_second == {}


def test_a_step_with_too_few_measurements_is_left_out():
    samples = [StepSample("download", 40.0, HOUR)] * 4 + [StepSample("diarize", 500.0, HOUR)] * 5
    timings = aggregate_step_timings(samples, min_samples=5)
    assert timings.seconds == {}
    assert timings.per_audio_second == {"diarize": round(500 / HOUR, 4)}


def test_a_long_step_without_a_length_is_no_measurement():
    samples = [StepSample("diarize", 500.0, HOUR), StepSample("diarize", 500.0, None)]
    assert aggregate_step_timings(samples, min_samples=2).per_audio_second == {}


# ---- which rows are measurements ----

@pytest.fixture
def factory(authed_app) -> async_sessionmaker:
    return authed_app[1]


async def _user(session, name: str) -> uuid.UUID:
    user = User(username=name)
    session.add(user)
    await session.flush()
    return user.id


async def _run(
    session, user_id, steps, *, length=HOUR, options=None, status=TaskStatus.completed,
    source_url="https://example.com/v", day=0,
):
    """steps: (name, seconds[, overrides])."""
    recording = Recording(user_id=user_id, artifact_dir="/tmp/x", duration_sec=length)
    session.add(recording)
    await session.flush()
    task = Task(
        user_id=user_id, source_url=source_url, status=status, options=options or {},
        artifact_dir="/tmp/x", recording_id=recording.id,
    )
    session.add(task)
    await session.flush()
    at = T0 + timedelta(days=day)
    for name, seconds, *extra in steps:
        values = dict(
            status=StepStatus.completed, attempt=1,
            started_at=at, finished_at=at + timedelta(seconds=seconds),
        )
        values.update(extra[0] if extra else {})
        session.add(Step(task_id=task.id, name=name, **values))
    await session.flush()
    return task


async def _samples(session, limit=30):
    rows = await Repo(session).recent_step_samples(limit_per_step=limit)
    return sorted((r.name, r.duration_sec, r.audio_sec) for r in rows)


async def test_only_whole_first_attempts_of_completed_runs_count(factory):
    async with factory() as session:
        user = await _user(session, "a@example.com")
        await _run(session, user, [
            ("transcribe_segments", 360),
            # Kept from an earlier run: finished, never started here.
            ("download", 0, {"started_at": None, "attempt": 0}),
            ("extract_audio", 0, {"started_at": None}),
            # The clock was set back meanwhile.
            ("segment_audio", -3),
            # Resumed: the second attempt did only what the first left.
            ("summarize_windows", 5, {"attempt": 2}),
            ("summarize_final", 9, {"status": StepStatus.failed}),
            ("detect_language", 0, {"status": StepStatus.skipped, "attempt": 0}),
            # Not a step of today's pipeline.
            ("some_old_step", 7),
        ])
        await _run(session, user, [("transcribe_segments", 99)], status=TaskStatus.failed)
        assert await _samples(session) == [("transcribe_segments", 360.0, HOUR)]


async def test_diarize_counts_only_where_it_was_asked_for(factory):
    async with factory() as session:
        user = await _user(session, "a@example.com")
        await _run(session, user, [("diarize", 0)])
        await _run(session, user, [("diarize", 0)], options={"diarize": False})
        await _run(session, user, [("diarize", 500)], options={"diarize": True})
        assert await _samples(session) == [("diarize", 500.0, HOUR)]


async def test_an_upload_is_no_measurement_of_a_download(factory):
    async with factory() as session:
        user = await _user(session, "a@example.com")
        await _run(session, user, [("download", 0)], source_url="file://a.mp3")
        await _run(session, user, [("download", 55)])
        assert await _samples(session) == [("download", 55.0, HOUR)]


async def test_a_long_step_needs_a_length_worth_measuring_by(factory):
    async with factory() as session:
        user = await _user(session, "a@example.com")
        await _run(session, user, [("transcribe_segments", 8), ("merge_transcript", 1)], length=None)
        await _run(session, user, [("transcribe_segments", 8), ("merge_transcript", 2)], length=20.0)
        assert await _samples(session) == [
            ("merge_transcript", 1.0, None), ("merge_transcript", 2.0, 20.0),
        ]


async def test_the_newest_runs_of_every_user_are_taken_per_step(factory):
    async with factory() as session:
        one, two = await _user(session, "a@example.com"), await _user(session, "b@example.com")
        await _run(session, one, [("download", 100), ("merge_transcript", 1)], day=0)
        await _run(session, two, [("download", 50)], day=1)
        await _run(session, one, [("download", 60)], day=2)
        assert await _samples(session, limit=2) == [
            ("download", 50.0, HOUR), ("download", 60.0, HOUR), ("merge_transcript", 1.0, HOUR),
        ]


async def test_prompts_are_one_step_and_their_ids_do_not_leave(factory):
    prompt = uuid.uuid4()
    async with factory() as session:
        user = await _user(session, "a@example.com")
        await _run(session, user, [
            ("summarize_final", 720), (f"finalize:user:{prompt}", 360), ("finalize:system:memo", 540),
        ])
        assert await _samples(session) == [
            ("summarize_final", 360.0, HOUR), ("summarize_final", 540.0, HOUR),
            ("summarize_final", 720.0, HOUR),
        ]


# ---- the endpoint ----

async def _five_runs(session, name="somebody@example.com", seconds=720):
    user = await _user(session, name)
    prompt = uuid.uuid4()
    for day in range(5):
        await _run(session, user, [
            ("download", 55), (f"finalize:user:{prompt}", seconds),
        ], day=day)
    await session.commit()


async def test_the_endpoint_gives_the_servers_timings_to_everybody(factory, client):
    async with factory() as session:
        await _five_runs(session)
    body = (await client.get("/api/progress-weights")).json()
    # Figures by step name and nothing else: no user, no prompt id, no counts.
    assert body["step_seconds"] == {"download": 55.0}
    assert body["step_seconds_per_audio_second"] == {"summarize_final": 0.2}
    assert set(body) == {
        "weights", "final_summary_fallback", "step_seconds", "step_seconds_per_audio_second",
    }


async def test_the_endpoint_says_nothing_with_too_few_runs(factory, client):
    async with factory() as session:
        user = await _user(session, "a@example.com")
        for day in range(4):
            await _run(session, user, [("download", 55)], day=day)
        await session.commit()
    body = (await client.get("/api/progress-weights")).json()
    assert (body["step_seconds"], body["step_seconds_per_audio_second"]) == ({}, {})


async def test_switched_off_weights_measure_nothing(factory, client, monkeypatch):
    from vts.core.config import get_settings

    monkeypatch.setenv("VTS_PROGRESS_WEIGHTS_ENABLED", "false")
    get_settings.cache_clear()
    async with factory() as session:
        await _five_runs(session)
    body = (await client.get("/api/progress-weights")).json()
    assert (body["step_seconds"], body["step_seconds_per_audio_second"]) == ({}, {})


async def test_timings_refresh_by_themselves(factory):
    now = [0.0]
    cache = StepTimingsCache(ttl_seconds=600, clock=lambda: now[0])
    async with factory() as session:
        await _five_runs(session)
        first = await cache.get(Repo(session), min_samples=5)
        assert first.per_audio_second == {"summarize_final": 0.2}
        user = await _user(session, "b@example.com")
        for day in range(10, 20):
            await _run(session, user, [("summarize_final", 360)], day=day)
        await session.commit()
        now[0] = 599.0
        assert await cache.get(Repo(session), min_samples=5) is first
        now[0] = 600.0
        # The ten newest runs decide; the five old ones no longer count.
        assert (await cache.get(Repo(session), min_samples=5)).per_audio_second == {"summarize_final": 0.1}


async def test_requests_at_the_same_time_measure_once():
    class SlowRepo:
        reads = 0

        async def recent_step_samples(self, *, limit_per_step):
            self.reads += 1
            await asyncio.sleep(0.01)
            return [StepSample("download", 50.0, None)] * 5

    repo, cache = SlowRepo(), StepTimingsCache()
    answers = await asyncio.gather(*(cache.get(repo, min_samples=5) for _ in range(5)))
    assert repo.reads == 1
    assert [a.seconds for a in answers] == [{"download": 50.0}] * 5


# ---- the length an estimate goes by ----

def _task(*, options=None, download=StepStatus.completed):
    steps = [] if download is None else [SimpleNamespace(name="download", status=download)]
    return SimpleNamespace(options=options or {}, steps=steps)


def test_length_is_the_recordings_own_when_it_has_one():
    # A rerun: known from the start, media or not.
    assert _recording_seconds(_task(), SimpleNamespace(duration_sec=3599.6), None) == 3600
    assert _recording_seconds(_task(), SimpleNamespace(duration_sec=3000.0), 3600) == 3000


def test_length_of_a_first_run_is_its_medias():
    assert _recording_seconds(_task(), SimpleNamespace(duration_sec=None), 3600) == 3600
    assert _recording_seconds(_task(), None, 3600) == 3600
    assert _recording_seconds(_task(), None, None) is None
    assert _recording_seconds(_task(), None, 0) is None


def test_length_of_joined_files_is_their_sum():
    # Before they are joined, the media found is one of them.
    parts = [{"name": "a", "duration_sec": 600.4}, {"name": "b", "duration_sec": 1200.0}]
    assert _recording_seconds(_task(options={"source_files": parts}), None, 1200) == 1800
    # A part of unknown length: the sum is not known, and neither is the media's.
    parts = [{"name": "a", "duration_sec": 0.0}, {"name": "b", "duration_sec": 1200.0}]
    assert _recording_seconds(_task(options={"source_files": parts}), None, 1200) is None


@pytest.mark.parametrize("status", [StepStatus.pending, StepStatus.running, StepStatus.failed])
def test_length_is_unknown_while_the_media_is_coming(status):
    assert _recording_seconds(_task(download=status), None, 120) is None
