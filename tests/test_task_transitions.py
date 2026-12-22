import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from _db import make_test_engine
from vts.api._helpers.serialization import can_pause_task, can_resume_task
from vts.api.schemas import PromptRef, TaskCreateRequest
from vts.db.base import Base
from vts.db.models import Task, TaskStatus
from vts.db.repo import Repo


def test_prompts_require_transcript_at_creation() -> None:
    """vts-7zi: prompts with transcript=false is refused at creation.

    With transcript=false the pipeline enables just `download`
    (processor.py:_is_step_enabled), so no summary step could ever run; the
    shape is unreachable because the API refuses to create it."""
    with pytest.raises(ValidationError, match="prompts require transcript"):
        TaskCreateRequest(
            url="https://example.com/x",
            transcript=False,
            prompts=[PromptRef(source="system", id="summary")],
        )


def test_can_pause_task_allows_queued_running_or_waiting() -> None:
    assert can_pause_task(TaskStatus.queued)
    assert can_pause_task(TaskStatus.running)
    assert can_pause_task(TaskStatus.waiting)
    assert not can_pause_task(TaskStatus.paused)
    assert not can_pause_task(TaskStatus.completed)
    assert not can_pause_task(TaskStatus.archived)
    assert not can_pause_task(TaskStatus.failed)
    assert not can_pause_task(TaskStatus.canceled)


def test_can_resume_task_allows_paused_or_failed() -> None:
    assert can_resume_task(TaskStatus.paused)
    assert can_resume_task(TaskStatus.failed)
    assert not can_resume_task(TaskStatus.queued)
    assert not can_resume_task(TaskStatus.running)
    assert not can_resume_task(TaskStatus.completed)
    assert not can_resume_task(TaskStatus.archived)
    assert not can_resume_task(TaskStatus.canceled)


def test_waiting_status_exists():
    from vts.db.models import TaskStatus

    assert TaskStatus.waiting.value == "waiting"


def test_summary_stages_are_real_pipeline_steps():
    # Drift guard: vts.mcp.tools._SUMMARY_STAGES names the steps whose *progress*
    # is reported via summary_progress_for_task; every one must be a step of the
    # real pipeline (DAG_STEPS, which holds `summarize_final` too), or a renamed
    # step would silently lose its progress.
    from vts.mcp.tools import _SUMMARY_STAGES
    from vts.pipeline.types import DAG_STEPS

    unknown = _SUMMARY_STAGES - set(DAG_STEPS)
    assert not unknown, (
        "_SUMMARY_STAGES (vts/mcp/tools.py) names steps that are not in "
        f"DAG_STEPS (vts/pipeline/types.py): {sorted(unknown)}."
    )


@pytest_asyncio.fixture
async def session() -> AsyncSession:
    engine = make_test_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as sess:
            yield sess
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


@pytest.mark.asyncio
async def test_requeue_running_tasks_includes_waiting(session):
    repo = Repo(session)
    user = await repo.get_or_create_user("requeue@example.com")
    await session.flush()

    waiting_task = Task(
        user_id=user.id, source_url="u1", status=TaskStatus.waiting,
        options={}, artifact_dir="/tmp/waiting",
    )
    running_task = Task(
        user_id=user.id, source_url="u2", status=TaskStatus.running,
        options={}, artifact_dir="/tmp/running",
    )
    queued_task = Task(
        user_id=user.id, source_url="u3", status=TaskStatus.queued,
        options={}, artifact_dir="/tmp/queued",
    )
    session.add_all([waiting_task, running_task, queued_task])
    await session.commit()

    requeued_ids = await repo.requeue_running_tasks()
    await session.commit()

    assert set(requeued_ids) == {waiting_task.id, running_task.id}

    await session.refresh(waiting_task)
    await session.refresh(running_task)
    await session.refresh(queued_task)
    assert waiting_task.status == TaskStatus.queued
    assert running_task.status == TaskStatus.queued
    assert queued_task.status == TaskStatus.queued


@pytest.mark.asyncio
async def test_transition_task_status_running_to_waiting(session):
    repo = Repo(session)
    user = await repo.get_or_create_user("trans@example.com")
    await session.flush()
    task = Task(
        user_id=user.id, source_url="u1", status=TaskStatus.running,
        options={}, artifact_dir="/tmp/t1",
    )
    session.add(task)
    await session.commit()

    changed = await repo.transition_task_status(
        task.id, [TaskStatus.running], TaskStatus.waiting
    )
    await session.commit()

    assert changed is True
    await session.refresh(task)
    assert task.status == TaskStatus.waiting


@pytest.mark.asyncio
async def test_transition_task_status_noop_on_canceled(session):
    repo = Repo(session)
    user = await repo.get_or_create_user("trans2@example.com")
    await session.flush()
    task = Task(
        user_id=user.id, source_url="u2", status=TaskStatus.canceled,
        options={}, artifact_dir="/tmp/t2",
    )
    session.add(task)
    await session.commit()

    changed = await repo.transition_task_status(
        task.id, [TaskStatus.running], TaskStatus.waiting
    )
    await session.commit()

    assert changed is False
    await session.refresh(task)
    assert task.status == TaskStatus.canceled
