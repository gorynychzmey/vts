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


@pytest.mark.asyncio
async def test_transcript_blocks_join_the_list_by_raw_label(authed_app, client, tmp_path):
    """The recording page colours a transcript block by its speaker's row in
    this list. The join is the raw label: a voice dropped as marginal before
    the transcript was built is still first in the diarization, so the
    transcript numbers its voices one lower than the list does and the label
    text cannot be the key (vts-0ze3)."""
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
    _task, rid = await _seed(factory, tmp_path, diarization=diarization, entries=entries, decide=False)

    listed = (await client.get(f"/api/recordings/{rid}/speakers")).json()["speakers"]
    blocks = (await client.get(f"/api/recordings/{rid}/entries")).json()["blocks"]
    by_label = {row["label"]: row for row in listed}

    assert [b["speaker"] for b in blocks] == ["SPEAKER_01", "SPEAKER_02"]
    assert all(b["speaker"] in by_label for b in blocks)
    assert [by_label[b["speaker"]]["order"] for b in blocks] == [1, 2]
    # The texts disagree, which is why they are not the key.
    assert [b["label"] for b in blocks] == ["Speaker 1", "Speaker 2"]
    assert [by_label[b["speaker"]]["display_label"] for b in blocks] == ["Speaker 2", "Speaker 3"]
