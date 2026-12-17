"""A Library row knows its recording's newest run (vts-6ybt).

A recording has several runs. The row follows the run whose results it shows
(`source_task_id`) AND the newest run, which may be a rerun in Processing or a
failed rerun parked with the previous version restored. `newest_run` is
{id, status, parked} of the newest run by (created_at, id), null without runs, filled
for a whole page in one query.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import _TEST_USER_ID

USER = uuid.UUID(_TEST_USER_ID)
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


async def _recording(factory, *, runs: list[str], listed_at=T0) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """A listed recording with one run per status in `runs`, oldest first,
    one minute apart; `runs=[]` leaves it without any."""
    from vts.db.models import Recording, Task, TaskStatus
    from vts.db.repo import Repo

    async with factory() as session:
        repo = Repo(session)
        first = await repo.create_task(
            user_id=USER, source_url="https://example.com/v", options={}, artifact_dir="/tmp/nr",
        )
        recording = await session.get(Recording, first.recording_id)
        recording.listed_at = listed_at
        ids: list[uuid.UUID] = []
        if runs:
            first.status = TaskStatus(runs[0])
            first.created_at = T0
            ids.append(first.id)
            for n, status in enumerate(runs[1:], start=1):
                run = await repo.create_task_for_recording(recording, {}, user_id=USER)
                run.status = TaskStatus(status)
                run.created_at = T0 + timedelta(minutes=n)
                ids.append(run.id)
        else:
            recording.source_task_id = None
            await session.flush()
            await session.delete(first)
        await session.commit()
        return recording.id, ids


def _item(body: dict, recording_id) -> dict:
    [item] = [i for i in body["items"] if i["id"] == str(recording_id)]
    return item


@pytest.mark.asyncio
async def test_newest_run_without_runs_is_null(authed_app, client):
    _app, factory = authed_app
    rec, _ids = await _recording(factory, runs=[])

    body = (await client.get("/api/recordings")).json()

    assert _item(body, rec)["newest_run"] is None


@pytest.mark.asyncio
async def test_newest_run_of_one_run(authed_app, client):
    _app, factory = authed_app
    rec, [run] = await _recording(factory, runs=["completed"])

    body = (await client.get("/api/recordings")).json()

    assert _item(body, rec)["newest_run"] == {"id": str(run), "status": "completed", "parked": False}


@pytest.mark.asyncio
async def test_newest_run_of_two_runs_is_the_later_one(authed_app, client):
    _app, factory = authed_app
    rec, [first, second] = await _recording(factory, runs=["completed", "running"])

    body = (await client.get("/api/recordings")).json()

    item = _item(body, rec)
    assert item["newest_run"] == {"id": str(second), "status": "running", "parked": False}
    assert first != second


@pytest.mark.asyncio
async def test_single_read_carries_newest_run(authed_app, client):
    _app, factory = authed_app
    rec, [_first, second] = await _recording(factory, runs=["completed", "failed"])

    body = (await client.get(f"/api/recordings/{rec}")).json()

    assert body["newest_run"] == {"id": str(second), "status": "failed", "parked": False}


@pytest.mark.asyncio
async def test_a_page_of_25_rows_reads_newest_runs_in_one_query(authed_app, client):
    """One statement reads the tasks for the whole page, and a page of 25
    costs as many statements as a page of 1."""
    from sqlalchemy import event

    _app, factory = authed_app
    for n in range(25):
        await _recording(factory, runs=["completed", "failed"], listed_at=T0 + timedelta(hours=n))
    engine = factory.kw["bind"]

    async def _count(limit: int) -> tuple[int, int]:
        statements: list[str] = []

        def _on(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _on)
        try:
            r = await client.get("/api/recordings", params={"limit": limit})
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _on)
        assert r.status_code == 200, r.text
        assert len(r.json()["items"]) == limit
        assert all(i["newest_run"]["status"] == "failed" for i in r.json()["items"])
        tasks = [s for s in statements if re.search(r"\bFROM\s+tasks\b", s)]
        return len(tasks), len(statements)

    tasks_25, total_25 = await _count(25)
    tasks_1, total_1 = await _count(1)
    assert tasks_25 == 1
    assert total_25 == total_1


@pytest.mark.asyncio
async def test_recording_id_filter_lists_only_that_recording(authed_app, client):
    """The Library's live lookup by the recording an event names: a run that
    is gone (a cancelled rerun) can no longer be looked up by its own id."""
    _app, factory = authed_app
    rec, _ = await _recording(factory, runs=["completed"])
    other, _ = await _recording(factory, runs=["completed"], listed_at=T0 + timedelta(hours=1))

    body = (await client.get("/api/recordings", params={"recording_id": str(rec)})).json()

    assert [i["id"] for i in body["items"]] == [str(rec)]
    assert body["total"] == 1
    both = (await client.get(
        "/api/recordings", params=[("recording_id", str(rec)), ("recording_id", str(other))],
    )).json()
    assert sorted(i["id"] for i in both["items"]) == sorted([str(rec), str(other)])


@pytest.mark.asyncio
async def test_a_parked_failed_rerun_lists_the_restored_recording_with_the_failed_run(
    authed_app, client, tmp_path, monkeypatch,
):
    """What the row and the page agree on: the content is the previous
    version (its run, its state), and the newest run failed."""
    from tests.test_rerun_lifecycle import _fail_a_rerun_from_transcription

    _factory, _root, rec_id, run_id, before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )

    body = (await client.get("/api/recordings")).json()

    item = _item(body, rec_id)
    assert item["source_task_id"] == str(before["first_id"])
    assert item["state"] == "complete"
    assert item["newest_run"] == {"id": str(run_id), "status": "failed", "parked": True}
    # A failed rerun does not make the recording New again.
    assert item["seen_at"] is not None


@pytest.mark.asyncio
async def test_a_failed_run_that_is_no_rerun_is_not_parked(authed_app, client):
    """A first run failed and the recording lost its pointer: the run is
    newest and failed, and is not the pointer, yet nothing was parked. The
    row must not read as a failed reprocessing."""
    from vts.db.models import Recording

    _app, factory = authed_app
    rec, [run] = await _recording(factory, runs=["failed"])
    async with factory() as session:
        (await session.get(Recording, rec)).source_task_id = None
        await session.commit()

    item = _item((await client.get("/api/recordings")).json(), rec)

    assert item["source_task_id"] is None
    assert item["newest_run"] == {"id": str(run), "status": "failed", "parked": False}


@pytest.mark.asyncio
async def test_processing_rows_carry_their_recording(authed_app, client):
    """The Processing list keeps one row per recording by `recording_id`:
    the list the page asks for and the single read it inserts from both carry
    it."""
    from tests.test_task_status_events import _CapturingRedis

    app, factory = authed_app
    app.state.redis = _CapturingRedis()
    rec, [_first, second] = await _recording(factory, runs=["completed", "failed"])

    listed = (await client.get("/api/tasks", params={"view": "processing"})).json()
    single = (await client.get(f"/api/tasks/{second}")).json()

    assert [(t["id"], t["recording_id"]) for t in listed] == [(str(second), str(rec))]
    assert single["recording_id"] == str(rec)


async def _other_users_recording(factory) -> tuple[uuid.UUID, uuid.UUID]:
    from vts.db.models import User

    other = uuid.uuid4()
    async with factory() as session:
        session.add(User(id=other, username=f"other-{other.hex[:6]}"))
        await session.commit()
    from vts.db.models import Recording
    from vts.db.repo import Repo

    async with factory() as session:
        task = await Repo(session).create_task(
            user_id=other, source_url="https://example.com/o", options={}, artifact_dir="/tmp/o",
        )
        recording = await session.get(Recording, task.recording_id)
        recording.listed_at = T0
        await session.commit()
        return other, recording.id


@pytest.mark.asyncio
async def test_recording_id_filter_cannot_reach_another_users_recording(authed_app, client):
    _app, factory = authed_app
    own, _ = await _recording(factory, runs=["completed"])
    _other, theirs = await _other_users_recording(factory)

    body = (await client.get(
        "/api/recordings", params=[("recording_id", str(theirs)), ("recording_id", str(own))],
    )).json()

    assert [i["id"] for i in body["items"]] == [str(own)]
    assert body["total"] == 1


@pytest.mark.asyncio
async def test_recording_id_filter_honours_as_user(authed_app, client):
    """An admin acting as another user sees that user's recording by id, and
    not their own."""
    from vts.services.auth import AuthenticatedUser, require_user

    app, factory = authed_app
    own, _ = await _recording(factory, runs=["completed"])
    other, theirs = await _other_users_recording(factory)

    async def _admin_acting_as_other() -> AuthenticatedUser:
        return AuthenticatedUser(
            id=str(other), username="other", requested_by="admin@example.com",
            is_admin=True, acting_as="other",
        )

    app.dependency_overrides[require_user] = _admin_acting_as_other
    body = (await client.get(
        "/api/recordings",
        params=[("as_user", "other"), ("recording_id", str(theirs)), ("recording_id", str(own))],
    )).json()

    assert [i["id"] for i in body["items"]] == [str(theirs)]
    assert body["total"] == 1
