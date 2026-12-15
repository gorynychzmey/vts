"""GET /api/recordings/{id}/speakers: the recording page's speakers column.

Works from the recording alone: names and noise come from the recording's own
decisions, shares and order from its outputs, so the answer is the same
whether the task still exists or not (vts-0ze3).
"""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import delete

from tests.conftest import _TEST_USER_ID

_USER = uuid.UUID(_TEST_USER_ID)

_DIAR = [
    {"start": 0.0, "end": 30.0, "speaker": "SPEAKER_00"},
    {"start": 30.0, "end": 40.0, "speaker": "SPEAKER_01"},
]


async def _seed(factory, root, *, diarization=None, entries=None, user_id=_USER, decide=True):
    from vts.db.models import User
    from vts.db.repo import Repo

    outputs = root / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    if diarization is not None:
        (outputs / "diarization.json").write_text(
            json.dumps({"segments": diarization}), encoding="utf-8"
        )
    (outputs / "transcript.json").write_text(
        json.dumps({"text": "x", "entries": entries or []}), encoding="utf-8"
    )
    (outputs / "transcript.txt").write_text("raw " * 20, encoding="utf-8")

    task_id = uuid.uuid4()
    async with factory() as session:
        if user_id != _USER:
            session.add(User(id=user_id, username=f"other-{user_id.hex[:6]}"))
            await session.flush()
        repo = Repo(session)
        task = await repo.create_task(
            user_id=user_id, source_url="https://example.com/v", options={"language": "en"},
            artifact_dir=str(root), task_id=task_id,
        )
        await repo.set_task_content(task, transcript_path=str(outputs / "transcript.txt"))
        recording = await repo.recording_for_task(task_id)
        recording.language = "en"
        if decide:
            vasya = await repo.create_speaker(user_id, "Vasya")
            for label, sid, noise in (("SPEAKER_00", vasya.id, False),
                                      ("SPEAKER_01", None, True)):
                await repo.record_decision(
                    user_id=user_id, source_task_id=task_id, recording_id=recording.id,
                    speaker_label=label, speaker_id=sid, voice_sample_id=None,
                    distance=None, embedding_model="m", outcome="manual_match", is_noise=noise,
                )
        recording_id = recording.id
        await session.commit()
    return task_id, recording_id


_EXPECTED = [
    {"label": "SPEAKER_00", "display_label": "Speaker 1", "name": "Vasya",
     "share": 0.75, "is_noise": False, "order": 0},
    {"label": "SPEAKER_01", "display_label": "Speaker 2", "name": None,
     "share": 0.25, "is_noise": True, "order": 1},
]


@pytest.mark.asyncio
async def test_diarized_recording_with_task_has_names_shares_and_noise(authed_app, client, tmp_path):
    _app, factory = authed_app
    _task, rid = await _seed(factory, tmp_path, diarization=_DIAR)
    r = await client.get(f"/api/recordings/{rid}/speakers")
    assert r.status_code == 200, r.text
    assert r.json() == {"diarized": True, "speakers": _EXPECTED}


@pytest.mark.asyncio
async def test_detached_recording_keeps_names(authed_app, client, tmp_path):
    from vts.db.models import Recording, Task

    _app, factory = authed_app
    task_id, rid = await _seed(factory, tmp_path, diarization=_DIAR)
    async with factory() as session:
        recording = await session.get(Recording, rid)
        recording.source_task_id = None
        await session.flush()
        await session.execute(delete(Task).where(Task.id == task_id))
        await session.commit()
    r = await client.get(f"/api/recordings/{rid}/speakers")
    assert r.status_code == 200, r.text
    assert r.json() == {"diarized": True, "speakers": _EXPECTED}


@pytest.mark.asyncio
async def test_archived_recording_falls_back_to_transcript_entries(authed_app, client, tmp_path):
    _app, factory = authed_app
    entries = [
        {"start": 0.0, "end": 30.0, "text": "a", "speaker": "SPEAKER_00"},
        {"start": 30.0, "end": 40.0, "text": "b", "speaker": "SPEAKER_01"},
    ]
    _task, rid = await _seed(factory, tmp_path, entries=entries)
    r = await client.get(f"/api/recordings/{rid}/speakers")
    assert r.status_code == 200, r.text
    assert r.json() == {"diarized": True, "speakers": _EXPECTED}


@pytest.mark.asyncio
async def test_not_diarized_recording(authed_app, client, tmp_path):
    _app, factory = authed_app
    entries = [{"start": 0.0, "end": 5.0, "text": "a"}, {"start": 5.0, "end": 9.0, "text": "b"}]
    _task, rid = await _seed(factory, tmp_path, entries=entries, decide=False)
    r = await client.get(f"/api/recordings/{rid}/speakers")
    assert r.status_code == 200, r.text
    assert r.json() == {"diarized": False, "speakers": []}


@pytest.mark.asyncio
async def test_other_users_recording_is_404(authed_app, client, tmp_path):
    _app, factory = authed_app
    other = uuid.UUID("00000000-0000-0000-0000-0000000003b2")
    _task, rid = await _seed(factory, tmp_path, diarization=_DIAR, user_id=other, decide=False)
    r = await client.get(f"/api/recordings/{rid}/speakers")
    assert r.status_code == 404


_MATCH = {"outcome": "miss", "speaker_id": None, "distance": None,
          "share": 0.3, "seconds": 3.0, "noise": False, "candidates": []}


def _write_matches(root, labels):
    (root / "outputs" / "speaker_matches.json").write_text(
        json.dumps({label: dict(_MATCH) for label in labels}), encoding="utf-8"
    )


def _vtt_voices(vtt: str) -> list[str]:
    import re
    return re.findall(r"<v ([^>]+)>", vtt)


@pytest.mark.asyncio
async def test_marginal_first_speaker_numbering_agrees(authed_app, client, tmp_path):
    """One voice, one number on every surface of a recording (vts-0ze3).

    A marginal voice speaks first, so the pipeline folds it away before it
    numbers the stored transcript: the transcript's "Speaker 1" is SPEAKER_01.
    The player blocks, the subtitles, the speakers list and the voice dialog
    must all say the same; the dropped voice gets the next number after the
    transcript's voices.
    """
    _app, factory = authed_app
    diarization = [
        {"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"},
        {"start": 1.0, "end": 30.0, "speaker": "SPEAKER_01"},
        {"start": 30.0, "end": 40.0, "speaker": "SPEAKER_02"},
    ]
    entries = [
        {"start": 1.0, "end": 30.0, "text": "a", "speaker": "SPEAKER_01"},
        {"start": 30.0, "end": 40.0, "text": "b", "speaker": "SPEAKER_02"},
    ]
    task_id, rid = await _seed(factory, tmp_path, diarization=diarization, entries=entries, decide=False)
    _write_matches(tmp_path, ["SPEAKER_00", "SPEAKER_01", "SPEAKER_02"])

    listed = (await client.get(f"/api/recordings/{rid}/speakers")).json()["speakers"]
    blocks = (await client.get(f"/api/recordings/{rid}/entries")).json()["blocks"]
    vtt = (await client.get(f"/api/recordings/{rid}/subtitles")).text
    dialog = (await client.get(f"/api/tasks/{task_id}/speaker-matches")).json()

    want = {"SPEAKER_01": "Speaker 1", "SPEAKER_02": "Speaker 2", "SPEAKER_00": "Speaker 3"}
    assert {row["label"]: row["display_label"] for row in listed} == want
    assert [row["label"] for row in listed] == ["SPEAKER_01", "SPEAKER_02", "SPEAKER_00"]
    assert [row["order"] for row in listed] == [0, 1, 2]
    assert {label: entry["display_label"] for label, entry in dialog.items()} == want
    assert [(b["speaker"], b["label"]) for b in blocks] == [
        ("SPEAKER_01", "Speaker 1"), ("SPEAKER_02", "Speaker 2"),
    ]
    assert _vtt_voices(vtt) == ["Speaker 1", "Speaker 2"]


@pytest.mark.asyncio
async def test_noise_resave_numbering_follows_rerendered_text(authed_app, client, tmp_path):
    """Marking the first voice as noise re-renders the transcript without it,
    and the re-rendered text renumbers the rest. The speakers list and the
    dialog follow that text; the noise voice keeps a number after them."""
    from vts.db.repo import Repo
    from vts.pipeline.rerender import rerender_transcript

    _app, factory = authed_app
    diarization = [
        {"start": 0.0, "end": 10.0, "speaker": "SPEAKER_00"},
        {"start": 10.0, "end": 30.0, "speaker": "SPEAKER_01"},
        {"start": 30.0, "end": 40.0, "speaker": "SPEAKER_02"},
    ]
    entries = [{**seg, "text": t} for seg, t in zip(diarization, ["n", "a", "b"])]
    task_id, rid = await _seed(factory, tmp_path, diarization=diarization, entries=entries, decide=False)
    _write_matches(tmp_path, ["SPEAKER_00", "SPEAKER_01", "SPEAKER_02"])

    async with factory() as session:
        repo = Repo(session)
        await repo.record_decision(
            user_id=_USER, source_task_id=task_id, recording_id=rid,
            speaker_label="SPEAKER_00", speaker_id=None, voice_sample_id=None,
            distance=None, embedding_model="m", outcome="noise", is_noise=True,
        )
        await session.commit()
    async with factory() as session:
        task_row = await Repo(session).get_task_by_id(task_id)
        await rerender_transcript(task_row, session, language="en")

    text = (tmp_path / "outputs" / "transcript.txt").read_text(encoding="utf-8")
    assert text == "Speaker 1: a\n\nSpeaker 2: b"

    listed = (await client.get(f"/api/recordings/{rid}/speakers")).json()["speakers"]
    dialog = (await client.get(f"/api/tasks/{task_id}/speaker-matches")).json()
    blocks = (await client.get(f"/api/recordings/{rid}/entries")).json()["blocks"]

    want = {"SPEAKER_01": "Speaker 1", "SPEAKER_02": "Speaker 2", "SPEAKER_00": "Speaker 3"}
    assert {row["label"]: row["display_label"] for row in listed} == want
    assert {label: entry["display_label"] for label, entry in dialog.items()} == want
    assert [(b["speaker"], b["label"]) for b in blocks] == [
        ("SPEAKER_01", "Speaker 1"), ("SPEAKER_02", "Speaker 2"),
    ]
    assert [row["is_noise"] for row in listed] == [False, False, True]


@pytest.mark.asyncio
async def test_deleted_person_reads_as_unnamed(authed_app, client, tmp_path):
    """The column's names and noise flags come from the same latest decisions
    (vts-40lh): a label bound to a person who was deleted since has no name."""
    from sqlalchemy import select

    from vts.db.models import Speaker

    _app, factory = authed_app
    _task, rid = await _seed(factory, tmp_path, diarization=_DIAR)
    async with factory() as session:
        vasya = (await session.scalars(select(Speaker).where(Speaker.name == "Vasya"))).one()
        await session.delete(vasya)
        await session.commit()
    r = await client.get(f"/api/recordings/{rid}/speakers")
    assert r.status_code == 200, r.text
    assert r.json() == {"diarized": True, "speakers": [
        {**_EXPECTED[0], "name": None},
        _EXPECTED[1],
    ]}


def _write_raw_matches(root, matches):
    (root / "outputs" / "speaker_matches.json").write_text(json.dumps(matches), encoding="utf-8")


@pytest.mark.asyncio
async def test_auto_noise_without_decisions_agrees_with_transcript(authed_app, client, tmp_path):
    """vts-c5g9: a recording still waiting for a human has no decisions; the
    transcript then drops the voices speaker_matches.json flags as noise, and
    the column must call them noise too."""
    _app, factory = authed_app
    _task, rid = await _seed(factory, tmp_path, diarization=_DIAR, decide=False)
    _write_raw_matches(tmp_path, {
        "SPEAKER_00": {"outcome": "unknown", "noise": False},
        "SPEAKER_01": {"outcome": "unknown", "noise": True},
    })
    r = await client.get(f"/api/recordings/{rid}/speakers")
    assert r.status_code == 200, r.text
    assert [(s["label"], s["name"], s["is_noise"]) for s in r.json()["speakers"]] == [
        ("SPEAKER_00", None, False),
        ("SPEAKER_01", None, True),
    ]


@pytest.mark.asyncio
async def test_saved_decisions_override_the_auto_noise_flag(authed_app, client, tmp_path):
    """Once the operator saved decisions, they win over the auto-suggestion,
    including an all-clear (the transcript's rule, vts-552)."""
    _app, factory = authed_app
    _task, rid = await _seed(factory, tmp_path, diarization=_DIAR)
    # Decisions: SPEAKER_00 is Vasya, SPEAKER_01 is noise; the stale
    # auto-suggestion said the opposite.
    _write_raw_matches(tmp_path, {
        "SPEAKER_00": {"outcome": "unknown", "noise": True},
        "SPEAKER_01": {"outcome": "unknown", "noise": False},
    })
    r = await client.get(f"/api/recordings/{rid}/speakers")
    assert r.status_code == 200, r.text
    assert r.json() == {"diarized": True, "speakers": _EXPECTED}
