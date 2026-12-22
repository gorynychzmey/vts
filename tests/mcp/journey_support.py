"""Shared set-up of the MCP user journeys (tests/mcp/test_journey_*.py).

A journey drives the REAL registered tools through fastmcp's in-process client,
against the real test Postgres and the real Repo. Only two things are stood in
for, because they are outside the product's own code:

* authentication: the caller is always the same user;
* the worker: a journey moves a run through its states itself (`Worker`) and
  writes the results where the pipeline writes them, with the Repo setters the
  pipeline uses.

Nothing here knows what a tool returns. Each journey asserts that itself.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastmcp import Client
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests._db import ensure_pgvector, make_test_engine
from tests.mcp.conftest import FakeRedisWithPubSub
from vts.core.config import Settings
from vts.db.base import Base
from vts.db.models import RecordingState, TaskStatus, User
from vts.db.repo import Repo

from tests.conftest import _TEST_USER_ID

USER_ID = uuid.UUID(_TEST_USER_ID)


@dataclass
class JourneyUser:
    id: str = str(USER_ID)
    username: str = "journey"


class JourneyRedis(FakeRedisWithPubSub):
    """The pub/sub of the fake, plus the few plain commands submit uses."""

    async def set(self, *_a, **_k):
        return None

    async def delete(self, *_a, **_k):
        return 0

    async def exists(self, *_a, **_k):
        return 0

    async def aclose(self):
        pass


@pytest.fixture
async def factory():
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    f = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with f() as s:
        s.add(User(id=USER_ID, username="journey"))
        await s.commit()
    yield f
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
def client(factory, tmp_path, monkeypatch):
    """The real server's tools, with only authentication, the redis connection
    and the artifacts directory replaced."""
    import vts.mcp.tools_registry.recordings as rec_mod
    import vts.mcp.tools_registry.search as search_mod
    import vts.mcp.tools_registry.tasks as tasks_mod
    from vts.mcp import tools as tools_mod
    from vts.mcp.server import build_mcp_server

    settings = Settings(artifacts_root=tmp_path / "artifacts")
    redis = JourneyRedis()

    async def _auth(_session):
        return JourneyUser(), settings

    for mod in (tasks_mod, rec_mod, search_mod):
        monkeypatch.setattr(mod, "mcp_authenticate", _auth)
        monkeypatch.setattr(mod, "get_db_session_factory", lambda: factory)
    monkeypatch.setattr(tasks_mod, "make_redis", lambda _url: redis)
    # reprocess_recording imports it at call time.
    monkeypatch.setattr("vts.services.redis_client.make_redis", lambda _url: redis)
    # The wait re-checks the database this often when no event arrives.
    monkeypatch.setattr(tools_mod, "_WAIT_POLL_INTERVAL_SECONDS", 0.05)
    return Client(build_mcp_server())


class Worker:
    """The pipeline, played by the test: moves a run and writes its results."""

    def __init__(self, factory, root: Path) -> None:
        self.factory = factory
        self.root = root

    async def set_status(self, task_id: uuid.UUID, status: TaskStatus, *, error: str | None = None) -> None:
        async with self.factory() as session:
            repo = Repo(session)
            task = await repo.get_task_for_user(USER_ID, task_id)
            task.status = status
            task.error_message = error
            recording = await repo.recording_for_task(task_id)
            if status == TaskStatus.completed:
                recording.state = RecordingState.complete
            await session.commit()

    async def write_results(
        self,
        task_id: uuid.UUID,
        *,
        transcript: str,
        results: dict[tuple[str, str], str],
        structured: dict | None = None,
    ) -> None:
        """Write the transcript and the prompt results the way a finished run
        leaves them: files in the recording's directory, their paths on the
        recording, the results indexed in `prompt_results`."""
        import json

        async with self.factory() as session:
            repo = Repo(session)
            task = await repo.get_task_for_user(USER_ID, task_id)
            # What finishing a run does first: the recording follows this run.
            await repo.upsert_recording_for_task(task)
            out = Path(task.artifact_dir) / "outputs"
            out.mkdir(parents=True, exist_ok=True)
            transcript_file = out / "transcript.txt"
            transcript_file.write_text(transcript, encoding="utf-8")
            if structured is not None:
                (out / "transcript.json").write_text(json.dumps(structured), encoding="utf-8")
            entries: list[dict] = []
            summary_path = None
            for (source, ident), text in results.items():
                path = out / f"{source}-{ident}.md"
                path.write_text(text, encoding="utf-8")
                entries.append({"source": source, "id": ident, "path": str(path)})
                if (source, ident) == ("system", "summary"):
                    summary_path = str(path)
            await repo.set_task_content(
                task, transcript_path=str(transcript_file),
                **({"summary_path": summary_path} if summary_path else {}),
            )
            await repo.set_task_prompt_results(task, entries)
            await session.commit()

    async def add_result(self, task_id: uuid.UUID, source: str, ident: str, text: str) -> None:
        """One more prompt result of a run, next to the ones already there (a
        run that reruns only some prompts keeps the others)."""
        async with self.factory() as session:
            repo = Repo(session)
            task = await repo.get_task_for_user(USER_ID, task_id)
            recording = await repo.recording_for_task(task_id)
            path = Path(task.artifact_dir) / "summary" / "results" / f"{source}__{ident}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            kept = [e for e in recording.prompt_results
                    if (e.get("source"), e.get("id")) != (source, ident)]
            await repo.set_task_prompt_results(
                task, kept + [{"source": source, "id": ident, "path": str(path)}],
            )
            await session.commit()
