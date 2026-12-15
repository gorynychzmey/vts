"""Speaker bindings belong to the RECORDING (vts-0ze3).

Everything a task produced stays with the recording it produced, including
which person each voice is and which voices are noise. A decision used to reach
a recording only through `source_task_id`, which is SET NULL when the task is
deleted, so a detached recording lost every name. Now each decision carries the
recording itself, and deleting the recording deletes its decisions, the same
rule as its transcript chunks.
"""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests._db import TEST_DATABASE_URL, ensure_pgvector, make_test_engine
from vts.db.base import Base
from vts.db.models import MatchDecision, Recording, Speaker, User, utcnow
from vts.db.repo import Repo

_USER = uuid.UUID("00000000-0000-0000-0000-0000000002b1")
_OTHER = uuid.UUID("00000000-0000-0000-0000-0000000002b2")


@pytest.fixture
async def factory():
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    f = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with f() as s:
        s.add_all([User(id=_USER, username="rec-owner"), User(id=_OTHER, username="other")])
        await s.commit()
    yield f
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _task_and_recording(repo: Repo, tmp_path: Path, name: str = "a"):
    task = await repo.create_task(
        user_id=_USER, source_url=f"file://{name}.m4a", options={},
        artifact_dir=str(tmp_path / name),
    )
    recording = await repo.recording_for_task(task.id)
    assert recording is not None
    return task, recording


async def _decide(repo, *, task_id, recording_id, label, speaker_id, is_noise=False, user_id=_USER):
    return await repo.record_decision(
        user_id=user_id, source_task_id=task_id, recording_id=recording_id,
        speaker_label=label, speaker_id=speaker_id, voice_sample_id=None,
        distance=None, embedding_model="m", outcome="manual_match", is_noise=is_noise,
    )


async def test_decision_keeps_its_recording_after_task_delete(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        task, recording = await _task_and_recording(repo, tmp_path)
        vasya = await repo.create_speaker(_USER, "Вася")
        await _decide(repo, task_id=task.id, recording_id=recording.id,
                      label="SPEAKER_00", speaker_id=vasya.id)
        await s.commit()

        # A detach: the recording lets go of its task, then the task goes.
        recording.source_task_id = None
        await s.flush()
        await s.delete(task)
        await s.commit()

        assert await repo.speaker_names_for_recording(_USER, recording.id) == {
            "SPEAKER_00": "Вася"
        }
        row = (await s.scalars(select(MatchDecision))).one()
        assert row.source_task_id is None
        assert row.recording_id == recording.id


async def test_deleting_the_recording_deletes_its_decisions(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        task, recording = await _task_and_recording(repo, tmp_path)
        other_task, other_recording = await _task_and_recording(repo, tmp_path, "b")
        vasya = await repo.create_speaker(_USER, "Вася")
        await _decide(repo, task_id=task.id, recording_id=recording.id,
                      label="SPEAKER_00", speaker_id=vasya.id)
        kept = await _decide(repo, task_id=other_task.id, recording_id=other_recording.id,
                             label="SPEAKER_00", speaker_id=vasya.id)
        await s.commit()

        await s.execute(delete(Recording).where(Recording.id == recording.id))
        await s.commit()

        ids = (await s.scalars(select(MatchDecision.id))).all()
        assert ids == [kept.id]


async def test_recording_readers_latest_decision_wins(factory, tmp_path):
    async with factory() as s:
        repo = Repo(s)
        task, recording = await _task_and_recording(repo, tmp_path)
        task_b, recording_b = await _task_and_recording(repo, tmp_path, "b")
        vasya = await repo.create_speaker(_USER, "Вася")
        petya = await repo.create_speaker(_USER, "Петя")
        stranger = Speaker(user_id=_OTHER, name="Чужой")
        s.add(stranger)
        await s.flush()
        # Re-saved: Вася first, then Петя for the same label.
        await _decide(repo, task_id=task.id, recording_id=recording.id,
                      label="SPEAKER_00", speaker_id=vasya.id)
        await _decide(repo, task_id=task.id, recording_id=recording.id,
                      label="SPEAKER_00", speaker_id=petya.id)
        # One person under two labels; a noise label with no person.
        await _decide(repo, task_id=task.id, recording_id=recording.id,
                      label="SPEAKER_01", speaker_id=petya.id)
        await _decide(repo, task_id=task.id, recording_id=recording.id,
                      label="SPEAKER_02", speaker_id=None, is_noise=True)
        await _decide(repo, task_id=task_b.id, recording_id=recording_b.id,
                      label="SPEAKER_00", speaker_id=vasya.id)
        # Another user's row on the same recording id is never read.
        await _decide(repo, task_id=None, recording_id=recording.id,
                      label="SPEAKER_03", speaker_id=stranger.id, user_id=_OTHER)
        await s.commit()

        assert await repo.speaker_names_for_recording(_USER, recording.id) == {
            "SPEAKER_00": "Петя", "SPEAKER_01": "Петя",
        }
        assert await repo.decisions_for_recording(_USER, recording.id) == {
            "SPEAKER_00": {"speaker_id": str(petya.id), "name": "Петя", "is_noise": False},
            "SPEAKER_01": {"speaker_id": str(petya.id), "name": "Петя", "is_noise": False},
            "SPEAKER_02": {"speaker_id": None, "name": None, "is_noise": True},
        }
        # The task-keyed reader follows the same rule over the same rows
        # (vts-40lh: one implementation, two key columns).
        assert await repo.decisions_for_task(_USER, task.id) == {
            "SPEAKER_00": {"speaker_id": str(petya.id), "name": "Петя", "is_noise": False},
            "SPEAKER_01": {"speaker_id": str(petya.id), "name": "Петя", "is_noise": False},
            "SPEAKER_02": {"speaker_id": None, "name": None, "is_noise": True},
        }
        assert await repo.speaker_names_for_recordings(
            _USER, [recording.id, recording_b.id]
        # Вася was replaced by Петя on SPEAKER_00: only the current cast.
        ) == {recording.id: ["Петя"], recording_b.id: ["Вася"]}
        assert await repo.speaker_names_for_recordings(_USER, []) == {}
        assert await repo.speaker_labels_for_recordings(
            _USER, [recording.id, recording_b.id]
        ) == {
            recording.id: {"SPEAKER_00": "Петя", "SPEAKER_01": "Петя"},
            recording_b.id: {"SPEAKER_00": "Вася"},
        }
        assert await repo.speaker_labels_for_recordings(_USER, []) == {}


@pytest.mark.parametrize("is_noise", [False, True], ids=["anonymous", "noise"])
async def test_recording_resave_as_anonymous_or_noise_drops_the_name(factory, tmp_path, is_noise):
    """The latest decision per label wins even when it binds nobody: a voice
    bound to Вася, then re-saved as anonymous or noise, is no longer Вася in
    any recording reader."""
    async with factory() as s:
        repo = Repo(s)
        task, recording = await _task_and_recording(repo, tmp_path)
        vasya = await repo.create_speaker(_USER, "Вася")
        petya = await repo.create_speaker(_USER, "Петя")
        await _decide(repo, task_id=task.id, recording_id=recording.id,
                      label="SPEAKER_00", speaker_id=vasya.id)
        await _decide(repo, task_id=task.id, recording_id=recording.id,
                      label="SPEAKER_01", speaker_id=petya.id)
        await _decide(repo, task_id=task.id, recording_id=recording.id,
                      label="SPEAKER_00", speaker_id=None, is_noise=is_noise)
        await s.commit()

        assert await repo.speaker_names_for_recording(_USER, recording.id) == {
            "SPEAKER_01": "Петя"
        }
        assert await repo.speaker_names_for_recordings(_USER, [recording.id]) == {
            recording.id: ["Петя"]
        }
        assert await repo.speaker_labels_for_recordings(_USER, [recording.id]) == {
            recording.id: {"SPEAKER_01": "Петя"}
        }
        assert (await repo.decisions_for_recording(_USER, recording.id))["SPEAKER_00"] == {
            "speaker_id": None, "name": None, "is_noise": is_noise,
        }


async def test_a_recreated_recording_adopts_its_tasks_unattributed_decisions(factory, tmp_path):
    """A task older than its recording (or whose recording went missing) gets a
    new one from upsert_recording_for_task; decisions the task already has and
    that point at no recording must follow it, or the names vanish."""
    async with factory() as s:
        repo = Repo(s)
        task, recording = await _task_and_recording(repo, tmp_path)
        # A legacy task (no recording_id): a run of a recording would go with
        # it (vts-6ybt).
        task.recording_id = None
        await s.flush()
        await s.execute(delete(Recording).where(Recording.id == recording.id))
        vasya = await repo.create_speaker(_USER, "Вася")
        await _decide(repo, task_id=task.id, recording_id=None,
                      label="SPEAKER_00", speaker_id=vasya.id)
        await s.commit()

        fresh = await repo.upsert_recording_for_task(task)
        await s.commit()

        assert await repo.speaker_names_for_recording(_USER, fresh.id) == {"SPEAKER_00": "Вася"}


async def test_list_recordings_names_the_people_of_a_detached_recording(factory, tmp_path, monkeypatch):
    from fastmcp import Client

    import vts.mcp.server as server_mod
    import vts.mcp.tools_registry.recordings as recordings_mod
    from tests.mcp.conftest import FakeUser
    from vts.core.config import Settings

    async with factory() as s:
        repo = Repo(s)
        task, recording = await _task_and_recording(repo, tmp_path)
        recording.transcript_path = str(tmp_path / "a" / "outputs" / "transcript.txt")
        recording.listed_at = utcnow()
        vasya = await repo.create_speaker(_USER, "Вася")
        await _decide(repo, task_id=task.id, recording_id=recording.id,
                      label="SPEAKER_00", speaker_id=vasya.id)
        await s.commit()
        recording.source_task_id = None
        await s.flush()
        await s.delete(task)
        await s.commit()

        @asynccontextmanager
        async def _session_cm():
            yield s

        async def _authenticate(_session):
            return FakeUser(id=str(_USER)), Settings()

        monkeypatch.setattr(recordings_mod, "mcp_authenticate", _authenticate)
        monkeypatch.setattr(recordings_mod, "get_db_session_factory", lambda: _session_cm)

        async with Client(server_mod.build_mcp_server()) as client:
            result = await client.call_tool("list_recordings", {})

    assert [(i.id, i.people) for i in result.data.items] == [(str(recording.id), ["Вася"])]


# ----------------------------------------------------------- the migration

ROOT = Path(__file__).resolve().parent.parent
BEFORE = "0037_tags"
HEAD = "0038_match_decisions_recording"
MIG_USER = uuid.UUID("00000000-0000-0000-0000-0000000002b9")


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


def _decision_columns() -> set[str]:
    rows = _sql([(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'match_decisions'", {},
    )])
    return {r["column_name"] for r in rows}


def _recording_ids() -> dict:
    rows = _sql([("SELECT id, recording_id FROM match_decisions", {})])
    return {r["id"]: r["recording_id"] for r in rows}


def test_backfill_attributes_existing_decisions(chain):
    cfg = chain
    command.upgrade(cfg, BEFORE)
    ids = {k: uuid.uuid4() for k in (
        "task", "rec", "bare_task", "d_rec", "d_orphan", "d_no_rec",
    )}
    decision = (
        "INSERT INTO match_decisions (id, user_id, source_task_id, speaker_label, "
        "embedding_model, outcome, is_noise, created_at) VALUES "
        "(:id, :u, :t, 'SPEAKER_00', 'm', 'manual_match', false, now())"
    )
    task = (
        "INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
        "created_at, updated_at) VALUES (:id, :u, 'https://example.com/x', "
        "'completed', :d, CAST('{}' AS json), now(), now())"
    )
    _sql([
        ("INSERT INTO users (id, username, created_at) VALUES (:id, 'mig', now())", {"id": MIG_USER}),
        (task, {"id": ids["task"], "u": MIG_USER, "d": "/a"}),
        (
            "INSERT INTO recordings (id, user_id, source_task_id, artifact_dir, created_at, "
            "updated_at) VALUES (:id, :u, :t, '/a', now(), now())",
            {"id": ids["rec"], "u": MIG_USER, "t": ids["task"]},
        ),
        # A task with no recording at all.
        (task, {"id": ids["bare_task"], "u": MIG_USER, "d": "/b"}),
        (decision, {"id": ids["d_rec"], "u": MIG_USER, "t": ids["task"]}),
        # Already orphaned: its task was deleted before this migration.
        (decision, {"id": ids["d_orphan"], "u": MIG_USER, "t": None}),
        (decision, {"id": ids["d_no_rec"], "u": MIG_USER, "t": ids["bare_task"]}),
    ])

    command.upgrade(cfg, HEAD)
    assert _recording_ids() == {
        ids["d_rec"]: ids["rec"], ids["d_orphan"]: None, ids["d_no_rec"]: None,
    }
    fk = _sql([(
        "SELECT rc.delete_rule FROM information_schema.referential_constraints rc "
        "JOIN information_schema.key_column_usage k ON k.constraint_name = rc.constraint_name "
        "WHERE k.table_name = 'match_decisions' AND k.column_name = 'recording_id'", {},
    )])
    assert [r["delete_rule"] for r in fk] == ["CASCADE"]
    index = _sql([(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'match_decisions' "
        "AND indexname = 'ix_match_decisions_recording_user'", {},
    )])
    assert len(index) == 1 and "(recording_id, user_id)" in index[0]["indexdef"]

    # Down: the column goes, the rows stay.
    command.downgrade(cfg, BEFORE)
    assert "recording_id" not in _decision_columns()
    assert _sql([("SELECT count(*) AS n FROM match_decisions", {})])[0]["n"] == 3

    # Up again over the same rows.
    command.upgrade(cfg, HEAD)
    assert _recording_ids()[ids["d_rec"]] == ids["rec"]
    # The recording going takes its decisions with it.
    _sql([("DELETE FROM recordings WHERE id = :id", {"id": ids["rec"]})])
    assert set(_recording_ids()) == {ids["d_orphan"], ids["d_no_rec"]}


async def test_recording_id_for_task(factory, tmp_path):
    """What both decision writers pass as `recording_id` (vts-40lh)."""
    async with factory() as s:
        repo = Repo(s)
        task, recording = await _task_and_recording(repo, tmp_path)
        assert await repo.recording_id_for_task(task.id) == recording.id
        assert await repo.recording_id_for_task(uuid.uuid4()) is None
