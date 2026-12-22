"""vts-8h99: media lives until the task is archived.

The end of a processing run used to delete media older than `media_ttl_hours`
(and all of it when that was 0). A recording owns its content, so a run no
longer touches the media; only archiving removes it.
"""
from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

import vts.core.config as config_module
from vts.api._helpers.artifact_store import archive_artifact_dir
from vts.core.config import Settings, _normalize_yaml_overrides
from vts.db.base import Base
from vts.db.models import Task, TaskStatus, User
from vts.pipeline.context import PipelineContext
from vts.pipeline.processor import TaskProcessor

from _db import make_test_engine


class _Bus:
    async def publish_event(self, **kwargs) -> None:
        return None

    async def clear_pause_request(self, task_id) -> None:
        return None

    async def is_pause_requested(self, task_id) -> bool:
        return False


def _age(path: Path, hours: float) -> None:
    then = time.time() - hours * 3600
    os.utime(path, (then, then))


@pytest.mark.asyncio
async def test_a_run_keeps_media_older_than_the_old_ttl(tmp_path, monkeypatch) -> None:
    engine = make_test_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    uid, tid = uuid.uuid4(), uuid.uuid4()
    artifact = tmp_path / "task"
    media = artifact / "media"
    media.mkdir(parents=True)
    old_media = media / "audio_16k.wav"
    old_media.write_bytes(b"RIFF")
    _age(old_media, 100)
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

    bus = _Bus()
    proc = TaskProcessor.__new__(TaskProcessor)
    proc.session_factory = session_factory
    proc.bus = bus
    # media_ttl_hours is deliberately still supplied: a run that ignores it
    # must keep the file, one that honours it (72 < 100 h) would delete it.
    proc.settings = SimpleNamespace(
        features_donor_clone=False,
        metrics_enabled=False,
        metrics_jsonl_path=None,
        media_ttl_hours=72,  # stale value on purpose
        services_database_write_throttle_ms=0,
        timezone=None,
    )
    proc._task_metrics = {}
    proc._task_n_ctx = {}
    ctx = PipelineContext.__new__(PipelineContext)
    ctx.session_factory = session_factory
    ctx.bus = bus
    ctx.settings = proc.settings
    proc._ctx = ctx

    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: [])

    async def _noop_push(session, user_id, payload) -> None:
        return None

    monkeypatch.setattr(proc._ctx, "send_push_safe", _noop_push)

    await proc.process_task(tid)

    async with session_factory() as session:
        status = (await session.get(Task, tid)).status
    assert status == TaskStatus.completed
    assert old_media.exists()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


def test_settings_ignore_a_stale_media_ttl_key(monkeypatch) -> None:
    # Through the real settings source, as a deployed config.yaml would arrive.
    monkeypatch.setattr(
        config_module,
        "_load_yaml_overrides",
        lambda: _normalize_yaml_overrides(
            {"media_ttl": {"hours": 72}, "event_throttle": {"hz": 7}}
        ),
    )

    settings = Settings()

    assert settings.event_throttle_hz == 7  # the yaml was read ...
    assert not hasattr(settings, "media_ttl_hours")  # ... and the stale key dropped


def test_archive_still_removes_media(tmp_path: Path) -> None:
    media = tmp_path / "media" / "audio_16k.wav"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"RIFF")
    task = SimpleNamespace(artifact_dir=str(tmp_path))

    archive_artifact_dir(task.artifact_dir, None)

    assert not media.exists()
