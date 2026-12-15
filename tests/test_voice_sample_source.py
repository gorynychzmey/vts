"""A voice sample names the recording it came from (vts-pfdy).

The registry row used to read "from task…" for every fragment, so two different
fragments of one person looked like duplicates, and the link opened a task card.
The sample now points at the RECORDING (SET NULL), which outlives runs.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from alembic import command

from tests._db import TEST_DATABASE_URL
from tests.conftest import _TEST_USER_ID
from tests.test_migration_0036_chain import _alembic_config, _reset_schema, _sql

USER = uuid.UUID(_TEST_USER_ID)
RECORDED = datetime(2026, 10, 16, 9, 30, tzinfo=timezone.utc)


async def _seed(factory, *, title="Звонок Насти", url="file://x.m4a"):
    from vts.db.repo import Repo

    async with factory() as session:
        repo = Repo(session)
        sp = await repo.create_speaker(USER, "Alice")
        task = await repo.create_task(USER, url, {}, "/a")
        rec = await repo.recording_for_task(task.id)
        rec.title = title
        rec.source_url = url
        rec.recorded_at = RECORDED
        task.recording_id = rec.id
        vs = await repo.add_voice_sample(
            speaker_id=sp.id, embedding=[0.1] * 256, embedding_model="m",
            audio=b"A", audio_format="wav", duration_sec=3.0,
            source_task_id=task.id, source_recording_id=rec.id,
        )
        await session.commit()
        return sp.id, vs.id, task.id, rec.id


@pytest.mark.asyncio
async def test_api_names_recording_after_its_run_is_deleted(client, authed_app):
    _app, factory = authed_app
    sp, _vs, task_id, rec_id = await _seed(factory)
    from vts.db.models import Task
    async with factory() as session:
        await session.delete(await session.get(Task, task_id))
        await session.commit()

    rows = (await client.get(f"/api/speakers/{sp}/samples")).json()
    assert len(rows) == 1
    assert rows[0]["source_task_id"] is None
    assert rows[0]["source_recording_id"] == str(rec_id)
    assert rows[0]["source_recording_title"] == "Звонок Насти"
    assert rows[0]["source_recorded_at"].startswith("2026-10-16T09:30:00")


@pytest.mark.asyncio
async def test_untitled_recording_sends_its_source_url(client, authed_app):
    """An untitled upload is named from source_url by the client (displayNameFor)."""
    _app, factory = authed_app
    sp, *_ = await _seed(factory, title=None, url="file://19.05.2026 22.10.m4a")
    row = (await client.get(f"/api/speakers/{sp}/samples")).json()[0]
    assert row["source_recording_title"] is None
    assert row["source_recording_url"] == "file://19.05.2026 22.10.m4a"


@pytest.mark.asyncio
async def test_sample_kept_with_null_source_after_recording_deleted(client, authed_app):
    _app, factory = authed_app
    sp, vs_id, _task_id, rec_id = await _seed(factory)
    from sqlalchemy import text
    async with factory() as session:
        await session.execute(text("UPDATE tasks SET recording_id = NULL"))
        await session.execute(text("DELETE FROM recordings WHERE id = :i"), {"i": rec_id})
        await session.commit()

    rows = (await client.get(f"/api/speakers/{sp}/samples")).json()
    assert [r["id"] for r in rows] == [str(vs_id)]
    assert rows[0]["source_recording_id"] is None
    assert rows[0]["source_recording_title"] is None
    assert rows[0]["source_recorded_at"] is None


def test_backfill_is_exact(monkeypatch):
    monkeypatch.setenv("VTS_DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("VTS_ENVIRONMENT", "dev")
    monkeypatch.delenv("VTS_ALLOW_PROD_MIGRATIONS", raising=False)
    _reset_schema()
    cfg = _alembic_config()
    try:
        command.upgrade(cfg, "0043_recordings_archived_at")
        ids = {k: uuid.uuid4() for k in ("rec", "task", "task_norec", "sp", "s_run", "s_norec", "s_none")}
        emb = "[" + ",".join(["0"] * 256) + "]"
        sample = (
            "INSERT INTO voice_samples (id, speaker_id, embedding, embedding_model, audio, "
            "audio_format, duration_sec, source_task_id, created_at) VALUES (:id, :sp, "
            "CAST(:e AS vector), 'm', 'a', 'wav', 1, :t, now())"
        )
        _sql([
            ("INSERT INTO users (id, username, created_at) VALUES (:u, 'bf', now())", {"u": USER}),
            ("INSERT INTO recordings (id, user_id, artifact_dir, created_at, updated_at) "
             "VALUES (:r, :u, '/a', now(), now())", {"r": ids["rec"], "u": USER}),
            ("INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, recording_id, "
             "created_at, updated_at) VALUES (:t, :u, 'x', 'completed', '/a', '{}', :r, now(), now())",
             {"t": ids["task"], "u": USER, "r": ids["rec"]}),
            ("INSERT INTO tasks (id, user_id, source_url, status, artifact_dir, options, "
             "created_at, updated_at) VALUES (:t, :u, 'y', 'completed', '/b', '{}', now(), now())",
             {"t": ids["task_norec"], "u": USER}),
            ("INSERT INTO speakers (id, user_id, name, created_at, updated_at) "
             "VALUES (:s, :u, 'A', now(), now())", {"s": ids["sp"], "u": USER}),
            (sample, {"id": ids["s_run"], "sp": ids["sp"], "e": emb, "t": ids["task"]}),
            (sample, {"id": ids["s_norec"], "sp": ids["sp"], "e": emb, "t": ids["task_norec"]}),
            (sample, {"id": ids["s_none"], "sp": ids["sp"], "e": emb, "t": None}),
        ])
        command.upgrade(cfg, "head")
        got = {
            r["id"]: r["source_recording_id"]
            for r in _sql([("SELECT id, source_recording_id FROM voice_samples", {})])
        }
        assert got == {ids["s_run"]: ids["rec"], ids["s_norec"]: None, ids["s_none"]: None}
        command.downgrade(cfg, "0043_recordings_archived_at")
        command.upgrade(cfg, "head")
    finally:
        _reset_schema()


def test_source_recording_id_is_indexed(monkeypatch):
    """Deleting a recording sets its samples' link to NULL, and the registry
    joins on it: without an index each delete scans voice_samples."""
    monkeypatch.setenv("VTS_DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("VTS_ENVIRONMENT", "dev")
    monkeypatch.delenv("VTS_ALLOW_PROD_MIGRATIONS", raising=False)
    _reset_schema()
    cfg = _alembic_config()
    query = (
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'voice_samples' "
        "AND indexname = 'ix_voice_samples_source_recording_id'"
    )
    try:
        command.upgrade(cfg, "head")
        rows = _sql([(query, {})])
        assert [r["indexdef"] for r in rows] == [
            "CREATE INDEX ix_voice_samples_source_recording_id ON public.voice_samples "
            "USING btree (source_recording_id)"
        ]
        command.downgrade(cfg, "0043_recordings_archived_at")
        assert _sql([(query, {})]) == []
    finally:
        _reset_schema()
