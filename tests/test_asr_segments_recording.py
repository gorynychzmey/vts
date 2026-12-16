"""ASR segments belong to the RECORDING (vts-6ybt).

Whisper's word-level output is the most expensive thing a run produces, and
the recording is what lasts. Segments are keyed by `(recording_id,
segment_index)`; `task_id` only records which run wrote the row, and deleting
that run leaves the row with `task_id` NULL instead of taking it along.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests._db import TEST_DATABASE_URL, ensure_pgvector, make_test_engine
from vts.db.base import Base
from vts.db.models import AsrSegment, Recording, Task, TaskStatus, User
from vts.db.repo import Repo

_USER = uuid.UUID("00000000-0000-0000-0000-0000000003b1")

# A whisper answer whose decomposed form is non-trivial, so a copy that lost
# the payload would show.
_RAW_A = {
    "text": "first run",
    "segments": [{"start": 0.0, "end": 1.0, "text": "first run",
                  "words": [{"word": "first", "start": 0.0, "end": 0.4, "probability": 0.9},
                            {"word": "run", "start": 0.4, "end": 1.0, "probability": 0.8}]}],
}
_RAW_B = {
    "text": "second run",
    "segments": [{"start": 0.0, "end": 1.2, "text": "second run",
                  "words": [{"word": "second", "start": 0.0, "end": 0.5, "probability": 0.7},
                            {"word": "run", "start": 0.5, "end": 1.2, "probability": 0.6}]}],
}


@pytest.fixture
async def factory():
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    f = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with f() as s:
        s.add(User(id=_USER, username="asr-owner"))
        await s.commit()
    yield f
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _first_run(repo: Repo, tmp_path: Path, name: str = "a") -> Task:
    return await repo.create_task(
        user_id=_USER, source_url=f"https://example.com/{name}.mp4",
        options={"language": "ru"}, artifact_dir=str(tmp_path / name),
        source_title=f"Talk {name}",
    )


async def _write(repo: Repo, task: Task, index: int, text_: str, raw: dict, end: float = 1.0):
    return await repo.upsert_asr_segment_payload(
        recording_id=task.recording_id, task_id=task.id, segment_index=index,
        start_sec=0.0, end_sec=end, text=text_, raw_json=raw,
    )


@pytest.mark.parametrize("how", ["sql", "orm"])
async def test_segments_survive_task_deletion(factory, tmp_path, how):
    async with factory() as s:
        repo = Repo(s)
        task = await _first_run(repo, tmp_path)
        await _write(repo, task, 0, "zero", _RAW_A)
        await _write(repo, task, 1, "one", _RAW_B)
        await s.commit()
        recording_id, task_id = task.recording_id, task.id

    async with factory() as s:
        if how == "sql":
            await s.execute(delete(Task).where(Task.id == task_id))
        else:
            await s.delete(await s.get(Task, task_id))
        await s.commit()

    async with factory() as s:
        assert await s.get(Task, task_id) is None
        assert await s.get(Recording, recording_id) is not None
        segments = await Repo(s).get_recording_segments(recording_id)
        assert [(g.segment_index, g.text, g.task_id) for g in segments] == [
            (0, "zero", None), (1, "one", None),
        ]


async def test_deleting_the_recording_deletes_its_segments(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        task = await _first_run(repo, tmp_path, "a")
        other = await _first_run(repo, tmp_path, "b")
        await _write(repo, task, 0, "gone", _RAW_A)
        await _write(repo, other, 0, "kept", _RAW_B)
        await s.commit()
        await s.execute(delete(Recording).where(Recording.id == task.recording_id))
        await s.commit()

    async with factory() as s:
        rows = (await s.execute(select(AsrSegment.recording_id, AsrSegment.text))).all()
        assert rows == [(other.recording_id, "kept")]


async def test_second_run_overwrites_same_index(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        first = await _first_run(repo, tmp_path)
        await _write(repo, first, 0, "first run", _RAW_A)
        await s.commit()
        recording = await repo.recording_for_task(first.id)
        first.status = TaskStatus.completed
        second = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
        await s.commit()
        await _write(repo, second, 0, "second run", _RAW_B)
        await s.commit()

    async with factory() as s:
        rows = (await s.execute(
            select(AsrSegment.recording_id, AsrSegment.segment_index,
                   AsrSegment.text, AsrSegment.task_id, AsrSegment.raw_json)
        )).all()
        assert rows == [(recording.id, 0, "second run", second.id, _RAW_B)]


async def test_clearing_a_recording_takes_every_run_s_rows_and_nothing_else(factory, tmp_path):
    """segment_audio starts a fresh transcription: indexes the new cut does
    not produce must not survive from an earlier run and get merged in."""
    async with factory() as s:
        repo = Repo(s)
        first = await _first_run(repo, tmp_path, "a")
        other = await _first_run(repo, tmp_path, "b")
        for i in range(3):
            await _write(repo, first, i, f"a{i}", _RAW_A)
        await _write(repo, other, 0, "b0", _RAW_B)
        await s.commit()
        await repo.clear_asr_for_recording(first.recording_id)
        await s.commit()

    async with factory() as s:
        repo = Repo(s)
        assert await repo.get_recording_segments(first.recording_id) == []
        assert [g.text for g in await repo.get_recording_segments(other.recording_id)] == ["b0"]


async def test_progress_counts_the_run_s_own_rows(factory, tmp_path):
    """Progress is per run: a second run that has not transcribed anything
    yet reports nothing, even though the recording has the first run's rows."""
    async with factory() as s:
        repo = Repo(s)
        first = await _first_run(repo, tmp_path)
        await _write(repo, first, 0, "zero", _RAW_A)
        await _write(repo, first, 1, "", {})
        await s.commit()
        first.status = TaskStatus.completed
        second = await repo.create_task_for_recording(
            await repo.recording_for_task(first.id), {}, user_id=first.user_id,
        )
        await s.commit()
        progress = await repo.get_asr_progress_for_tasks([first.id, second.id])
        assert progress == {first.id: (1, 2)}


async def test_duration_comes_from_the_recording_s_segments(factory, tmp_path):
    """A run that reused the recording's segments still knows its length."""
    async with factory() as s:
        repo = Repo(s)
        first = await _first_run(repo, tmp_path)
        await _write(repo, first, 0, "zero", _RAW_A, end=42.5)
        await s.commit()
        recording = await repo.recording_for_task(first.id)
        first.status = TaskStatus.completed
        second = await repo.create_task_for_recording(recording, {}, user_id=recording.user_id)
        await s.commit()
        await s.execute(text("UPDATE recordings SET duration_sec = NULL"))
        await s.commit()
        await repo.upsert_recording_for_task(second)
        await s.commit()
        assert await s.scalar(select(Recording.duration_sec)) == 42.5


async def test_donor_clone_writes_to_the_new_recording(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        donor = await _first_run(repo, tmp_path, "donor")
        await _write(repo, donor, 0, "first run", _RAW_A, end=1.0)
        await _write(repo, donor, 1, "second run", _RAW_B, end=2.0)
        await s.commit()
        # A decomposed row whose legacy column was cleared (migration 0026):
        # the payload is all the word data it has.
        await s.execute(text("UPDATE asr_segments SET raw_json = '{}'::json"))
        await s.commit()
        donor_payloads = {
            g.segment_index: g.payload
            for g in await repo.get_recording_segments(donor.recording_id)
        }
        assert donor_payloads[0] and donor_payloads[1]

        clone = await _first_run(repo, tmp_path, "clone")
        await repo.clone_asr_segments(
            donor.recording_id, clone.recording_id, task_id=clone.id
        )
        await s.commit()

    async with factory() as s:
        repo = Repo(s)
        cloned = await repo.get_recording_segments(clone.recording_id)
        assert [(g.segment_index, g.text, g.end_sec, g.task_id, g.payload) for g in cloned] == [
            (0, "first run", 1.0, clone.id, donor_payloads[0]),
            (1, "second run", 2.0, clone.id, donor_payloads[1]),
        ]
        # The donor's own rows are untouched.
        donor_rows = await repo.get_recording_segments(donor.recording_id)
        assert [(g.segment_index, g.task_id) for g in donor_rows] == [(0, donor.id), (1, donor.id)]


async def test_resume_skips_already_transcribed_segments_of_the_recording(factory, tmp_path):
    """A second run of a recording whose segments are already transcribed has
    nothing to transcribe: done is judged by the recording's rows, not by the
    rows this run happened to write."""
    from vts.pipeline.steps.base import StepState
    from vts.pipeline.steps.transcription import TranscribeSegmentsStep

    async with factory() as s:
        repo = Repo(s)
        first = await _first_run(repo, tmp_path)
        await _write(repo, first, 0, "zero", _RAW_A)
        await _write(repo, first, 1, "one", _RAW_B)
        await s.commit()
        first.status = TaskStatus.completed
        second = await repo.create_task_for_recording(
            await repo.recording_for_task(first.id), {}, user_id=first.user_id,
        )
        await s.commit()

    root = tmp_path / "a"
    outputs = root / "outputs"
    outputs.mkdir(parents=True)
    (outputs / "segments_manifest.json").write_text(json.dumps({"segments": [
        {"segment_index": 0, "file": "0000.wav", "start": 0.0, "end": 1.0},
        {"segment_index": 1, "file": "0001.wav", "start": 1.0, "end": 2.0},
    ]}), encoding="utf-8")

    class _NoWhisper:
        async def transcribe(self, **kwargs):  # pragma: no cover - must not run
            raise AssertionError("an already transcribed segment was sent to whisper")

    ctx = SimpleNamespace(session_factory=factory, whisper=_NoWhisper())
    st = StepState(
        task_id=second.id, user_id=str(_USER),
        dirs={"root": root, "outputs": outputs, "segments": root / "segments"},
        logger=logging.getLogger("test_resume_by_recording"), task_options={},
        recording_id=second.recording_id,
    )
    step = TranscribeSegmentsStep()
    assert await step.already_done(ctx, st) is True
    assert await step.run(ctx, st) is True

    # One more segment in the manifest that the recording does not have is
    # NOT done: the check is per index, not "any rows at all".
    (outputs / "segments_manifest.json").write_text(json.dumps({"segments": [
        {"segment_index": 0, "file": "0000.wav", "start": 0.0, "end": 1.0},
        {"segment_index": 2, "file": "0002.wav", "start": 2.0, "end": 3.0},
    ]}), encoding="utf-8")
    assert await step.already_done(ctx, st) is False


# ---------------------------------------------------------------------------
# Migration 0040
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
BEFORE = "0039_tasks_recording"
HEAD = "0040_asr_segments_recording"
MIG_USER = uuid.UUID("00000000-0000-0000-0000-0000000003b9")


def _alembic_config() -> Config:
    # No ini file: its fileConfig() would reset logging for later tests.
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    return cfg


def _sql(statements: list[tuple[str, dict]]) -> list:
    async def go():
        engine = make_test_engine()
        try:
            async with engine.begin() as conn:
                result = None
                for stmt, params in statements:
                    result = await conn.execute(text(stmt), params)
                return [dict(r) for r in result.mappings().all()] if result.returns_rows else []
        finally:
            await engine.dispose()
    return asyncio.run(go())


def _reset_schema() -> None:
    async def go():
        engine = make_test_engine()
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                left = await conn.execute(text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
                ))
                for (name,) in left.all():
                    await conn.execute(text(f'DROP TABLE IF EXISTS "{name}" CASCADE'))
        finally:
            await engine.dispose()
    asyncio.run(go())


@pytest.fixture
def chain(monkeypatch):
    monkeypatch.setenv("VTS_DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("VTS_ENVIRONMENT", "dev")
    monkeypatch.delenv("VTS_ALLOW_PROD_MIGRATIONS", raising=False)
    _reset_schema()
    yield _alembic_config()
    _reset_schema()


def _segments() -> dict:
    rows = _sql([("SELECT id, task_id, recording_id FROM asr_segments", {})])
    return {r["id"]: (r["task_id"], r["recording_id"]) for r in rows}


def _constraints() -> dict:
    rows = _sql([(
        "SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint "
        "WHERE conrelid = 'asr_segments'::regclass", {},
    )])
    return {r["conname"]: r["def"] for r in rows}


def _indexes() -> dict:
    rows = _sql([(
        "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'asr_segments'", {},
    )])
    return {r["indexname"]: r["indexdef"] for r in rows}


def _seed_before(ids: dict) -> None:
    task = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
        "created_at, updated_at, recording_id) VALUES (:id, :u, 'https://example.com/x', "
        "'completed', :d, CAST('{}' AS json), now(), now(), :r)"
    )
    recording = (
        "INSERT INTO recordings (id, user_id, source_task_id, artifact_dir, created_at, "
        "updated_at) VALUES (:id, :u, NULL, :d, now(), now())"
    )
    seg = (
        "INSERT INTO asr_segments (id, task_id, segment_index, start_sec, end_sec, text, "
        "raw_json) VALUES (:id, :t, :i, 0, 1, 'x', CAST('{}' AS json))"
    )
    _sql([
        ("INSERT INTO users (id, username, created_at) VALUES (:id, 'mig', now())", {"id": MIG_USER}),
        (recording, {"id": ids["rec"], "u": MIG_USER, "d": "/a"}),
        (task, {"id": ids["task"], "u": MIG_USER, "d": "/a", "r": ids["rec"]}),
        ("UPDATE recordings SET source_task_id = :t WHERE id = :r", {"t": ids["task"], "r": ids["rec"]}),
        # A legacy task that never had a recording.
        (task, {"id": ids["bare"], "u": MIG_USER, "d": "/b", "r": None}),
        (seg, {"id": ids["s0"], "t": ids["task"], "i": 0}),
        (seg, {"id": ids["s1"], "t": ids["task"], "i": 1}),
        (seg, {"id": ids["legacy"], "t": ids["bare"], "i": 0}),
    ])


def test_migration_moves_segments_onto_the_recording(chain, capsys):
    cfg = chain
    command.upgrade(cfg, BEFORE)
    ids = {k: uuid.uuid4() for k in ("task", "rec", "bare", "s0", "s1", "legacy")}
    _seed_before(ids)

    command.upgrade(cfg, HEAD)
    # The legacy row is kept, readable by nothing keyed on a recording.
    assert _segments() == {
        ids["s0"]: (ids["task"], ids["rec"]),
        ids["s1"]: (ids["task"], ids["rec"]),
        ids["legacy"]: (ids["bare"], None),
    }
    assert "1 asr segment(s) belong to a task without a recording" in capsys.readouterr().out
    constraints = _constraints()
    assert constraints["uq_asr_segments_recording_segment"] == "UNIQUE (recording_id, segment_index)"
    assert "uq_asr_segments_task_segment" not in constraints
    assert "ON DELETE SET NULL" in constraints["asr_segments_task_id_fkey"]
    assert "ON DELETE CASCADE" in constraints["asr_segments_recording_id_fkey"]
    indexes = _indexes()
    assert "(recording_id, start_sec)" in indexes["ix_asr_segments_recording_start"]
    assert "(task_id)" in indexes["ix_asr_segments_task"]
    assert "ix_asr_segments_task_start" not in indexes

    # Deleting the run keeps the rows; deleting the recording takes them.
    _sql([("DELETE FROM tasks WHERE id = :id", {"id": ids["task"]})])
    assert _segments()[ids["s0"]] == (None, ids["rec"])

    # Down: rows whose run is gone go back to the recording's current run, else
    # to its newest run; the recording has no run left here, so the downgrade
    # refuses rather than delete them.
    with pytest.raises(Exception, match="their recording has no run left"):
        command.downgrade(cfg, BEFORE)


def test_migration_downgrade_returns_orphans_to_the_newest_run(chain):
    """The current run was deleted (pointer NULL) but older runs remain: the
    rows go to the newest of them instead of blocking the downgrade."""
    cfg = chain
    command.upgrade(cfg, BEFORE)
    ids = {k: uuid.uuid4() for k in ("task", "rec", "bare", "s0", "s1", "legacy")}
    _seed_before(ids)
    command.upgrade(cfg, HEAD)
    older, newer = uuid.uuid4(), uuid.uuid4()
    run = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
        "created_at, updated_at, recording_id) VALUES (:id, :u, 'https://example.com/x', "
        "'completed', '/a', CAST('{}' AS json), :at, :at, :r)"
    )
    _sql([
        (run, {"id": older, "u": MIG_USER, "r": ids["rec"],
               "at": datetime(2026, 1, 1, tzinfo=timezone.utc)}),
        (run, {"id": newer, "u": MIG_USER, "r": ids["rec"],
               "at": datetime(2026, 2, 1, tzinfo=timezone.utc)}),
        # The current run goes: its rows lose their task, the pointer goes NULL.
        ("DELETE FROM tasks WHERE id = :id", {"id": ids["task"]}),
    ])
    assert _sql([("SELECT source_task_id FROM recordings WHERE id = :r", {"r": ids["rec"]})]) == [
        {"source_task_id": None}
    ]
    assert _segments()[ids["s0"]] == (None, ids["rec"])

    command.downgrade(cfg, BEFORE)
    rows = _sql([("SELECT id, task_id FROM asr_segments", {})])
    assert {r["id"]: r["task_id"] for r in rows} == {
        ids["s0"]: newer, ids["s1"]: newer, ids["legacy"]: ids["bare"],
    }


def test_migration_downgrade_then_upgrade(chain):
    cfg = chain
    command.upgrade(cfg, BEFORE)
    ids = {k: uuid.uuid4() for k in ("task", "rec", "bare", "s0", "s1", "legacy")}
    _seed_before(ids)
    command.upgrade(cfg, HEAD)
    # A row the current run lost (its writer was deleted) goes back to the
    # recording's current run on downgrade.
    _sql([("UPDATE asr_segments SET task_id = NULL WHERE id = :id", {"id": ids["s1"]})])

    command.downgrade(cfg, BEFORE)
    rows = _sql([("SELECT id, task_id FROM asr_segments", {})])
    assert {r["id"]: r["task_id"] for r in rows} == {
        ids["s0"]: ids["task"], ids["s1"]: ids["task"], ids["legacy"]: ids["bare"],
    }
    constraints = _constraints()
    assert constraints["uq_asr_segments_task_segment"] == "UNIQUE (task_id, segment_index)"
    assert "ON DELETE CASCADE" in constraints["asr_segments_task_id_fkey"]
    assert "(task_id, start_sec)" in _indexes()["ix_asr_segments_task_start"]
    nullable = _sql([(
        "SELECT is_nullable FROM information_schema.columns "
        "WHERE table_name = 'asr_segments' AND column_name = 'task_id'", {},
    )])
    assert nullable == [{"is_nullable": "NO"}]

    command.upgrade(cfg, HEAD)
    assert _segments() == {
        ids["s0"]: (ids["task"], ids["rec"]),
        ids["s1"]: (ids["task"], ids["rec"]),
        ids["legacy"]: (ids["bare"], None),
    }


def test_migration_refuses_duplicate_indexes_of_one_recording(chain):
    """Two runs of one recording each holding index 0 cannot both survive the
    new key, and neither is the migration's to drop."""
    cfg = chain
    command.upgrade(cfg, BEFORE)
    ids = {k: uuid.uuid4() for k in ("task", "rec", "bare", "s0", "s1", "legacy")}
    _seed_before(ids)
    second = uuid.uuid4()
    _sql([
        ("INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
         "created_at, updated_at, recording_id) VALUES (:id, :u, 'https://example.com/x', "
         "'completed', '/a', CAST('{}' AS json), now(), now(), :r)",
         {"id": second, "u": MIG_USER, "r": ids["rec"]}),
        ("INSERT INTO asr_segments (id, task_id, segment_index, start_sec, end_sec, text, "
         "raw_json) VALUES (:id, :t, 0, 0, 1, 'dup', CAST('{}' AS json))",
         {"id": uuid.uuid4(), "t": second}),
    ])
    with pytest.raises(Exception, match="share a segment_index"):
        command.upgrade(cfg, HEAD)
    # Rolled back whole: every row kept, the column not added.
    assert _sql([("SELECT count(*) AS n FROM asr_segments", {})]) == [{"n": 4}]
    columns = _sql([(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'asr_segments' AND column_name = 'recording_id'", {},
    )])
    assert columns == []


# ---------------------------------------------------------------------------
# The processor hands every step the run's recording
# ---------------------------------------------------------------------------


async def test_each_step_gets_the_run_s_recording_and_a_legacy_task_is_linked_first(
    tmp_path, monkeypatch
):
    """A task created before tasks were linked to recordings (no recording at
    all) is given one before its first step: its segments would otherwise be
    written where no reader keyed on a recording looks."""
    from tests.test_process_task_deleted_midflight import (
        _CapturingBus, _make_engine_and_task, _make_processor,
    )
    from vts.pipeline.processor import TaskProcessor

    engine, session_factory, tid = await _make_engine_and_task(tmp_path)
    async with session_factory() as s:
        assert (await s.get(Task, tid)).recording_id is None

    monkeypatch.setattr(
        "vts.pipeline.processor.build_dag_steps", lambda opts: ["download", "segment_audio"]
    )
    seen: list = []

    async def _fake_run_step(self, session, repo, task_id, user_id, step_name, *a, **kw):
        seen.append((step_name, kw.get("recording_id")))

    monkeypatch.setattr(TaskProcessor, "_run_step", _fake_run_step)
    proc = _make_processor(session_factory, _CapturingBus(), tmp_path)

    async def _noop_push(*a, **kw) -> None:
        return None

    monkeypatch.setattr(proc._ctx, "send_push_safe", _noop_push)
    await proc.process_task(tid)

    async with session_factory() as s:
        task = await s.get(Task, tid)
        recording = await s.scalar(select(Recording).where(Recording.source_task_id == tid))
        assert recording is not None
        assert task.recording_id == recording.id
    assert seen == [("download", recording.id), ("segment_audio", recording.id)]

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


# ---------------------------------------------------------------------------
# Fix round 1
# ---------------------------------------------------------------------------


def _remerge_module():
    import importlib.util

    path = ROOT / "scripts" / "remerge_transcripts.py"
    spec = importlib.util.spec_from_file_location("remerge_transcripts_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_remerge_script_reads_the_recording_s_segments(factory, tmp_path):
    """scripts/remerge_transcripts.py mirrors MergeTranscriptStep and must
    read the same segments it does: the recording's, including rows an
    earlier run wrote."""
    remerge = _remerge_module()
    async with factory() as s:
        repo = Repo(s)
        first = await _first_run(repo, tmp_path)
        await _write(repo, first, 0, "first run", _RAW_A, end=1.0)
        await s.commit()
        first.status = TaskStatus.completed
        second = await repo.create_task_for_recording(
            await repo.recording_for_task(first.id), {"language": "en"}, user_id=first.user_id,
        )
        await s.commit()
        outputs = Path(second.artifact_dir) / "outputs"
        outputs.mkdir(parents=True)
        (outputs / "diarization.json").write_text(json.dumps({"segments": [
            {"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00"},
        ]}), encoding="utf-8")
        settings = SimpleNamespace(diarization_min_words=1, diarization_min_seconds=0.0)

        result = await remerge._merge(repo, second, settings)
        assert result is not None
        payload, language = result
        assert payload["raw_text"] == "first run"
        assert [e["text"] for e in payload["entries"]] == ["first run"]

        # A legacy task without a recording has no segments to merge.
        second.recording_id = None
        assert await remerge._merge(repo, second, settings) is None


async def test_linking_a_legacy_task_adopts_its_own_segments(factory, tmp_path):
    """A task older than the recording link that gets a recording takes its
    NULL-recording rows along; another legacy task's rows stay where they are."""
    async with factory() as s:
        repo = Repo(s)
        legacy = await _first_run(repo, tmp_path, "a")
        other = await _first_run(repo, tmp_path, "b")
        await s.execute(text("UPDATE tasks SET recording_id = NULL"))
        await s.execute(delete(Recording))
        for task, name in ((legacy, "mine"), (other, "theirs")):
            s.add(AsrSegment(task_id=task.id, recording_id=None, segment_index=0,
                             start_sec=0.0, end_sec=7.5, text=name, raw_json={}))
        await s.commit()

    async with factory() as s:
        repo = Repo(s)
        legacy = await s.get(Task, legacy.id)
        recording = await repo.upsert_recording_for_task(legacy)
        await s.commit()
        assert recording.duration_sec == 7.5

    async with factory() as s:
        rows = (await s.execute(
            select(AsrSegment.text, AsrSegment.task_id, AsrSegment.recording_id)
            .order_by(AsrSegment.text)
        )).all()
        assert rows == [("mine", legacy.id, recording.id), ("theirs", other.id, None)]
