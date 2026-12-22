"""Resume withdraws the requests still pending against a task (vts-gouq).

`admit` checks the cancel flag before anything else and sends the task
straight to `canceled` without starting it, so a resume that left a stale
flag behind read as a silent delete.
"""

from __future__ import annotations

import uuid

import pytest

from vts.db.models import Step, StepStatus, Task, TaskStatus
from vts.db.repo import Repo


class _FakeRedis:
    """Async Redis stub covering the flag surface RedisBus touches here."""

    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        self.published: list[tuple[str, str]] = []

    async def publish(self, channel, message) -> int:
        self.published.append((channel, message))
        return 0

    async def get(self, key):
        return self.store.get(key)

    async def setex(self, key, ttl, value) -> None:
        if isinstance(value, str):
            value = value.encode("utf-8")
        self.store[key] = value

    async def set(self, key, value, ex=None) -> bool:
        if isinstance(value, str):
            value = value.encode("utf-8")
        self.store[key] = value
        return True

    async def exists(self, key) -> int:
        return 1 if key in self.store else 0

    async def delete(self, key) -> int:
        return 1 if self.store.pop(key, None) is not None else 0


_UID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")


async def _seed_task(factory, tmp_path: Path, status: TaskStatus) -> uuid.UUID:
    """A summary-selected task with completed summary steps and real artefacts."""
    art = tmp_path / f"task-{status.value}"
    (art / "summary").mkdir(parents=True)
    (art / "summary" / "final.md").write_text("old summary")
    (art / "summary" / "window_1.txt").write_text("old window")
    async with factory() as s:
        task = Task(
            id=uuid.uuid4(),
            user_id=_UID,
            source_url="x",
            artifact_dir=str(art),
            status=status,
            options={"prompts": [{"source": "system", "id": "summary"}]},
        )
        s.add(task)
        await s.flush()
        repo = Repo(s)
        await repo.upsert_recording_for_task(task)
        await repo.set_task_content(task, summary_path=str(art / "summary" / "final.md"))
        for name in ("download", "merge_transcript", "summarize_windows", "summarize_final"):
            s.add(Step(task_id=task.id, name=name, status=StepStatus.completed))
        await s.commit()
        return task.id


@pytest.mark.asyncio
async def test_resume_withdraws_the_cancel_and_pause_flags(
    client, authed_app, tmp_path
):
    """A paused task carrying a cancel flag died on resume with nothing in the
    log but "skipping canceled task before start"; resume clears both flags.

    A restart flag an older release left in Redis is a key nobody reads now:
    resume neither fails on it nor is changed by it."""
    app, factory = authed_app
    fake = _FakeRedis()
    app.state.redis = fake
    task_id = await _seed_task(factory, tmp_path, TaskStatus.paused)

    from vts.core.config import Settings
    from vts.services.redis_bus import RedisBus

    bus = RedisBus(fake, Settings(redis_url="redis://fake:6379/0"))  # type: ignore[arg-type]
    await bus.request_pause(task_id)
    await bus.request_cancel(task_id)
    # Left by an older release; expires on its own TTL.
    await fake.set(f"{bus.settings.redis_prefix}task:{task_id}:restart", "1", ex=60)

    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(task_id)]})
    assert resp.status_code == 200
    assert resp.json()["results"][str(task_id)] == "queued"

    assert await bus.is_cancel_requested(task_id) is False, (
        "a stale cancel flag makes admit discard the task the user just resumed"
    )
    async with factory() as s:
        # The pause flag was up: a worker still has the run, and goes on.
        assert (await s.get(Task, task_id)).status == TaskStatus.running
    assert await bus.is_pause_requested(task_id) is False
