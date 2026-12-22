"""The queue positions endpoint names the caller's own tasks only."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_task_deliveries_api import TEST_USER_ID
from vts.db.models import Task, TaskStatus, User


class _NoCache:
    async def get(self, _key):
        return None

    async def setex(self, *_args):
        return None


@pytest.mark.asyncio
async def test_only_own_tasks_with_their_place_in_the_whole_queue(client, authed_app):
    app, factory = authed_app
    app.state.redis = _NoCache()
    now = datetime.now(timezone.utc)
    stranger, own = User(id=uuid.uuid4(), username="stranger"), []
    async with factory() as session:
        session.add(stranger)
        await session.flush()
        for age, user_id in ((3, stranger.id), (2, TEST_USER_ID), (1, stranger.id), (0, TEST_USER_ID)):
            task = Task(
                id=uuid.uuid4(), user_id=user_id, source_url="http://x", options={},
                artifact_dir="/tmp/x", status=TaskStatus.queued,
                created_at=now - timedelta(minutes=age),
            )
            session.add(task)
            if user_id == TEST_USER_ID:
                own.append(str(task.id))
        await session.commit()

    resp = await client.get("/api/tasks/queue-positions")

    assert resp.status_code == 200, resp.text
    assert resp.json() == {own[0]: 2, own[1]: 4}
