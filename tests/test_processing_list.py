"""The Processing list: which runs the Processing tab shows (vts-6ybt)."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio

from tests.conftest import _TEST_USER_ID
from vts.db.models import Task, TaskStatus
from vts.db.repo import Repo
from vts.services.task_status import status_flags

USER_ID = uuid.UUID(_TEST_USER_ID)
PROCESSING = {"queued", "running", "waiting", "paused", "awaiting_input", "failed"}


class _FakeRedis:
    async def get(self, key):
        return None

    async def setex(self, key, ttl, value) -> None:
        return None


@pytest.fixture(autouse=True)
def _wire_redis(authed_app):
    app, _factory = authed_app
    app.state.redis = _FakeRedis()


@pytest_asyncio.fixture
def factory(authed_app):
    return authed_app[1]


async def _one_per_status(factory) -> dict[str, uuid.UUID]:
    """One run (with its recording) per TaskStatus value."""
    ids: dict[str, uuid.UUID] = {}
    async with factory() as s:
        repo = Repo(s)
        for status in TaskStatus:
            task = await repo.create_task(
                USER_ID, f"https://example.com/{status.value}", {}, "/tmp/x"
            )
            task.status = status
            ids[status.value] = task.id
        await s.commit()
    return ids


async def test_processing_lists_only_processing_statuses(client, factory):
    ids = await _one_per_status(factory)
    r = await client.get("/api/tasks?view=processing")
    assert r.status_code == 200
    by_id = {t["id"]: t["status"] for t in r.json()}
    assert set(by_id.values()) == PROCESSING
    assert len(by_id) == 6
    assert set(by_id) == {str(ids[s]) for s in PROCESSING}


async def test_processing_excludes_tasks_without_a_recording(client, factory):
    async with factory() as s:
        s.add(Task(
            id=uuid.uuid4(), user_id=USER_ID, source_url="https://example.com/legacy",
            status=TaskStatus.failed, artifact_dir="/tmp/x", recording_id=None,
        ))
        await s.commit()
    assert (await client.get("/api/tasks?view=processing")).json() == []
    assert len((await client.get("/api/tasks")).json()) == 1


async def test_processing_lists_the_unfinished_run_and_not_the_finished_one(client, factory):
    """A recording with a completed run and a queued one lists only the queued
    one: the completed run is not in a Processing status."""
    async with factory() as s:
        repo = Repo(s)
        first = await repo.create_task(USER_ID, "https://example.com/a", {}, "/tmp/x")
        first.status = TaskStatus.completed
        recording = await repo.recording_for_task(first.id)
        await s.flush()
        second = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
        await s.commit()
        second_id = second.id
    r = await client.get("/api/tasks?view=processing")
    assert [t["id"] for t in r.json()] == [str(second_id)]
    assert (await client.get("/api/tasks/count?view=processing")).json() == {"total": 1}


async def test_processing_count_matches_the_list(client, factory):
    await _one_per_status(factory)
    r = await client.get("/api/tasks/count?view=processing")
    assert r.json() == {"total": 6}
    assert (await client.get("/api/tasks/count")).json() == {"total": 9}


async def test_default_view_lists_every_status(client, factory):
    await _one_per_status(factory)
    r = await client.get("/api/tasks")
    assert len(r.json()) == 9
    r = await client.get("/api/tasks?view=all")
    assert len(r.json()) == 9


async def test_processing_still_applies_the_other_filters(client, factory):
    await _one_per_status(factory)
    r = await client.get("/api/tasks?view=processing&q=paused")
    assert [t["status"] for t in r.json()] == ["paused"]


async def test_unknown_view_is_rejected(client):
    assert (await client.get("/api/tasks?view=bogus")).status_code == 422


def test_status_flags_carry_in_processing():
    assert {s: f["in_processing"] for s, f in status_flags().items()} == {
        "queued": True, "running": True, "waiting": True, "paused": True,
        "awaiting_input": True, "failed": True,
        "completed": False, "canceled": False, "archived": False,
    }


async def test_awaiting_task_reports_unresolved_voices(client, factory, monkeypatch):
    async with factory() as s:
        repo = Repo(s)
        waiting = await repo.create_task(USER_ID, "https://example.com/w", {}, "/tmp/x")
        waiting.status = TaskStatus.awaiting_input
        waiting.awaiting_step = "match_speakers"
        running = await repo.create_task(USER_ID, "https://example.com/r", {}, "/tmp/x")
        running.status = TaskStatus.running
        await s.commit()
        waiting_id, running_id = waiting.id, running.id

    async def fake_view(repo, user_id, recording):
        return {"diarized": True, "speakers": [
            {"name": None, "is_noise": False},
            {"name": "Anna", "is_noise": False},
            {"name": None, "is_noise": True},
            {"name": None, "is_noise": False},
        ]}

    monkeypatch.setattr("vts.services.speaker_resolution.recording_speakers_view", fake_view)
    for url in ("/api/tasks?view=processing", "/api/tasks?view=processing&compact=true"):
        by_id = {t["id"]: t for t in (await client.get(url)).json()}
        assert by_id[str(waiting_id)]["unresolved_voices"] == 2
        assert by_id[str(running_id)]["unresolved_voices"] is None


async def test_single_task_payloads_carry_unresolved_voices(client, factory, monkeypatch):
    """A live row refresh reads GET /api/tasks/{id}; it must keep the "(N)"."""
    async with factory() as s:
        repo = Repo(s)
        waiting = await repo.create_task(USER_ID, "https://example.com/w", {}, "/tmp/x")
        waiting.status = TaskStatus.awaiting_input
        waiting.awaiting_step = "match_speakers"
        running = await repo.create_task(USER_ID, "https://example.com/r", {}, "/tmp/x")
        running.status = TaskStatus.running
        await s.commit()
        waiting_id, running_id = waiting.id, running.id

    async def fake_view(repo, user_id, recording):
        return {"diarized": True, "speakers": [
            {"name": None, "is_noise": False},
            {"name": None, "is_noise": False},
            {"name": None, "is_noise": False},
            {"name": "Anna", "is_noise": False},
        ]}

    monkeypatch.setattr(
        "vts.services.speaker_resolution.recording_speakers_view", fake_view
    )
    r = await client.get(f"/api/tasks/{waiting_id}")
    assert r.status_code == 200
    assert r.json()["unresolved_voices"] == 3
    r = await client.patch(f"/api/tasks/{waiting_id}", json={"display_name": "x"})
    assert r.json()["unresolved_voices"] == 3
    assert (await client.get(f"/api/tasks/{running_id}")).json()["unresolved_voices"] is None


async def _interleaved(factory) -> list[tuple[uuid.UUID, datetime, str]]:
    """Five runs, newest first, with finished ones between the processing ones:
    P1, H1, P2, H2, P3. Returns (id, created_at, status) in that order."""
    base = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    spec = [
        (TaskStatus.running, 50), (TaskStatus.completed, 40), (TaskStatus.paused, 30),
        (TaskStatus.canceled, 20), (TaskStatus.queued, 10),
    ]
    out = []
    async with factory() as s:
        repo = Repo(s)
        for i, (status, minutes) in enumerate(spec):
            task = await repo.create_task(USER_ID, f"https://example.com/k{i}", {}, "/tmp/x")
            task.status = status
            task.created_at = base + timedelta(minutes=minutes)
            out.append((task.id, task.created_at, status.value))
        await s.commit()
    return out


async def test_processing_pages_walk_over_hidden_rows_without_gap_or_repeat(client, factory):
    runs = await _interleaved(factory)
    visible = [str(i) for i, _ts, st in runs if st in PROCESSING]
    assert len(visible) == 3

    walked: list[str] = []
    cursor: dict[str, str] = {}
    for _ in range(5):
        r = await client.get(
            "/api/tasks", params={"view": "processing", "limit": 1, **cursor},
        )
        assert r.status_code == 200
        page = r.json()
        if not page:
            break
        assert len(page) == 1
        walked.append(page[0]["id"])
        cursor = {"before_ts": page[0]["created_at"], "before_id": page[0]["id"]}
    assert walked == visible


async def test_a_cursor_on_a_hidden_row_continues_with_the_next_processing_row(client, factory):
    """The page boundary can sit on a row that has since left Processing (the
    client still holds its cursor): the next page starts after it, in order."""
    runs = await _interleaved(factory)
    hidden_id, hidden_ts, hidden_status = runs[1]
    assert hidden_status == "completed"
    r = await client.get("/api/tasks", params={
        "view": "processing", "limit": 1,
        "before_ts": hidden_ts.isoformat(), "before_id": str(hidden_id),
    })
    assert [t["id"] for t in r.json()] == [str(runs[2][0])]

    # Newer side, the way the live list asks for rows above its first one.
    r = await client.get("/api/tasks", params={
        "view": "processing", "order": "asc",
        "after_ts": hidden_ts.isoformat(), "after_id": str(hidden_id),
    })
    assert [t["id"] for t in r.json()] == [str(runs[0][0])]
