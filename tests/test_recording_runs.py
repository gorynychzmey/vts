"""Run history and speaker names for the recording rows (vts-6ybt)."""
from __future__ import annotations

import uuid

import pytest

from tests.conftest import _TEST_USER_ID

_USER = uuid.UUID(_TEST_USER_ID)


async def _recording_with_runs(factory, *, user_id=_USER, runs=2):
    """A recording and `runs` runs of it, the first one carrying a step."""
    from vts.db.models import StepStatus, TaskStatus, User
    from vts.db.repo import Repo

    async with factory() as session:
        if user_id != _USER:
            session.add(User(id=user_id, username=f"other-{user_id.hex[:6]}"))
            await session.flush()
        repo = Repo(session)
        first = await repo.create_task(
            user_id=user_id, source_url="https://example.com/v",
            options={}, artifact_dir="/tmp/runs",
        )
        recording = await repo.recording_for_task(first.id)
        ids = [first.id]
        step = await repo.upsert_step(first.id, "transcribe")
        await repo.set_step_status(step, StepStatus.completed)
        previous = first
        for _ in range(runs - 1):
            previous.status = TaskStatus.completed
            run = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
            ids.append(run.id)
            previous = run
        await session.commit()
        return recording.id, ids


@pytest.mark.asyncio
async def test_runs_lists_every_run_newest_first_with_steps(authed_app, client):
    _app, factory = authed_app
    recording_id, ids = await _recording_with_runs(factory)

    r = await client.get(f"/api/recordings/{recording_id}/runs")

    assert r.status_code == 200, r.text
    body = r.json()
    assert [t["id"] for t in body] == [str(ids[1]), str(ids[0])]
    assert body[0]["steps"] == []
    assert [s["name"] for s in body[1]["steps"]] == ["transcribe"]


@pytest.mark.asyncio
async def test_runs_of_a_recording_without_runs_is_empty(authed_app, client):
    _app, factory = authed_app
    recording_id, ids = await _recording_with_runs(factory, runs=1)
    from vts.db.models import Task
    async with factory() as session:
        await session.delete(await session.get(Task, ids[0]))
        await session.commit()

    r = await client.get(f"/api/recordings/{recording_id}/runs")

    assert r.status_code == 200
    assert r.json() == []


@pytest.mark.asyncio
async def test_runs_of_another_users_recording_is_404(authed_app, client):
    _app, factory = authed_app
    recording_id, _ids = await _recording_with_runs(factory, user_id=uuid.uuid4())
    # The route exists: the same call on the owner's own recording answers 200.
    own_id, _own = await _recording_with_runs(factory)
    assert (await client.get(f"/api/recordings/{own_id}/runs")).status_code == 200

    r = await client.get(f"/api/recordings/{recording_id}/runs")

    assert r.status_code == 404
    # The handler's own answer, not the router's "Not Found" for a missing route.
    assert r.json() == {"detail": "Recording not found"}


@pytest.mark.asyncio
async def test_list_carries_speaker_names(authed_app, client):
    _app, factory = authed_app
    recording_id, ids = await _recording_with_runs(factory, runs=1)
    from vts.db.models import MatchDecision, Recording, Speaker
    async with factory() as session:
        anna = Speaker(user_id=_USER, name="Anna")
        boris = Speaker(user_id=_USER, name="Boris")
        session.add_all([anna, boris])
        await session.flush()
        recording = await session.get(Recording, recording_id)
        recording.listed_at = recording.created_at
        for label, person in (("SPEAKER_00", anna), ("SPEAKER_01", boris)):
            session.add(MatchDecision(
                user_id=_USER, source_task_id=ids[0], recording_id=recording_id,
                speaker_label=label, speaker_id=person.id,
                embedding_model="m", outcome="bound",
            ))
            await session.flush()
        await session.commit()

    listed = (await client.get("/api/recordings")).json()["items"]
    row = next(i for i in listed if i["id"] == str(recording_id))
    assert row["speaker_names"] == ["Anna", "Boris"]

    single = (await client.get(f"/api/recordings/{recording_id}")).json()
    assert single["speaker_names"] == []


@pytest.mark.asyncio
async def test_list_reads_speaker_names_in_one_query(authed_app, client):
    """The names for a whole page come from ONE match_decisions read, however
    many recordings the page holds."""
    import re
    from sqlalchemy import event

    app, factory = authed_app
    from vts.db.models import Recording
    for _ in range(3):
        recording_id, _ids = await _recording_with_runs(factory, runs=1)
        async with factory() as session:
            recording = await session.get(Recording, recording_id)
            recording.listed_at = recording.created_at
            await session.commit()

    engine = factory.kw["bind"]
    statements: list[str] = []

    def _count(conn, cursor, statement, *args):
        if re.search(r"\bFROM\s+match_decisions\b", statement):
            statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _count)
    try:
        r = await client.get("/api/recordings")
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _count)
    assert r.status_code == 200 and len(r.json()["items"]) == 3
    assert len(statements) == 1, statements


@pytest.mark.asyncio
async def test_speaker_filters_follow_the_latest_decision(authed_app):
    """A label given to Anna and then to Boris is Boris's: Anna's filter must
    not bring a recording that shows only his name (vts-g4sv)."""
    _app, factory = authed_app
    from datetime import UTC, datetime, timedelta

    from vts.db.models import MatchDecision, Speaker
    from vts.db.repo import Repo

    moved, moved_runs = await _recording_with_runs(factory)
    cleared, cleared_runs = await _recording_with_runs(factory, runs=1)
    async with factory() as session:
        anna, boris = Speaker(user_id=_USER, name="Anna"), Speaker(user_id=_USER, name="Boris")
        session.add_all([anna, boris])
        await session.flush()
        start = datetime(2026, 1, 1, tzinfo=UTC)
        for minute, (recording_id, run, person) in enumerate((
            (moved, moved_runs[0], anna.id), (moved, moved_runs[1], boris.id),
            (cleared, cleared_runs[0], anna.id), (cleared, cleared_runs[0], None),
        )):
            session.add(MatchDecision(
                user_id=_USER, source_task_id=run, recording_id=recording_id,
                speaker_label="SPEAKER_00", speaker_id=person, embedding_model="m",
                outcome="bound", created_at=start + timedelta(minutes=minute),
            ))
        await session.commit()

        repo = Repo(session)
        assert await repo.recordings_featuring_speaker(_USER, anna.id) == []
        assert await repo.recordings_featuring_speaker(_USER, boris.id) == [moved]
        assert await repo.diarized_recording_ids(_USER) == [moved]
        assert await repo.run_counts_by_speaker(_USER) == {boris.id: 2}
        assert await repo.diarized_recording_ids(uuid.uuid4()) == []

        # Deleting Boris does not give the voice back to Anna.
        await session.delete(boris)
        await session.commit()
        assert await repo.recordings_featuring_speaker(_USER, anna.id) == []
        assert await repo.diarized_recording_ids(_USER) == []
        assert await repo.run_counts_by_speaker(_USER) == {}
