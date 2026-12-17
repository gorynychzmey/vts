"""The recording keeps the options of the run whose results are current (vts-6ybt).

`recordings.options` is what a reprocess dialog pre-fills from: the ORDER that
produced the content (language, stages, prompts, delivery), without the state a
run accumulates (detected language, prompt results, source file bookkeeping).
"""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests._db import TEST_DATABASE_URL, ensure_pgvector, make_test_engine
from tests.conftest import _TEST_USER_ID
from vts.db.base import Base
from vts.db.models import Recording, Task, TaskStatus, User
from vts.db.repo import Repo
from vts.services.recording_meta import recording_options_snapshot

_USER = uuid.UUID("00000000-0000-0000-0000-0000000003c1")

_ORDER = {
    "language": "ru",
    "audio_only": False,
    "transcript": True,
    "diarize": True,
    "speaker_no_manual_stop": False,
    "prompts": [{"source": "user", "id": "p1"}],
    "delivery": [{"deliver_to": "wiki", "variant": "summary"}],
}
# What the run was made from: kept with the order, so a recording whose runs
# are all deleted can still be processed again from Download (vts-6ybt).
_RUN_INPUT = {
    "source_files": [{"name": "a.mp3", "offset_sec": 0.0, "duration_sec": 3.0}],
    "source_files_order": "filename",
    "source_files_kind": "audio",
}
_RUN_STATE = {
    "detected_language": "russian",
    "detected_language_confidence": 0.93,
    "prompt_results": [{"source": "user", "id": "p1", "path": "/x"}],
    "video": {"anything": 1},
}


def test_snapshot_keeps_the_order_and_drops_run_state():
    assert recording_options_snapshot({**_ORDER, **_RUN_STATE}) == _ORDER


def test_snapshot_keeps_the_run_input():
    assert recording_options_snapshot({**_ORDER, **_RUN_INPUT, **_RUN_STATE}) == {
        **_ORDER, **_RUN_INPUT,
    }


def test_snapshot_is_a_deep_copy():
    source = {**_ORDER}
    snap = recording_options_snapshot(source)
    snap["prompts"].append({"source": "user", "id": "other"})
    snap["delivery"].clear()
    assert source["prompts"] == [{"source": "user", "id": "p1"}]
    assert source["delivery"] == [{"deliver_to": "wiki", "variant": "summary"}]


def test_snapshot_of_nothing_is_empty():
    assert recording_options_snapshot({}) == {}
    assert recording_options_snapshot(None) == {}


@pytest.fixture
async def factory():
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    f = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with f() as s:
        s.add(User(id=_USER, username="opt-owner"))
        await s.commit()
    yield f
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def test_upsert_writes_the_snapshot_without_run_state(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        task = await repo.create_task(
            user_id=_USER, source_url="https://example.com/a.mp4",
            options={**_ORDER, **_RUN_INPUT, **_RUN_STATE}, artifact_dir=str(tmp_path / "a"),
        )
        await repo.upsert_recording_for_task(task)
        await s.commit()
    async with factory() as s:
        recording = (await s.scalars(select(Recording))).one()
        assert recording.options == {**_ORDER, **_RUN_INPUT}


async def test_a_later_run_overwrites_the_snapshot(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        first = await repo.create_task(
            user_id=_USER, source_url="https://example.com/a.mp4",
            options=dict(_ORDER), artifact_dir=str(tmp_path / "a"),
        )
        await repo.upsert_recording_for_task(first)
        first.status = TaskStatus.completed
        await s.commit()
        recording_id = first.recording_id

        second_order = {**_ORDER, "language": "de", "diarize": False,
                        "prompts": [{"source": "user", "id": "p2"}], "delivery": []}
        second = await repo.create_task_for_recording(
            await s.get(Recording, recording_id), dict(second_order), user_id=first.user_id,
        )
        await repo.upsert_recording_for_task(second)
        await s.commit()
    async with factory() as s:
        recording = await s.get(Recording, recording_id)
        assert recording.options == second_order


async def test_the_snapshot_is_not_the_tasks_dict(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        task = await repo.create_task(
            user_id=_USER, source_url="https://example.com/a.mp4",
            options=dict(_ORDER), artifact_dir=str(tmp_path / "a"),
        )
        recording = await repo.upsert_recording_for_task(task)
        assert recording.options is not task.options
        assert recording.options["prompts"] is not task.options["prompts"]


async def test_a_detached_recording_has_null_options(factory, tmp_path):
    async with factory() as s:
        recording = Recording(user_id=_USER, artifact_dir=str(tmp_path / "d"))
        s.add(recording)
        await s.commit()
        rid = recording.id
    async with factory() as s:
        assert (await s.get(Recording, rid)).options is None


@pytest.mark.asyncio
async def test_get_recording_returns_options(authed_app, client, tmp_path):
    _app, factory = authed_app
    async with factory() as session:
        repo = Repo(session)
        task = await repo.create_task(
            user_id=uuid.UUID(_TEST_USER_ID), source_url="https://example.com/v",
            options={**_ORDER, **_RUN_STATE}, artifact_dir=str(tmp_path),
        )
        recording = await repo.upsert_recording_for_task(task)
        rid = recording.id
        await session.commit()
    r = await client.get(f"/api/recordings/{rid}")
    assert r.status_code == 200
    assert r.json()["options"] == _ORDER

    async with factory() as session:
        bare = Recording(user_id=uuid.UUID(_TEST_USER_ID), artifact_dir=str(tmp_path / "x"))
        session.add(bare)
        await session.commit()
        bid = bare.id
    r = await client.get(f"/api/recordings/{bid}")
    assert r.json()["options"] is None


# ---------------------------------------------------------------------------
# Migration 0041
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
BEFORE = "0040_asr_segments_recording"
HEAD = "0041_recordings_options"
MIG_USER = uuid.UUID("00000000-0000-0000-0000-0000000003c9")


def _alembic_config() -> Config:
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


def _options() -> dict:
    return {r["id"]: r["options"] for r in _sql([("SELECT id, options FROM recordings", {})])}


def test_backfill_snapshots_the_current_run_and_keeps_the_rest_null(chain):
    import json

    cfg = chain
    command.upgrade(cfg, BEFORE)
    ids = {k: uuid.uuid4() for k in ("t_cur", "t_old", "rec", "legacy_t", "legacy_rec", "bare_rec")}
    task = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
        "recording_id, created_at, updated_at) VALUES (:id, :u, 'https://example.com/x', "
        "'completed', :d, CAST(:o AS json), :r, now(), now())"
    )
    recording = (
        "INSERT INTO recordings (id, user_id, source_task_id, artifact_dir, created_at, "
        "updated_at) VALUES (:id, :u, :t, :d, now(), now())"
    )
    current = {**_ORDER, **_RUN_STATE}
    older = {**_ORDER, "language": "en"}
    _sql([
        ("INSERT INTO users (id, username, created_at) VALUES (:id, 'mig', now())", {"id": MIG_USER}),
        (recording, {"id": ids["rec"], "u": MIG_USER, "t": None, "d": "/a"}),
        (task, {"id": ids["t_old"], "u": MIG_USER, "d": "/a", "o": json.dumps(older), "r": ids["rec"]}),
        (task, {"id": ids["t_cur"], "u": MIG_USER, "d": "/a", "o": json.dumps(current), "r": ids["rec"]}),
        ("UPDATE recordings SET source_task_id = :t WHERE id = :id",
         {"t": ids["t_cur"], "id": ids["rec"]}),
        # Legacy: the recording points at the task, the task has no recording_id.
        (recording, {"id": ids["legacy_rec"], "u": MIG_USER, "t": None, "d": "/l"}),
        (task, {"id": ids["legacy_t"], "u": MIG_USER, "d": "/l", "o": json.dumps(older), "r": None}),
        ("UPDATE recordings SET source_task_id = :t WHERE id = :id",
         {"t": ids["legacy_t"], "id": ids["legacy_rec"]}),
        # No task at all.
        (recording, {"id": ids["bare_rec"], "u": MIG_USER, "t": None, "d": "/b"}),
    ])

    command.upgrade(cfg, HEAD)
    assert _options() == {
        ids["rec"]: _ORDER,
        ids["legacy_rec"]: older,
        ids["bare_rec"]: None,
    }

    command.downgrade(cfg, BEFORE)
    cols = _sql([(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'recordings'", {},
    )])
    assert "options" not in {c["column_name"] for c in cols}


def test_backfill_without_a_pointer_takes_the_newest_run(chain):
    import json
    from datetime import datetime, timezone

    cfg = chain
    command.upgrade(cfg, BEFORE)
    rec, older_t, newer_t = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    task = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
        "recording_id, created_at, updated_at) VALUES (:id, :u, 'https://example.com/x', "
        "'completed', '/a', CAST(:o AS json), :r, :c, :c)"
    )
    older = {**_ORDER, "language": "en"}
    newer = {**_ORDER, "language": "de", **_RUN_STATE}
    _sql([
        ("INSERT INTO users (id, username, created_at) VALUES (:id, 'mig', now())", {"id": MIG_USER}),
        ("INSERT INTO recordings (id, user_id, source_task_id, artifact_dir, created_at, "
         "updated_at) VALUES (:id, :u, NULL, '/a', now(), now())", {"id": rec, "u": MIG_USER}),
        # Inserted newest-first so physical order does not hand the answer over.
        (task, {"id": newer_t, "u": MIG_USER, "o": json.dumps(newer), "r": rec,
                "c": datetime(2026, 2, 2, tzinfo=timezone.utc)}),
        (task, {"id": older_t, "u": MIG_USER, "o": json.dumps(older), "r": rec,
                "c": datetime(2026, 1, 1, tzinfo=timezone.utc)}),
    ])

    # Same created_at: the larger id is the newer run (the tie-break).
    tie_rec = uuid.uuid4()
    lo_t, hi_t = uuid.UUID(int=1), uuid.UUID(int=2)
    same = datetime(2026, 3, 3, tzinfo=timezone.utc)
    _sql([
        ("INSERT INTO recordings (id, user_id, source_task_id, artifact_dir, created_at, "
         "updated_at) VALUES (:id, :u, NULL, '/t', now(), now())", {"id": tie_rec, "u": MIG_USER}),
        (task, {"id": hi_t, "u": MIG_USER, "o": json.dumps({**_ORDER, "language": "fr"}),
                "r": tie_rec, "c": same}),
        (task, {"id": lo_t, "u": MIG_USER, "o": json.dumps({**_ORDER, "language": "it"}),
                "r": tie_rec, "c": same}),
    ])

    command.upgrade(cfg, HEAD)
    assert _options() == {
        rec: {**_ORDER, "language": "de"},
        tie_rec: {**_ORDER, "language": "fr"},
    }


def test_migration_key_list_is_frozen():
    """0041 is frozen on purpose: it snapshots what the order keys were when
    it ran, and must not follow later changes to ORDER_OPTION_KEYS."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "mig0041", ROOT / "alembic" / "versions" / "0041_recordings_options.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._ORDER_KEYS == (
        "language", "audio_only", "transcript", "diarize",
        "speaker_no_manual_stop", "prompts", "delivery",
    )


# ---------------------------------------------------------------------------
# Migration 0045b: the recording keeps its run input
# ---------------------------------------------------------------------------

BEFORE_RUN_INPUT = "0045_one_unfinished_run"
HEAD_RUN_INPUT = "0045b_recordings_run_input"


def test_backfill_copies_the_run_input_of_the_newest_run_that_has_it(chain):
    import json
    from datetime import datetime, timezone

    cfg = chain
    command.upgrade(cfg, BEFORE_RUN_INPUT)
    multi, plain, bare = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    older_input = {**_RUN_INPUT, "source_files_order": "creation_time"}
    task = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
        "recording_id, created_at, updated_at) VALUES (:id, :u, 'file://a.mp3', "
        "'completed', '/a', CAST(:o AS json), :r, :c, :c)"
    )
    recording = (
        "INSERT INTO recordings (id, user_id, artifact_dir, options, created_at, updated_at) "
        "VALUES (:id, :u, '/a', CAST(:o AS json), now(), now())"
    )
    _sql([
        ("INSERT INTO users (id, username, created_at) VALUES (:id, 'mig', now())", {"id": MIG_USER}),
        (recording, {"id": multi, "u": MIG_USER, "o": json.dumps(_ORDER)}),
        (recording, {"id": plain, "u": MIG_USER, "o": json.dumps(_ORDER)}),
        (recording, {"id": bare, "u": MIG_USER, "o": None}),
        # The newest run of `multi` carries no input (a settings-only rerun of
        # an older build): the newest run that HAS it wins.
        (task, {"id": uuid.uuid4(), "u": MIG_USER, "r": multi,
                "o": json.dumps({**_ORDER, **older_input}),
                "c": datetime(2026, 1, 1, tzinfo=timezone.utc)}),
        (task, {"id": uuid.uuid4(), "u": MIG_USER, "r": multi,
                "o": json.dumps({**_ORDER, **_RUN_INPUT, **_RUN_STATE}),
                "c": datetime(2026, 2, 2, tzinfo=timezone.utc)}),
        (task, {"id": uuid.uuid4(), "u": MIG_USER, "r": multi, "o": json.dumps(_ORDER),
                "c": datetime(2026, 3, 3, tzinfo=timezone.utc)}),
        (task, {"id": uuid.uuid4(), "u": MIG_USER, "r": plain, "o": json.dumps(_ORDER),
                "c": datetime(2026, 1, 1, tzinfo=timezone.utc)}),
        (task, {"id": uuid.uuid4(), "u": MIG_USER, "r": bare,
                "o": json.dumps({**_ORDER, **older_input}),
                "c": datetime(2026, 1, 1, tzinfo=timezone.utc)}),
    ])

    command.upgrade(cfg, HEAD_RUN_INPUT)
    assert _options() == {
        multi: {**_ORDER, **_RUN_INPUT},
        plain: _ORDER,
        bare: older_input,
    }
    # Downgrade keeps the copies: once runs are deleted they are the only one.
    command.downgrade(cfg, BEFORE_RUN_INPUT)
    assert _options()[multi] == {**_ORDER, **_RUN_INPUT}


def test_backfill_reads_a_json_null_as_no_input(chain):
    """A key holding JSON null is no input: a newer run whose keys are all
    null does not hide an older run's input, and a null key is not copied."""
    import json
    from datetime import datetime, timezone

    cfg = chain
    command.upgrade(cfg, BEFORE_RUN_INPUT)
    shadowed, partial = uuid.uuid4(), uuid.uuid4()
    nulls = {key: None for key in _RUN_INPUT}
    task = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
        "recording_id, created_at, updated_at) VALUES (:id, :u, 'file://a.mp3', "
        "'completed', '/a', CAST(:o AS json), :r, :c, :c)"
    )
    recording = (
        "INSERT INTO recordings (id, user_id, artifact_dir, options, created_at, updated_at) "
        "VALUES (:id, :u, '/a', CAST(:o AS json), now(), now())"
    )
    _sql([
        ("INSERT INTO users (id, username, created_at) VALUES (:id, 'mig', now())", {"id": MIG_USER}),
        (recording, {"id": shadowed, "u": MIG_USER, "o": json.dumps(_ORDER)}),
        (recording, {"id": partial, "u": MIG_USER, "o": json.dumps(_ORDER)}),
        (task, {"id": uuid.uuid4(), "u": MIG_USER, "r": shadowed,
                "o": json.dumps({**_ORDER, **_RUN_INPUT}),
                "c": datetime(2026, 1, 1, tzinfo=timezone.utc)}),
        (task, {"id": uuid.uuid4(), "u": MIG_USER, "r": shadowed,
                "o": json.dumps({**_ORDER, **nulls}),
                "c": datetime(2026, 2, 2, tzinfo=timezone.utc)}),
        (task, {"id": uuid.uuid4(), "u": MIG_USER, "r": partial,
                "o": json.dumps({**_ORDER, **nulls, "source_files_order": "filename"}),
                "c": datetime(2026, 1, 1, tzinfo=timezone.utc)}),
    ])

    command.upgrade(cfg, HEAD_RUN_INPUT)

    assert _options() == {
        shadowed: {**_ORDER, **_RUN_INPUT},
        partial: {**_ORDER, "source_files_order": "filename"},
    }
