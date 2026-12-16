"""The pipeline is correct for a later run of a recording (vts-6ybt).

A recording can have several runs, and a rerun starts from a chosen stage. The
rules checked here:

- an older run's re-index does not take the recording back from the newest;
- what the pipeline knows about the recording's speakers (names, noise marks,
  whether anything was decided) is read by recording, not by run: a rerun from
  Prompts has no decisions of its own, its recording does;
- a re-diarization matches again, so known people re-bind themselves;
- a second run of a recording is never satisfied by another user's result.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from tests.test_reprocess_start import (
    BASE_OPTIONS,
    USER_ID,
    _seed,
    _stage,
    _start,
    _versions,
)
from vts.db.models import MatchDecision, Recording, Task
from vts.db.repo import Repo
from vts.pipeline.steps.speaker_match import MatchSpeakersStep

ALICE_VOICE = [1.0] + [0.0] * 255


async def _bind_alice(factory, first_id: uuid.UUID, rec_id: uuid.UUID) -> uuid.UUID:
    """The first run bound SPEAKER_00 to Alice, who has a voice sample, and
    marked SPEAKER_01 as noise. Returns Alice's id."""
    async with factory() as session:
        repo = Repo(session)
        alice = await repo.create_speaker(USER_ID, "Alice")
        sample = await repo.add_voice_sample(
            speaker_id=alice.id, embedding=ALICE_VOICE, embedding_model="ecapa",
            audio=b"RIFF", audio_format="wav", duration_sec=5.0,
            source_task_id=first_id, source_recording_id=rec_id,
        )
        decision = await session.scalar(
            select(MatchDecision).where(MatchDecision.recording_id == rec_id)
        )
        decision.speaker_id = alice.id
        decision.voice_sample_id = sample.id
        decision.outcome = "bind_existing"
        session.add(MatchDecision(
            user_id=USER_ID, source_task_id=first_id, recording_id=rec_id,
            speaker_label="SPEAKER_01", speaker_id=None, distance=0.4,
            embedding_model="ecapa", outcome="manual", is_noise=True,
        ))
        await session.commit()
        return alice.id


async def _delete_task(factory, task_id: uuid.UUID) -> None:
    async with factory() as session:
        await session.delete(await session.get(Task, task_id))
        await session.commit()


def _write_two_voice_transcript(root: Path) -> None:
    entries = [
        {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00", "text": "original words"},
        {"start": 5.0, "end": 6.0, "speaker": "SPEAKER_01", "text": "a cough"},
        {"start": 6.0, "end": 9.0, "speaker": "SPEAKER_02", "text": "a guest"},
    ]
    (root / "outputs/transcript.json").write_text(json.dumps({
        "text": "", "entries": entries, "all_entries": entries,
    }), encoding="utf-8")


def _write_diarization(root: Path) -> None:
    """What diarize and merge leave for matching: Alice's voice as SPEAKER_00."""
    (root / "outputs/diarization.json").write_text(json.dumps({
        "embedding_model": "ecapa",
        "embeddings": {"SPEAKER_00": ALICE_VOICE},
        "segments": [{"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00"}],
    }), encoding="utf-8")
    entries = [{"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00", "text": "original words"}]
    (root / "outputs/transcript.json").write_text(json.dumps({
        "text": "Голос 1: original words", "entries": entries, "all_entries": entries,
    }), encoding="utf-8")


def _match_ctx(factory) -> SimpleNamespace:
    return SimpleNamespace(
        settings=SimpleNamespace(
            diarization_enabled_default=False,
            speaker_match_max_distance_auto=0.25,
            speaker_match_max_distance_candidate=0.55,
            speaker_match_candidates_cap=100,
            diarization_min_speaker_share=0.05,
            diarization_noise_max_distance=0.25,
            embedding_enabled=False,
        ),
        session_factory=factory,
        task_flag=lambda options, key, *, default: bool(options.get(key, default)),
    )


def _match_state(run: Task, root: Path, rec_id: uuid.UUID) -> SimpleNamespace:
    return SimpleNamespace(
        task_id=run.id, user_id=str(USER_ID), task_options=dict(run.options),
        dirs={"outputs": root / "outputs"}, logger=logging.getLogger("test"),
        recording_id=rec_id,
    )


async def _decisions(factory, rec_id) -> list[tuple]:
    async with factory() as session:
        rows = (await session.scalars(
            select(MatchDecision)
            .where(MatchDecision.recording_id == rec_id)
            .order_by(MatchDecision.created_at, MatchDecision.id)
        )).all()
        return [(r.id, r.speaker_label, r.speaker_id, r.source_task_id, r.is_noise) for r in rows]


# --- the recording's pointer and snapshot -------------------------------------


@pytest.mark.asyncio
async def test_reindex_of_an_older_run_does_not_move_the_pointer(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    current_options = {**BASE_OPTIONS, "prompts": [{"source": "system", "id": "summary"}]}
    async with factory() as session:
        first = await session.get(Task, first_id)
        newer = await session.get(Task, run.id)
        first.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        newer.created_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
        first.source_title = "Old title"
        first.source_url = "https://example.com/old"
        first.options = {**BASE_OPTIONS, "language": "de", "transcript": False}
        recording = await session.get(Recording, rec_id)
        recording.title = "New title"
        recording.duration_sec = 99.0
        recording.title_is_custom = False
        recording.language = "ru"
        recording.options = dict(current_options)
        await session.commit()

    async with factory() as session:
        await Repo(session).upsert_recording_for_task(await session.get(Task, first_id))
        await session.commit()
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        assert recording.source_task_id == run.id
        assert recording.title == "New title"
        assert recording.language == "ru"
        assert recording.options == current_options
        assert recording.source_url == "https://example.com/talk"
        assert recording.duration_sec == 99.0

    # The newest run still writes.
    async with factory() as session:
        newer = await session.get(Task, run.id)
        newer.source_title = "Newest title"
        newer.source_url = "https://example.com/new"
        newer.options = {**BASE_OPTIONS, "language": "en"}
        await Repo(session).upsert_recording_for_task(newer)
        await session.commit()
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        assert recording.source_task_id == run.id
        assert recording.title == "Newest title"
        assert recording.language == "en"
        assert recording.options["language"] == "en"
        assert recording.source_url == "https://example.com/new"
        # The last of the seeded ASR segments ends at 30 s.
        assert recording.duration_sec == 30.0


@pytest.mark.asyncio
async def test_reindex_of_an_older_run_takes_an_empty_pointer(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        (await session.get(Recording, rec_id)).source_task_id = None
        await session.commit()

    async with factory() as session:
        await Repo(session).upsert_recording_for_task(await session.get(Task, first_id))
        await session.commit()
    async with factory() as session:
        assert (await session.get(Recording, rec_id)).source_task_id == first_id


# --- speakers are the recording's -----------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("first_deleted", [False, True])
async def test_rerun_from_diarization_rebinds_known_speakers(authed_app, tmp_path, first_deleted):
    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    alice = await _bind_alice(factory, first_id, rec_id)
    if first_deleted:
        await _delete_task(factory, first_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("diarization"))
    assert await _decisions(factory, rec_id) == []

    _write_diarization(root)
    # True: the run goes on; awaiting input would raise TaskAwaitingInput.
    assert await MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id)) is True

    rows = await _decisions(factory, rec_id)
    assert [(label, speaker, task) for _id, label, speaker, task, _noise in rows] == [
        ("SPEAKER_00", alice, run.id),
    ]
    [version] = _versions(root)
    kept = json.loads((version / "decisions.json").read_text(encoding="utf-8"))
    assert sorted((d["speaker_label"], d["speaker_id"], d["is_noise"]) for d in kept) == [
        ("SPEAKER_00", str(alice), False),
        ("SPEAKER_01", None, True),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("start", ["speaker_matching", "prompts"])
async def test_matching_again_does_not_duplicate_the_recordings_decisions(
    authed_app, tmp_path, start,
):
    """From Speaker matching the step really runs again; from Prompts it is
    kept, and would be run again only if its output went missing. Either way
    the recording's decisions are what the user saved, and stay as they are."""
    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    await _bind_alice(factory, first_id, rec_id)
    before = await _decisions(factory, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage(start))

    _write_diarization(root)
    assert await MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id)) is True

    assert await _decisions(factory, rec_id) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("first_deleted", [False, True])
async def test_rerun_from_prompts_keeps_speaker_names_in_rerender(
    authed_app, tmp_path, first_deleted,
):
    from vts.pipeline.rerender import rerender_transcript

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    await _bind_alice(factory, first_id, rec_id)
    _write_two_voice_transcript(root)
    if first_deleted:
        await _delete_task(factory, first_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))

    async with factory() as session:
        await rerender_transcript(await session.get(Task, run.id), session, language="ru")
    # Alice by name, the cough the user marked as noise left out.
    assert (root / "outputs/transcript.txt").read_text(encoding="utf-8") == (
        "Alice: original words\n\nГолос 2: a guest"
    )


@pytest.mark.asyncio
async def test_rerun_from_prompts_names_the_participants(authed_app, tmp_path):
    from vts.pipeline.steps.summarization import _participants_for_task

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    await _bind_alice(factory, first_id, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))

    st = _match_state(run, root, rec_id)
    named, _anonymous = await _participants_for_task(_match_ctx(factory), st, "ru")
    assert named == ["Alice"]


@pytest.mark.asyncio
async def test_rerun_from_prompts_shows_the_saved_names_in_the_voice_dialog(authed_app, tmp_path):
    from vts.services.speaker_resolution import speaker_matches_view

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    alice = await _bind_alice(factory, first_id, rec_id)
    (root / "outputs/speaker_matches.json").write_text(json.dumps({
        "SPEAKER_00": {"outcome": "grey", "speaker_id": None, "candidates": []},
    }), encoding="utf-8")
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))

    async with factory() as session:
        view = await speaker_matches_view(Repo(session), USER_ID, await session.get(Task, run.id))
    assert view["SPEAKER_00"]["decided_speaker_id"] == str(alice)
    assert view["SPEAKER_00"]["decided_name"] == "Alice"


# --- donor clone ------------------------------------------------------------------


def _donor_processor():
    from vts.pipeline.processor import TaskProcessor

    proc = TaskProcessor.__new__(TaskProcessor)
    proc.settings = SimpleNamespace(features_donor_clone=True)
    proc.bus = None
    return proc


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["only_run", "second_run", "rerun_with_first_deleted"])
async def test_donor_clone_skipped_for_a_second_run(authed_app, tmp_path, monkeypatch, case):
    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    task_id = first_id
    if case == "second_run":
        # Not a reprocess (no base version), yet not the recording's first run.
        async with factory() as session:
            recording = await session.get(Recording, rec_id)
            second = await Repo(session).create_task_for_recording(
                recording, dict(BASE_OPTIONS), user_id=USER_ID,
            )
            await session.commit()
            task_id = second.id
    elif case == "rerun_with_first_deleted":
        await _delete_task(factory, first_id)
        run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
        task_id = run.id

    lookups: list[dict] = []

    async def _find_donor(self, **kwargs):
        lookups.append(kwargs)
        return None

    monkeypatch.setattr(Repo, "find_completed_donor", _find_donor)

    async with factory() as session:
        repo = Repo(session)
        task = await repo.get_task_by_id(task_id)
        assert await _donor_processor()._try_donor_clone(session, repo, task, task_id) is task

    assert len(lookups) == (1 if case == "only_run" else 0)


# --- fix round 1: the pointer after a restore ---------------------------------


@pytest.mark.asyncio
async def test_reindex_of_the_run_a_restore_points_at_writes(authed_app, tmp_path):
    """A restore points the recording back at an older run while a newer one
    exists: that run's results are the current ones, so its re-index writes."""
    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        first = await session.get(Task, first_id)
        first.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        (await session.get(Task, run.id)).created_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
        first.source_title = "Restored title"
        recording = await session.get(Recording, rec_id)
        recording.source_task_id = first_id
        recording.title_is_custom = False
        await session.commit()

    async with factory() as session:
        await Repo(session).upsert_recording_for_task(await session.get(Task, first_id))
        await session.commit()
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        assert recording.source_task_id == first_id
        assert recording.title == "Restored title"


# --- fix round 1: matching asks only about undecided voices ---------------------

BOB_VOICE = [0.0, 1.0] + [0.0] * 254


@pytest.mark.asyncio
async def test_rerun_from_speaker_matching_does_not_ask_about_decided_voices(
    authed_app, tmp_path,
):
    from vts.db.models import TaskStatus

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    await _bind_alice(factory, first_id, rec_id)
    async with factory() as session:
        # SPEAKER_01 was named by hand: Bob has no voice sample, so matching
        # cannot recognise him and would ask.
        bob = await Repo(session).create_speaker(USER_ID, "Bob")
        noise = await session.scalar(select(MatchDecision).where(
            MatchDecision.recording_id == rec_id, MatchDecision.speaker_label == "SPEAKER_01",
        ))
        noise.speaker_id, noise.is_noise, noise.outcome = bob.id, False, "bind_new"
        await session.commit()
    before = await _decisions(factory, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("speaker_matching"))

    (root / "outputs/diarization.json").write_text(json.dumps({
        "embedding_model": "ecapa",
        "embeddings": {"SPEAKER_00": ALICE_VOICE, "SPEAKER_01": BOB_VOICE},
        "segments": [
            {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00"},
            {"start": 5.0, "end": 10.0, "speaker": "SPEAKER_01"},
        ],
    }), encoding="utf-8")
    entries = [
        {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00", "text": "original words"},
        {"start": 5.0, "end": 10.0, "speaker": "SPEAKER_01", "text": "more words"},
    ]
    (root / "outputs/transcript.json").write_text(json.dumps({
        "text": "", "entries": entries, "all_entries": entries,
    }), encoding="utf-8")

    # True: no TaskAwaitingInput, the run goes on.
    assert await MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id)) is True
    matches = json.loads((root / "outputs/speaker_matches.json").read_text(encoding="utf-8"))
    assert matches["SPEAKER_01"]["outcome"] != "auto"
    assert await _decisions(factory, rec_id) == before
    async with factory() as session:
        assert (await session.get(Task, run.id)).status == TaskStatus.queued
