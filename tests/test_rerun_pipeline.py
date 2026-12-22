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
from sqlalchemy import delete, select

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
@pytest.mark.parametrize("decided_as", ["named", "anonymous", "noise"])
async def test_rerun_from_speaker_matching_does_not_ask_about_decided_voices(
    authed_app, tmp_path, decided_as,
):
    """SPEAKER_01's voice matches nobody, so matching alone would ask about
    it; the recording's decision about it (a name, left anonymous, or noise)
    answers that already."""
    from vts.db.models import TaskStatus

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    await _bind_alice(factory, first_id, rec_id)
    async with factory() as session:
        decision = await session.scalar(select(MatchDecision).where(
            MatchDecision.recording_id == rec_id, MatchDecision.speaker_label == "SPEAKER_01",
        ))
        if decided_as == "named":
            # Named by hand: Bob has no voice sample, so matching cannot
            # recognise him.
            bob = await Repo(session).create_speaker(USER_ID, "Bob")
            decision.speaker_id, decision.is_noise, decision.outcome = bob.id, False, "bind_new"
        elif decided_as == "anonymous":
            decision.speaker_id, decision.is_noise, decision.outcome = None, False, "left_anonymous"
        else:
            # _bind_alice marked it noise.
            assert (decision.speaker_id, decision.is_noise) == (None, True)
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


@pytest.mark.asyncio
async def test_rerun_from_diarization_still_asks_about_an_unknown_voice(authed_app, tmp_path):
    """The recording's decisions go with a re-diarization (they are kept in
    the version), so a voice matching nobody is asked about again: the run
    waits for input."""
    from vts.pipeline.processor import TaskAwaitingInput

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    await _bind_alice(factory, first_id, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("diarization"))
    assert await _decisions(factory, rec_id) == []

    (root / "outputs/diarization.json").write_text(json.dumps({
        "embedding_model": "ecapa",
        "embeddings": {"SPEAKER_00": BOB_VOICE},
        "segments": [{"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00"}],
    }), encoding="utf-8")
    entries = [{"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00", "text": "a stranger speaks"}]
    (root / "outputs/transcript.json").write_text(json.dumps({
        "text": "", "entries": entries, "all_entries": entries,
    }), encoding="utf-8")

    with pytest.raises(TaskAwaitingInput):
        await MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id))
    matches = json.loads((root / "outputs/speaker_matches.json").read_text(encoding="utf-8"))
    assert matches["SPEAKER_00"]["outcome"] != "auto"
    # Nothing was decided for the user.
    assert await _decisions(factory, rec_id) == []


# --- fix round 1: people listings work by recording -----------------------------


async def _alice_after_a_rerun(factory, tmp_path, first_deleted: bool):
    """A recording whose first run named Alice, rerun from Prompts, and a
    second recording nobody in which is named. Returns (runs of the Alice
    recording, its id, the other recording's run, its id)."""
    from vts.db.models import utcnow

    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    await _bind_alice(factory, first_id, rec_id)
    other_task, other_rec = await _seed(factory, tmp_path / "other")
    if first_deleted:
        await _delete_task(factory, first_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        for rid in (rec_id, other_rec):
            (await session.get(Recording, rid)).listed_at = utcnow()
        await session.commit()
    runs = {run.id} if first_deleted else {run.id, first_id}
    return runs, rec_id, other_task, other_rec


def _user():
    from tests.mcp.conftest import FakeUser

    return FakeUser(id=str(USER_ID))


@pytest.mark.asyncio
@pytest.mark.parametrize("first_deleted", [False, True])
async def test_task_listing_finds_people_by_recording(authed_app, tmp_path, first_deleted):
    from vts.mcp.tools import list_tasks

    _app, factory = authed_app
    runs, _rec, other_task, _other = await _alice_after_a_rerun(factory, tmp_path, first_deleted)
    async with factory() as session:
        repo = Repo(session)
        page = await list_tasks(user=_user(), repo=repo, limit=10)
        people = {t.task_id: t.people for t in page.tasks}
        assert people == {**{r: ["Alice"] for r in runs}, other_task: []}

        by_person = await list_tasks(user=_user(), repo=repo, limit=10, person="alic")
        assert {t.task_id for t in by_person.tasks} == runs
        assert by_person.total == len(runs)

        yes = await list_tasks(user=_user(), repo=repo, limit=10, diarized=True)
        assert {t.task_id for t in yes.tasks} == runs
        assert yes.total == len(runs)
        no = await list_tasks(user=_user(), repo=repo, limit=10, diarized=False)
        assert [t.task_id for t in no.tasks] == [other_task]
        assert no.total == 1


async def _call_recordings_tool(factory, monkeypatch, tool: str, args: dict):
    from fastmcp import Client

    import vts.mcp.server as server_mod
    import vts.mcp.tools_registry.recordings as recordings_mod
    from vts.core.config import Settings

    async def _authenticate(_session):
        return _user(), Settings()

    monkeypatch.setattr(recordings_mod, "mcp_authenticate", _authenticate)
    monkeypatch.setattr(recordings_mod, "get_db_session_factory", lambda: factory)
    async with Client(server_mod.build_mcp_server()) as client:
        return (await client.call_tool(tool, args)).data


@pytest.mark.asyncio
@pytest.mark.parametrize("first_deleted", [False, True])
async def test_recording_listing_filters_people_by_recording(
    authed_app, tmp_path, monkeypatch, first_deleted,
):
    _app, factory = authed_app
    _runs, rec_id, _t, other_rec = await _alice_after_a_rerun(factory, tmp_path, first_deleted)

    async def ids(**args):
        data = await _call_recordings_tool(factory, monkeypatch, "list_recordings", args)
        return [i.id for i in data.items], data.total

    assert await ids(person="Alice") == ([str(rec_id)], 1)
    assert await ids(diarized=True) == ([str(rec_id)], 1)
    assert await ids(diarized=False) == ([str(other_rec)], 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_deleted", [False, True])
async def test_people_count_the_runs_of_their_recordings(
    authed_app, tmp_path, monkeypatch, first_deleted,
):
    _app, factory = authed_app
    runs, _rec, _t, _o = await _alice_after_a_rerun(factory, tmp_path, first_deleted)
    data = await _call_recordings_tool(factory, monkeypatch, "list_people", {})
    assert {p.name: p.task_count for p in data.items} == {"Alice": len(runs)}


@pytest.mark.asyncio
@pytest.mark.parametrize("first_deleted", [False, True])
async def test_search_filters_people_by_recording(
    authed_app, tmp_path, monkeypatch, first_deleted,
):
    from vts.services import embeddings
    from vts.services.corpus_search import search_corpus

    _app, factory = authed_app
    _runs, rec_id, _t, _o = await _alice_after_a_rerun(factory, tmp_path, first_deleted)

    async def _embed(self, texts):
        return [[0.1] * 1024 for _ in texts]

    monkeypatch.setattr(embeddings.EmbeddingClient, "embed", _embed)
    settings = SimpleNamespace(
        search_threshold=0.5, llm_url="http://llm.invalid", llm_api_key=None,
        embedding_model="bge-m3",
    )
    async with factory() as session:
        hits, _threshold, total = await search_corpus(
            session, USER_ID, "original", settings, person="Alice",
        )
    assert [h.recording_id for h in hits] == [rec_id]
    assert total == 1


# --- final fix wave: a clone waits for a start on the donor's recording ----------


@pytest.mark.asyncio
async def test_a_clone_waits_for_a_start_on_the_donors_recording_then_refuses(
    authed_app, tmp_path, monkeypatch,
):
    """A start of the donor's recording is moving its files into a version.
    A clone must not copy the directory meanwhile: it waits for the start,
    then finds the donor no longer current, and copies nothing."""
    import asyncio

    import vts.services.reprocess as reprocess
    from vts.db.models import User

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    clone_dir = tmp_path / "clone"
    clone_dir.mkdir()
    cloner = uuid.uuid4()
    async with factory() as session:
        session.add(User(id=cloner, username="cloner"))
        await session.flush()
        clone = await Repo(session).create_task(
            user_id=cloner, source_url="https://example.com/talk", options=dict(BASE_OPTIONS),
            artifact_dir=str(clone_dir),
        )
        await session.commit()
        clone_id = clone.id

    in_snapshot = asyncio.Event()
    go = asyncio.Event()
    real_snapshot = reprocess.snapshot_version

    async def _held_snapshot(*args, **kwargs):
        in_snapshot.set()
        await go.wait()
        return await real_snapshot(*args, **kwargs)

    monkeypatch.setattr(reprocess, "snapshot_version", _held_snapshot)
    start = asyncio.ensure_future(
        _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    )
    await asyncio.wait_for(in_snapshot.wait(), timeout=10)

    async def _clone():
        async with factory() as session:
            repo = Repo(session)
            await _donor_processor()._clone_from_donor(
                session, repo, await session.get(Task, clone_id), await session.get(Task, first_id),
            )

    cloning = asyncio.ensure_future(_clone())
    try:
        await asyncio.wait({cloning}, timeout=1)
        waited = not cloning.done()
    finally:
        go.set()
        outcomes = await asyncio.wait_for(
            asyncio.gather(start, cloning, return_exceptions=True), timeout=10,
        )

    assert waited is True
    assert isinstance(outcomes[1], RuntimeError)
    assert "not its recording's current run" in str(outcomes[1])
    assert sorted(p.name for p in clone_dir.iterdir()) == []


# --- a start at Speaker matching drops the automatic bindings (vts-6efa) --------

CAROL_VOICE = [0.0, 0.0, 1.0] + [0.0] * 253
NOBODY_VOICE = [0.0, 0.0, 0.0, 1.0] + [0.0] * 252
ECHO_VOICE = [1.0, 0.1] + [0.0] * 254


async def _person(factory, name: str, voice: list[float]) -> uuid.UUID:
    async with factory() as session:
        repo = Repo(session)
        person = await repo.create_speaker(USER_ID, name)
        await repo.add_voice_sample(
            speaker_id=person.id, embedding=voice, embedding_model="ecapa",
            audio=b"RIFF", audio_format="wav", duration_sec=5.0, source_task_id=None,
        )
        await session.commit()
        return person.id


async def _four_voices(factory, root: Path):
    """A finished recording: SPEAKER_00 named Dora by the user although it
    sounds like Alice, SPEAKER_01 bound to Bob automatically, SPEAKER_02 noise
    automatically, SPEAKER_03 undecided. Returns
    (rec_id, dora, bob, alice)."""
    first_id, rec_id = await _seed(factory, root)
    alice = await _person(factory, "Alice", ALICE_VOICE)
    bob = await _person(factory, "Bob", BOB_VOICE)
    async with factory() as session:
        dora = (await Repo(session).create_speaker(USER_ID, "Dora")).id
        user_row = await session.scalar(
            select(MatchDecision).where(MatchDecision.recording_id == rec_id)
        )
        # An accepted automatic match is stored by the dialogs as this too:
        # the user's word, not the pipeline's.
        user_row.speaker_id, user_row.outcome = dora, "auto_accepted"
        for label, speaker_id, outcome, noise in (
            ("SPEAKER_01", bob, "auto_matched", False),
            ("SPEAKER_02", None, "auto_noise", True),
        ):
            session.add(MatchDecision(
                user_id=USER_ID, source_task_id=first_id, recording_id=rec_id,
                speaker_label=label, speaker_id=speaker_id, distance=0.1,
                embedding_model="ecapa", outcome=outcome, is_noise=noise,
            ))
        await session.commit()
    entries = [
        {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00", "text": "zero"},
        {"start": 5.0, "end": 10.0, "speaker": "SPEAKER_01", "text": "one"},
        {"start": 10.0, "end": 10.2, "speaker": "SPEAKER_02", "text": "echo"},
        {"start": 11.0, "end": 16.0, "speaker": "SPEAKER_03", "text": "three"},
    ]
    (root / "outputs/diarization.json").write_text(json.dumps({
        "embedding_model": "ecapa",
        "embeddings": {
            "SPEAKER_00": ALICE_VOICE, "SPEAKER_01": BOB_VOICE,
            "SPEAKER_02": ECHO_VOICE, "SPEAKER_03": CAROL_VOICE,
        },
        "segments": [{k: e[k] for k in ("start", "end", "speaker")} for e in entries],
    }), encoding="utf-8")
    (root / "outputs/transcript.json").write_text(json.dumps({
        "text": "", "entries": [e for e in entries if e["text"] != "echo"],
        "all_entries": entries,
    }), encoding="utf-8")
    return rec_id, dora, bob, alice


async def _bindings(factory, rec_id) -> dict[str, tuple]:
    async with factory() as session:
        rows = (await session.scalars(
            select(MatchDecision).where(MatchDecision.recording_id == rec_id)
        )).all()
        assert len({r.speaker_label for r in rows}) == len(rows)
        return {r.speaker_label: (r.id, r.speaker_id, r.outcome, r.is_noise) for r in rows}


def _spoken(root: Path) -> list[str]:
    payload = json.loads((root / "outputs/transcript.json").read_text(encoding="utf-8"))
    return [entry["text"] for entry in payload["entries"]]


@pytest.mark.asyncio
async def test_a_person_added_since_is_bound_by_a_rerun_from_speaker_matching(
    authed_app, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, dora, bob, alice = await _four_voices(factory, root)
    before = await _bindings(factory, rec_id)
    carol = await _person(factory, "Carol", CAROL_VOICE)

    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("speaker_matching"))

    # The pipeline's own rows are gone, and the version holds them.
    assert await _bindings(factory, rec_id) == {"SPEAKER_00": before["SPEAKER_00"]}
    kept = json.loads((_versions(root)[0] / "decisions.json").read_text(encoding="utf-8"))
    assert {row["speaker_label"]: row["id"] for row in kept} == {
        label: str(row[0]) for label, row in before.items()
    }

    assert await MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id)) is True

    after = await _bindings(factory, rec_id)
    assert after["SPEAKER_00"] == before["SPEAKER_00"]
    assert after["SPEAKER_00"][1:] == (dora, "auto_accepted", False)
    assert {label: row[1:] for label, row in after.items() if label != "SPEAKER_00"} == {
        "SPEAKER_01": (bob, "auto_matched", False),
        # The echo of SPEAKER_00: sounds like Alice, and noise all the same.
        "SPEAKER_02": (alice, "auto_matched", True),
        "SPEAKER_03": (carol, "auto_matched", False),
    }
    text = (root / "outputs/transcript.txt").read_text(encoding="utf-8")
    assert all(name in text for name in ("Dora", "Bob", "Carol"))
    assert "Alice" not in text
    assert _spoken(root) == ["zero", "one", "three"]


@pytest.mark.asyncio
@pytest.mark.parametrize("no_stop", [False, True])
async def test_a_voice_still_unknown_does_not_keep_the_others_from_their_decisions(
    authed_app, tmp_path, no_stop,
):
    """SPEAKER_03 matches nobody. Without a stop the recognised voices are
    bound and it stays undecided; with one the run waits, and only the noise
    mark is recorded: with the user's row there, noise comes from rows alone,
    and the echo must not come back into the transcript."""
    from vts.pipeline.processor import TaskAwaitingInput

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, _dora, bob, _alice = await _four_voices(factory, root)
    before = await _bindings(factory, rec_id)
    options = {**BASE_OPTIONS, "speaker_no_manual_stop": no_stop}
    run = await _start(factory, rec_id, options=options, start_stage=_stage("speaker_matching"))
    step = MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id))

    if no_stop:
        assert await step is True
    else:
        with pytest.raises(TaskAwaitingInput):
            await step

    after = await _bindings(factory, rec_id)
    assert after["SPEAKER_00"] == before["SPEAKER_00"]
    assert after["SPEAKER_02"][3] is True
    assert ("SPEAKER_01" in after) is no_stop
    if no_stop:
        assert after["SPEAKER_01"][1:] == (bob, "auto_matched", False)
    assert "SPEAKER_03" not in after
    assert _spoken(root) == ["zero", "one", "three"]


@pytest.mark.asyncio
async def test_a_name_no_longer_recognised_leaves_the_transcript(authed_app, tmp_path):
    """Every automatic binding goes and none comes back: the kept transcript
    must not go on naming the person."""
    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    await _person(factory, "Alice", ALICE_VOICE)
    async with factory() as session:
        row = await session.scalar(
            select(MatchDecision).where(MatchDecision.recording_id == rec_id)
        )
        gone = await Repo(session).create_speaker(USER_ID, "Zoe")
        row.speaker_id, row.outcome = gone.id, "auto_matched"
        await session.commit()
    _write_diarization(root)
    diar = json.loads((root / "outputs/diarization.json").read_text(encoding="utf-8"))
    diar["embeddings"]["SPEAKER_00"] = NOBODY_VOICE
    (root / "outputs/diarization.json").write_text(json.dumps(diar), encoding="utf-8")
    (root / "outputs/transcript.txt").write_text("Zoe: original words", encoding="utf-8")
    options = {**BASE_OPTIONS, "speaker_no_manual_stop": True}
    run = await _start(factory, rec_id, options=options, start_stage=_stage("speaker_matching"))

    assert await MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id)) is True

    assert await _bindings(factory, rec_id) == {}
    text = (root / "outputs/transcript.txt").read_text(encoding="utf-8")
    assert "original words" in text and "Zoe" not in text


@pytest.mark.asyncio
async def test_a_failed_rerun_from_speaker_matching_restores_the_automatic_rows(
    authed_app, tmp_path, monkeypatch,
):
    from vts.db.models import TaskStatus
    from vts.services.reprocess import on_rerun_failed

    monkeypatch.setattr("vts.services.indexing._embedding_model", lambda settings: "")
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, *_people = await _four_voices(factory, root)
    before = await _bindings(factory, rec_id)
    await _person(factory, "Carol", CAROL_VOICE)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("speaker_matching"))
    await MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id))
    assert "SPEAKER_03" in await _bindings(factory, rec_id)

    async with factory() as session:
        failed = await session.get(Task, run.id)
        failed.status = TaskStatus.failed
        await session.commit()
        await on_rerun_failed(session, failed)

    assert await _bindings(factory, rec_id) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("no_stop", [False, True])
async def test_an_edit_in_place_from_speaker_matching_drops_a_name_not_recognised_now(
    authed_app, tmp_path, no_stop,
):
    """A first run, paused after matching bound Bob automatically; Bob's
    samples were removed since. Its options name no start stage, so the step
    must see from the transcript itself that a name in it has no binding: the
    summaries are made from that text."""
    from vts.db.models import Step, StepStatus, TaskStatus, VoiceSample
    from vts.pipeline.processor import TaskAwaitingInput
    from vts.services.reprocess import PendingEdit, apply_pending_edit

    class _Bus:
        async def notify_queued(self) -> None:
            return None

        async def publish_event(self, **kwargs) -> None:
            return None

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    bob = await _person(factory, "Bob", BOB_VOICE)
    entries = [
        {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00", "text": "one"},
        {"start": 5.0, "end": 9.0, "speaker": "SPEAKER_01", "text": "two"},
    ]
    embeddings = {"SPEAKER_00": BOB_VOICE, "SPEAKER_01": NOBODY_VOICE}
    if not no_stop:
        # A noise voice, left out of the text already: it stays out.
        entries.append({"start": 9.0, "end": 9.2, "speaker": "SPEAKER_02", "text": "echo"})
        embeddings["SPEAKER_02"] = [0.1, 1.0] + [0.0] * 254
    (root / "outputs/diarization.json").write_text(json.dumps({
        "embedding_model": "ecapa",
        "embeddings": embeddings,
        "segments": [{k: e[k] for k in ("start", "end", "speaker")} for e in entries],
    }), encoding="utf-8")
    (root / "outputs/transcript.json").write_text(json.dumps({
        "text": "Bob: one\n\nГолос 2: two", "entries": entries[:2], "all_entries": entries,
    }), encoding="utf-8")
    (root / "outputs/transcript.txt").write_text(
        "Bob: one\n\nГолос 2: two", encoding="utf-8",
    )
    options = {**BASE_OPTIONS, "speaker_no_manual_stop": no_stop}
    async with factory() as session:
        row = await session.scalar(
            select(MatchDecision).where(MatchDecision.recording_id == rec_id)
        )
        row.speaker_id, row.outcome = bob, "auto_matched"
        run = await session.get(Task, first_id)
        run.status = TaskStatus.paused
        run.pending_edit = PendingEdit(options, _stage("speaker_matching"), True).to_json()
        for step in (await session.scalars(select(Step).where(Step.task_id == first_id))).all():
            if step.name.startswith(("summarize", "finalize")):
                step.status = StepStatus.pending
        for sample in (await session.scalars(select(VoiceSample))).all():
            await session.delete(sample)
        await session.commit()
        assert await apply_pending_edit(session, _Bus(), first_id, requeue=True) == "applied"
    async with factory() as session:
        run = await session.get(Task, first_id)
    assert "start_stage" not in run.options

    step = MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id))
    if no_stop:
        assert await step is True
    else:
        with pytest.raises(TaskAwaitingInput):
            await step

    payload = json.loads((root / "outputs/transcript.json").read_text(encoding="utf-8"))
    text = (root / "outputs/transcript.txt").read_text(encoding="utf-8")
    assert "Bob" not in text and "Bob" not in payload["text"]
    assert _spoken(root) == ["one", "two"]
    assert text == "Голос 1: one\n\nГолос 2: two"


@pytest.mark.asyncio
async def test_a_first_run_waiting_for_names_keeps_every_voice_in_its_transcript(
    authed_app, tmp_path,
):
    """Nobody has decided anything: a voice matching only suspects of being
    noise stays in the text until someone does, and an unchanged text is not
    indexed or announced again."""
    from vts.pipeline.processor import TaskAwaitingInput

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    async with factory() as session:
        await session.execute(delete(MatchDecision))
        await session.commit()
        run = await session.get(Task, first_id)
    entries = [
        {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00", "text": "one"},
        {"start": 5.0, "end": 5.2, "speaker": "SPEAKER_01", "text": "echo"},
    ]
    (root / "outputs/diarization.json").write_text(json.dumps({
        "embedding_model": "ecapa",
        "embeddings": {"SPEAKER_00": BOB_VOICE, "SPEAKER_01": [0.1, 1.0] + [0.0] * 254},
        "segments": [{k: e[k] for k in ("start", "end", "speaker")} for e in entries],
    }), encoding="utf-8")
    text = "Голос 1: one\n\nГолос 2: echo"
    (root / "outputs/transcript.json").write_text(json.dumps({
        "text": text, "entries": entries, "all_entries": entries,
    }), encoding="utf-8")
    (root / "outputs/transcript.txt").write_text(text, encoding="utf-8")
    events: list[dict] = []

    class _Bus:
        async def publish_event(self, **kwargs) -> None:
            events.append(kwargs)

    ctx = _match_ctx(factory)
    ctx.bus = _Bus()
    with pytest.raises(TaskAwaitingInput):
        await MatchSpeakersStep().run(ctx, _match_state(run, root, rec_id))

    matches = json.loads((root / "outputs/speaker_matches.json").read_text(encoding="utf-8"))
    assert matches["SPEAKER_01"]["noise"] is True
    assert _spoken(root) == ["one", "echo"]
    assert (root / "outputs/transcript.txt").read_text(encoding="utf-8") == text
    assert events == []


@pytest.mark.asyncio
async def test_a_step_repeated_after_a_crash_before_its_commit_still_updates_search(
    authed_app, tmp_path, monkeypatch,
):
    """The transcript was written, the decisions and the index were not. The
    repeated step finds the text as it wants it, and must index it all the
    same: search would go on answering with the old names."""
    from vts.pipeline.steps import speaker_match

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, *_people = await _four_voices(factory, root)
    carol = await _person(factory, "Carol", CAROL_VOICE)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("speaker_matching"))
    indexed: list[str] = []
    crash = {"now": True}

    async def _reindex(session, task, settings) -> None:
        if crash["now"]:
            raise RuntimeError("the worker died")
        indexed.append((root / "outputs/transcript.txt").read_text(encoding="utf-8"))

    monkeypatch.setattr(speaker_match, "reindex_task", _reindex)
    with pytest.raises(RuntimeError):
        await MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id))
    written = (root / "outputs/transcript.txt").read_text(encoding="utf-8")
    assert "Carol: three" in written
    assert "SPEAKER_03" not in await _bindings(factory, rec_id)

    crash["now"] = False
    await MatchSpeakersStep().run(_match_ctx(factory), _match_state(run, root, rec_id))

    assert (await _bindings(factory, rec_id))["SPEAKER_03"][1] == carol
    assert indexed == [written]
