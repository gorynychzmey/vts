"""The donor-clone fast path in `process_task`.

When another user already transcribed the same URL with the same options, the
task is satisfied by copying that result instead of re-running the pipeline.
The path had no tests, which mattered because two of its three outcomes are
error handling: a failed lookup and a failed clone must both fall back to the
normal pipeline rather than failing the task.

These drive the real `process_task` against a real Postgres session, as
test_process_task_deleted_midflight does.
"""
from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from _db import make_test_engine
from vts.db.base import Base
from vts.db.models import Task, TaskStatus, User
from vts.pipeline.context import PipelineContext
from vts.pipeline.processor import TaskProcessor


class _CapturingBus:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def publish_event(self, **kwargs) -> None:
        self.events.append(kwargs)

    async def clear_pause_request(self, task_id) -> None:
        return None

    async def is_pause_requested(self, task_id) -> bool:
        return False


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        features_donor_clone=True,
        metrics_enabled=False,
        metrics_jsonl_path=None,
        services_database_write_throttle_ms=0,
        timezone=None,
    )


async def _make_engine_and_task(tmp_path: Path):
    engine = make_test_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    uid = uuid.uuid4()
    tid = uuid.uuid4()
    artifact = tmp_path / "task"
    (artifact / "logs").mkdir(parents=True, exist_ok=True)
    async with session_factory() as session:
        session.add(User(id=uid, username="u"))
        session.add(
            Task(
                id=tid,
                user_id=uid,
                source_url="http://x/v",
                status=TaskStatus.queued,
                options={},
                artifact_dir=str(artifact),
            )
        )
        await session.commit()
    return engine, session_factory, tid


def _make_processor(session_factory, bus) -> TaskProcessor:
    proc = TaskProcessor.__new__(TaskProcessor)
    proc.session_factory = session_factory
    proc.bus = bus
    proc.settings = _settings()
    proc._task_metrics = {}
    proc._task_n_ctx = {}
    ctx = PipelineContext.__new__(PipelineContext)
    ctx.session_factory = session_factory
    ctx.bus = bus
    ctx.settings = proc.settings
    proc._ctx = ctx
    return proc


def _statuses(bus: _CapturingBus) -> list[str]:
    return [
        e.get("data", {}).get("status")
        for e in bus.events
        if e.get("event") == "task_status"
    ]


@pytest.mark.asyncio
async def test_successful_clone_completes_without_running_any_step(
    tmp_path, monkeypatch
) -> None:
    """The whole point of the fast path: no pipeline step may run."""
    _engine, session_factory, tid = await _make_engine_and_task(tmp_path)
    bus = _CapturingBus()
    proc = _make_processor(session_factory, bus)

    donor = SimpleNamespace(id=uuid.uuid4())

    async def _find_donor(self, **kwargs):
        return donor

    monkeypatch.setattr("vts.db.repo.Repo.find_completed_donor", _find_donor)

    cloned: list = []

    async def _clone(self, session, repo, task, found_donor):
        cloned.append(found_donor)

    monkeypatch.setattr(TaskProcessor, "_clone_from_donor", _clone)

    ran: list = []

    async def _run_step(self, *a, **kw):
        ran.append(a)

    monkeypatch.setattr(TaskProcessor, "_run_step", _run_step)

    await proc.process_task(tid)

    assert cloned == [donor]
    assert ran == [], "the donor path must short-circuit before any step runs"
    assert _statuses(bus) == [TaskStatus.completed.value]


@pytest.mark.asyncio
async def test_donor_lookup_failure_falls_back_to_the_pipeline(
    tmp_path, monkeypatch
) -> None:
    """A broken lookup must not fail the task — it is an optimisation."""
    _engine, session_factory, tid = await _make_engine_and_task(tmp_path)
    bus = _CapturingBus()
    proc = _make_processor(session_factory, bus)

    async def _boom(self, **kwargs):
        raise RuntimeError("donor lookup exploded")

    monkeypatch.setattr("vts.db.repo.Repo.find_completed_donor", _boom)
    monkeypatch.setattr(
        "vts.pipeline.processor.build_dag_steps", lambda opts: ["download"]
    )

    ran: list = []

    async def _run_step(self, session, repo, task_id, user_id, step_name, *a, **kw):
        ran.append(step_name)

    monkeypatch.setattr(TaskProcessor, "_run_step", _run_step)

    async def _noop_push(session, user_id, payload) -> None:
        return None

    monkeypatch.setattr(proc._ctx, "send_push_safe", _noop_push)

    await proc.process_task(tid)

    assert ran == ["download"], "pipeline must still run when the lookup fails"
    assert TaskStatus.failed.value not in _statuses(bus)
    assert _statuses(bus)[-1] == TaskStatus.completed.value


@pytest.mark.asyncio
async def test_clone_failure_rolls_back_and_falls_back_to_the_pipeline(
    tmp_path, monkeypatch
) -> None:
    """A half-applied clone must be rolled back, then the task runs normally.

    This is the subtle one: the clone writes through the same session, so a
    failure mid-way leaves it dirty. Without the rollback the fallback would
    run on top of a partially cloned task.
    """
    _engine, session_factory, tid = await _make_engine_and_task(tmp_path)
    bus = _CapturingBus()
    proc = _make_processor(session_factory, bus)

    donor = SimpleNamespace(id=uuid.uuid4())

    async def _find_donor(self, **kwargs):
        return donor

    monkeypatch.setattr("vts.db.repo.Repo.find_completed_donor", _find_donor)

    async def _clone_boom(self, session, repo, task, found_donor):
        # Dirty the session the way a real half-applied clone would, so the
        # rollback has something to undo. Without it this test passes even if
        # the rollback is deleted.
        task.source_title = "HALF-CLONED"
        raise RuntimeError("clone exploded halfway")

    monkeypatch.setattr(TaskProcessor, "_clone_from_donor", _clone_boom)
    monkeypatch.setattr(
        "vts.pipeline.processor.build_dag_steps", lambda opts: ["download"]
    )

    ran: list = []

    async def _run_step(self, session, repo, task_id, user_id, step_name, *a, **kw):
        ran.append(step_name)

    monkeypatch.setattr(TaskProcessor, "_run_step", _run_step)

    async def _noop_push(session, user_id, payload) -> None:
        return None

    monkeypatch.setattr(proc._ctx, "send_push_safe", _noop_push)

    await proc.process_task(tid)

    assert ran == ["download"], "pipeline must run after a failed clone"
    assert TaskStatus.failed.value not in _statuses(bus)
    assert _statuses(bus)[-1] == TaskStatus.completed.value

    # The half-applied write must not have survived: the fallback pipeline has
    # to start from the task as it was, not from a partially cloned one.
    async with session_factory() as check:
        row = await check.get(Task, tid)
        assert row is not None
        assert row.source_title != "HALF-CLONED", (
            "partial clone leaked into the task — the rollback did not happen"
        )


@pytest.mark.asyncio
async def test_a_clone_whose_commit_answer_is_lost_does_not_run_again(
    tmp_path, monkeypatch
) -> None:
    """The commit went through and only its answer was lost (vts-2la1)."""
    _engine, session_factory, tid = await _make_engine_and_task(tmp_path)
    bus = _CapturingBus()
    proc = _make_processor(session_factory, bus)

    async def _find_donor(self, **kwargs):
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr("vts.db.repo.Repo.find_completed_donor", _find_donor)

    async def _clone(self, session, repo, task, found_donor):
        await repo.set_task_status(task, TaskStatus.completed)
        commit = session.commit

        async def _commit() -> None:
            session.commit = commit
            await commit()
            raise ConnectionError("connection lost during commit")

        session.commit = _commit

    monkeypatch.setattr(TaskProcessor, "_clone_from_donor", _clone)
    ran: list = []

    async def _run_step(self, *a, **kw):
        ran.append(a)

    monkeypatch.setattr(TaskProcessor, "_run_step", _run_step)

    await proc.process_task(tid)

    assert ran == []
    assert _statuses(bus) == [TaskStatus.completed.value]
    async with session_factory() as check:
        assert (await check.get(Task, tid)).status == TaskStatus.completed


@pytest.mark.asyncio
async def test_feature_flag_off_skips_the_lookup_entirely(
    tmp_path, monkeypatch
) -> None:
    """With the flag off the donor query must not even be issued."""
    _engine, session_factory, tid = await _make_engine_and_task(tmp_path)
    bus = _CapturingBus()
    proc = _make_processor(session_factory, bus)
    proc.settings.features_donor_clone = False
    proc._ctx.settings = proc.settings

    looked_up: list = []

    async def _find_donor(self, **kwargs):
        looked_up.append(kwargs)
        return None

    monkeypatch.setattr("vts.db.repo.Repo.find_completed_donor", _find_donor)
    monkeypatch.setattr(
        "vts.pipeline.processor.build_dag_steps", lambda opts: ["download"]
    )

    async def _run_step(self, *a, **kw):
        return None

    monkeypatch.setattr(TaskProcessor, "_run_step", _run_step)

    async def _noop_push(session, user_id, payload) -> None:
        return None

    monkeypatch.setattr(proc._ctx, "send_push_safe", _noop_push)

    await proc.process_task(tid)

    assert looked_up == [], "donor lookup ran despite features_donor_clone=False"


@pytest.mark.asyncio
async def test_clone_fills_the_clone_recording_with_requested_content(
    tmp_path, monkeypatch
) -> None:
    """A cloned task must end with a complete, listed, remapped recording (vts-lzad).

    The donor has a summary, one user prompt result the clone requested and one
    it did not. Only the requested entry may carry over, with its path moved
    into the clone's directory.
    """
    from tests._db import ensure_pgvector
    from vts.db.models import RecordingState
    from vts.db.repo import Repo

    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    donor_user, clone_user = uuid.uuid4(), uuid.uuid4()
    donor_dir = tmp_path / "donor"
    clone_dir = tmp_path / "clone"
    (donor_dir / "outputs").mkdir(parents=True)
    (donor_dir / "outputs" / "transcript.txt").write_text("hello")
    (donor_dir / "outputs" / "summary.md").write_text("sum")
    (donor_dir / "outputs" / "wanted.md").write_text("w")
    (donor_dir / "outputs" / "unwanted.md").write_text("u")
    (donor_dir / "outputs" / "redacted_transcript.txt").write_text("r")

    wanted = {"source": "user", "id": "p-wanted", "name": "Wanted",
              "path": str(donor_dir / "outputs" / "wanted.md"), "status": "done"}
    unwanted = {"source": "user", "id": "p-unwanted", "name": "Unwanted",
                "path": str(donor_dir / "outputs" / "unwanted.md"), "status": "done"}
    # Requested by the clone, but the donor never produced its file.
    missing = {"source": "user", "id": "p-missing", "name": "Missing",
               "path": str(donor_dir / "outputs" / "missing.md"), "status": "done"}

    async with session_factory() as session:
        session.add(User(id=donor_user, username="donor"))
        session.add(User(id=clone_user, username="clone"))
        await session.commit()
        repo = Repo(session)
        donor = await repo.create_task(
            user_id=donor_user, source_url="http://x/v", options={},
            artifact_dir=str(donor_dir),
        )
        await repo.set_task_content(
            donor,
            transcript_path=str(donor_dir / "outputs" / "transcript.txt"),
            summary_path=str(donor_dir / "outputs" / "summary.md"),
        )
        await repo.set_task_prompt_results(donor, [wanted, unwanted, missing])
        await repo.set_task_status(donor, TaskStatus.completed)
        clone = await repo.create_task(
            user_id=clone_user, source_url="http://x/v",
            options={"prompts": [{"source": "user", "id": "p-wanted"},
                                 {"source": "user", "id": "p-missing"}]},
            artifact_dir=str(clone_dir),
        )
        await session.commit()
        task_id = clone.id
        await session.refresh(donor, attribute_names=["steps"])

    reindexed: list = []

    async def _reindex(session, task, settings):
        reindexed.append(task.id)
        return 0

    monkeypatch.setattr("vts.pipeline.processor.reindex_task", _reindex)

    proc = _make_processor(session_factory, _CapturingBus())
    async with session_factory() as session:
        repo = Repo(session)
        task = await session.get(Task, task_id)
        donor_row = await session.get(Task, donor.id)
        await session.refresh(donor_row, attribute_names=["steps"])
        await proc._clone_from_donor(session, repo, task, donor_row)
        await session.commit()

    async with session_factory() as session:
        repo = Repo(session)
        rec = await repo.recording_for_task(task_id)
        assert rec is not None
        assert rec.state == RecordingState.complete
        assert rec.summary_path == str(clone_dir / "outputs" / "summary.md")
        assert rec.transcript_path == str(clone_dir / "outputs" / "transcript.txt")
        assert rec.redacted_path == str(clone_dir / "outputs" / "redacted_transcript.txt")
        assert rec.prompt_results == [
            {**wanted, "path": str(clone_dir / "outputs" / "wanted.md")}
        ]
        listed = await repo.list_recordings(clone_user)
        assert [r.id for r in listed] == [rec.id]
    assert reindexed == [task_id]
    await engine.dispose()


@pytest.mark.asyncio
async def test_clone_sets_recording_derived_fields_without_indexing(tmp_path) -> None:
    """The clone must not rely on reindex_task for the recording's derived fields.

    reindex_task returns early when embeddings are off, so the clone has to call
    upsert_recording_for_task itself: title from the donor, duration from the
    cloned segments; the prompt results are the kept entries (vts-lzad).
    """
    from tests._db import ensure_pgvector
    from vts.db.models import AsrSegment
    from vts.db.repo import Repo

    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    donor_user, clone_user = uuid.uuid4(), uuid.uuid4()
    donor_dir = tmp_path / "donor"
    clone_dir = tmp_path / "clone"
    (donor_dir / "outputs").mkdir(parents=True)
    (donor_dir / "outputs" / "transcript.txt").write_text("hello")
    (donor_dir / "outputs" / "wanted.md").write_text("w")
    wanted = {"source": "user", "id": "p-wanted", "name": "Wanted",
              "path": str(donor_dir / "outputs" / "wanted.md"), "status": "done"}

    async with session_factory() as session:
        session.add(User(id=donor_user, username="donor"))
        session.add(User(id=clone_user, username="clone"))
        await session.commit()
        repo = Repo(session)
        donor = await repo.create_task(
            user_id=donor_user, source_url="http://x/v", options={},
            artifact_dir=str(donor_dir), source_title="Donor title",
        )
        await repo.set_task_content(
            donor, transcript_path=str(donor_dir / "outputs" / "transcript.txt")
        )
        await repo.set_task_prompt_results(donor, [wanted])
        session.add_all([
            AsrSegment(recording_id=donor.recording_id, task_id=donor.id,
                       segment_index=0, start_sec=0.0, end_sec=10.0, text="a"),
            AsrSegment(recording_id=donor.recording_id, task_id=donor.id,
                       segment_index=1, start_sec=10.0, end_sec=42.5, text="b"),
        ])
        await repo.set_task_status(donor, TaskStatus.completed)
        clone = await repo.create_task(
            user_id=clone_user, source_url="http://x/v",
            options={"prompts": [{"source": "user", "id": "p-wanted"}]},
            artifact_dir=str(clone_dir),
        )
        await session.commit()
        task_id, donor_id = clone.id, donor.id

    # _settings() has no embedding_model, so the real reindex_task is a no-op.
    proc = _make_processor(session_factory, _CapturingBus())
    async with session_factory() as session:
        repo = Repo(session)
        task = await session.get(Task, task_id)
        donor_row = await session.get(Task, donor_id)
        await session.refresh(donor_row, attribute_names=["steps"])
        await proc._clone_from_donor(session, repo, task, donor_row)
        await session.commit()

    async with session_factory() as session:
        rec = await Repo(session).recording_for_task(task_id)
        assert rec is not None
        assert rec.title == "Donor title"
        assert rec.duration_sec == 42.5
        assert rec.prompt_results == [
            {**wanted, "path": str(clone_dir / "outputs" / "wanted.md")}
        ]
    await engine.dispose()


@pytest.mark.asyncio
async def test_a_donor_whose_recording_has_no_transcript_is_not_cloned(tmp_path) -> None:
    """The donor's content is on its recording; an empty one must not produce
    an empty "completed" clone. Raising sends the task down the pipeline."""
    from tests._db import ensure_pgvector
    from vts.db.repo import Repo

    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    donor_user, clone_user = uuid.uuid4(), uuid.uuid4()
    donor_dir = tmp_path / "donor"
    (donor_dir / "outputs").mkdir(parents=True)
    (donor_dir / "outputs" / "transcript.txt").write_text("hello")
    async with session_factory() as session:
        session.add(User(id=donor_user, username="donor"))
        session.add(User(id=clone_user, username="clone"))
        await session.commit()
        repo = Repo(session)
        donor = await repo.create_task(
            user_id=donor_user, source_url="http://x/v", options={},
            artifact_dir=str(donor_dir),
        )
        # The file is on disk, but the recording does not name it.
        await repo.set_task_status(donor, TaskStatus.completed)
        clone = await repo.create_task(
            user_id=clone_user, source_url="http://x/v", options={},
            artifact_dir=str(tmp_path / "clone"),
        )
        await session.commit()
        task_id, donor_id = clone.id, donor.id

    proc = _make_processor(session_factory, _CapturingBus())
    async with session_factory() as session:
        repo = Repo(session)
        task = await session.get(Task, task_id)
        donor_row = await session.get(Task, donor_id)
        with pytest.raises(RuntimeError, match="no recording with a transcript"):
            await proc._clone_from_donor(session, repo, task, donor_row)
        assert task.status != TaskStatus.completed
    assert not (tmp_path / "clone" / "outputs" / "transcript.txt").exists()
    await engine.dispose()


@pytest.mark.asyncio
async def test_a_donor_run_whose_results_were_replaced_is_not_cloned(tmp_path) -> None:
    """The donor's recording holds the results of its CURRENT run (vts-6ybt).

    An older completed run matches by its own options, but the recording now
    carries a newer run's results, made with other options: cloning them
    would hand the asker results for options they did not ask for. Raising
    sends the task down the pipeline.
    """
    from tests._db import ensure_pgvector
    from vts.db.models import Recording
    from vts.db.repo import Repo

    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    donor_user, clone_user = uuid.uuid4(), uuid.uuid4()
    donor_dir = tmp_path / "donor"
    (donor_dir / "outputs").mkdir(parents=True)
    (donor_dir / "outputs" / "transcript.txt").write_text("hello")
    async with session_factory() as session:
        session.add(User(id=donor_user, username="donor"))
        session.add(User(id=clone_user, username="clone"))
        await session.commit()
        repo = Repo(session)
        donor = await repo.create_task(
            user_id=donor_user, source_url="http://x/v", options={},
            artifact_dir=str(donor_dir),
        )
        await repo.set_task_content(
            donor, transcript_path=str(donor_dir / "outputs" / "transcript.txt")
        )
        await repo.set_task_status(donor, TaskStatus.completed)
        recording = await session.get(Recording, donor.recording_id)
        rerun = await repo.create_task_for_recording(recording, {"language": "de"}, user_id=recording.user_id)
        recording.source_task_id = rerun.id
        rerun.status = TaskStatus.completed
        clone = await repo.create_task(
            user_id=clone_user, source_url="http://x/v", options={},
            artifact_dir=str(tmp_path / "clone"),
        )
        await session.commit()
        task_id, donor_id = clone.id, donor.id

    proc = _make_processor(session_factory, _CapturingBus())
    async with session_factory() as session:
        repo = Repo(session)
        task = await session.get(Task, task_id)
        donor_row = await session.get(Task, donor_id)
        with pytest.raises(RuntimeError, match="not its recording's current run"):
            await proc._clone_from_donor(session, repo, task, donor_row)
        assert task.status != TaskStatus.completed
    assert not (tmp_path / "clone" / "outputs" / "transcript.txt").exists()
    await engine.dispose()


# --- vts-6ybt final fix wave: a donor is a finished recording's current run ----


async def _fresh_factory():
    engine = make_test_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["superseded", "rerun_unfinished"])
async def test_the_donor_lookup_skips_a_run_its_recording_has_moved_past(tmp_path, case) -> None:
    """`superseded`: the recording was reprocessed since; its results are
    the newer run's, made under other options. `rerun_unfinished`: a rerun of
    the recording is under way and is replacing its files."""
    from vts.db.models import Recording
    from vts.db.repo import Repo

    engine, session_factory = await _fresh_factory()
    owner, asker = uuid.uuid4(), uuid.uuid4()
    options = {"language": "en", "transcript": True}
    async with session_factory() as session:
        session.add_all([User(id=owner, username="owner"), User(id=asker, username="asker")])
        await session.commit()
        repo = Repo(session)
        donor = await repo.create_task(
            user_id=owner, source_url="http://x/v", options=dict(options),
            artifact_dir=str(tmp_path / "donor"),
        )
        donor.status = TaskStatus.completed
        recording = await session.get(Recording, donor.recording_id)
        rerun = await repo.create_task_for_recording(
            recording, {"language": "de", "transcript": True}, user_id=owner,
        )
        if case == "superseded":
            rerun.status = TaskStatus.completed
            recording.source_task_id = rerun.id
        await session.commit()

        found = await repo.find_completed_donor(
            source_url="http://x/v", options=dict(options), exclude_user_id=asker,
        )

    assert found is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_a_clone_copies_neither_the_donors_versions_nor_its_rerun_logs(tmp_path) -> None:
    from vts.db.repo import Repo

    engine, session_factory = await _fresh_factory()
    donor_user, clone_user = uuid.uuid4(), uuid.uuid4()
    donor_dir = tmp_path / "donor"
    clone_dir = tmp_path / "clone"
    rerun_log = f"{uuid.uuid4()}.log"
    for rel, content in {
        "outputs/transcript.txt": "hello",
        "logs/task.log": "first run",
        f"logs/{rerun_log}": "a rerun of the donor",
        "versions/001-20261201T000000/manifest.json": "{}",
        "versions/001-20261201T000000/outputs/transcript.txt": "older words",
    }.items():
        (donor_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (donor_dir / rel).write_text(content)
    (clone_dir / "logs").mkdir(parents=True)

    async with session_factory() as session:
        session.add_all([User(id=donor_user, username="donor"), User(id=clone_user, username="clone")])
        await session.commit()
        repo = Repo(session)
        donor = await repo.create_task(
            user_id=donor_user, source_url="http://x/v", options={}, artifact_dir=str(donor_dir),
        )
        await repo.set_task_content(donor, transcript_path=str(donor_dir / "outputs/transcript.txt"))
        await repo.set_task_status(donor, TaskStatus.completed)
        clone = await repo.create_task(
            user_id=clone_user, source_url="http://x/v", options={}, artifact_dir=str(clone_dir),
        )
        await session.commit()
        task_id, donor_id = clone.id, donor.id

    proc = _make_processor(session_factory, _CapturingBus())
    async with session_factory() as session:
        repo = Repo(session)
        task = await session.get(Task, task_id)
        donor_row = await session.get(Task, donor_id)
        await session.refresh(donor_row, attribute_names=["steps"])
        await proc._clone_from_donor(session, repo, task, donor_row)
        await session.commit()

    copied = sorted(p.relative_to(clone_dir).as_posix() for p in clone_dir.rglob("*") if p.is_file())
    assert copied == ["logs/task.log", "outputs/transcript.txt"]
    assert (clone_dir / "outputs/transcript.txt").read_text() == "hello"
    await engine.dispose()
