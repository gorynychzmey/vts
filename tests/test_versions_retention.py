"""Kept result versions are removed once they are old enough (vts-wzoc).

The sweep deletes user data, so most of these tests say what it must leave
alone: everything of a recording a run may still go back to, a version still
being built or moved, one whose age is not known, and one whose recording is
in use right now.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select

import vts.worker.main as worker_main
from tests.test_rerun_lifecycle import (  # noqa: F401 - _no_embeddings is an autouse fixture
    _files,
    _no_embeddings,
    _processor,
    _recording_state,
    _targets,
)
from tests.test_reprocess_start import (  # noqa: F401 - _wire_redis is an autouse fixture
    BASE_OPTIONS,
    USER_ID,
    _seed,
    _stage,
    _start,
    _wire_redis,
    _write,
)
from vts.db.models import DeliveryAttempt, Recording, Task, TaskStatus, utcnow
from vts.db.repo import Repo
from vts.services.recording_versions import version_manifest

NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)
# 60 days before NOW, written out: 23 October 2026, noon.
A_SECOND_TOO_OLD = "2026-10-23T11:59:59+00:00"
EXACTLY_60_DAYS = "2026-10-23T12:00:00+00:00"
A_SECOND_TOO_YOUNG = "2026-10-23T12:00:01+00:00"
OLD = "2026-01-10T08:00:00+00:00"


async def _sweep(factory, *, days: int = 60, now: datetime = NOW):
    from vts.services.versions_retention import sweep_versions

    return await sweep_versions(factory, retention_days=days, now=now)


def _version(root: Path, name: str, created_at: object = OLD, **manifest) -> Path:
    """A published version holding ten bytes besides its manifest."""
    directory = root / "versions" / name
    _write(root, f"versions/{name}/outputs/transcript.txt", "ten bytes!")
    _write(root, f"versions/{name}/manifest.json", json.dumps({
        "reason": "reprocess", "created_at": created_at, "pending_move": False, **manifest,
    }))
    return directory


def _names(root: Path) -> list[str]:
    return sorted(p.name for p in (root / "versions").iterdir())


def _size(directory: Path) -> int:
    return sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())


async def _set_run(factory, run_id, status: TaskStatus, **options) -> None:
    async with factory() as session:
        run = await session.get(Task, run_id)
        run.status = status
        run.options = {**run.options, **options}
        await session.commit()


async def _complete(factory, run_id) -> None:
    from vts.services.reprocess import on_rerun_completed

    async with factory() as session:
        run = await Repo(session).lock_task(run_id)
        await on_rerun_completed(session, run)
        await Repo(session).set_task_status(run, TaskStatus.completed)
        await session.commit()


def _age(root: Path, version_id: str, created_at: str = OLD) -> None:
    path = root / "versions" / version_id / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**manifest, "created_at": created_at}), encoding="utf-8")


# --- age ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_only_versions_older_than_the_setting_go(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    await _seed(factory, root)
    expired = _version(root, "001-20261023T115959", A_SECOND_TOO_OLD)
    _version(root, "002-20261023T120000", EXACTLY_60_DAYS)
    _version(root, "003-20261023T120001", A_SECOND_TOO_YOUNG)
    freed = _size(expired)
    results = _files(root)

    done = await _sweep(factory)

    assert _names(root) == ["002-20261023T120000", "003-20261023T120001"]
    assert (done.removed, done.freed_bytes, done.failed) == (1, freed, 0)
    # The recording's current results are not part of any version.
    assert _files(root) == results


@pytest.mark.asyncio
async def test_the_age_is_the_manifests_whatever_its_time_zone(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    await _seed(factory, root)
    # 13:59:59 at +02:00 is 11:59:59 UTC; 14:00:01 is 12:00:01.
    _version(root, "001-20261023T115959", "2026-10-23T13:59:59+02:00")
    _version(root, "002-20261023T120001", "2026-10-23T14:00:01+02:00")

    await _sweep(factory)

    # Both directories were made just now, so the directory's own time would
    # have kept both.
    assert _names(root) == ["002-20261023T120001"]


@pytest.mark.asyncio
async def test_zero_keeps_every_version(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    await _seed(factory, root)
    _version(root, "001-19990101T000000", "1999-01-01T00:00:00+00:00")

    done = await _sweep(factory, days=0)

    assert _names(root) == ["001-19990101T000000"]
    assert done.removed == 0


@pytest.mark.asyncio
async def test_a_retention_longer_than_any_date_keeps_every_version(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    await _seed(factory, root)
    _version(root, "001-20260110T080000")

    done = await _sweep(factory, days=10**12)

    assert _names(root) == ["001-20260110T080000"]
    assert (done.removed, done.failed) == (0, 0)


# --- what a run may still go back to --------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", ["queued", "running", "waiting", "paused", "awaiting_input", "failed"],
)
async def test_nothing_goes_while_the_recording_has_an_unfinished_run(
    authed_app, tmp_path, status,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    first, _rec = await _seed(factory, root)
    names = ["001-20260110T080000", "002-20260110T080001"]
    for name in names:
        _version(root, name)
    await _set_run(factory, first, TaskStatus(status))

    done = await _sweep(factory)

    assert _names(root) == names
    assert (done.removed, done.unfinished) == (0, 1)

    await _set_run(factory, first, TaskStatus.completed)
    assert (await _sweep(factory)).removed == 2
    assert _names(root) == []


@pytest.mark.asyncio
async def test_an_unfinished_run_without_the_link_is_still_the_recordings(authed_app, tmp_path):
    """A legacy run reaches its recording only through `source_task_id`."""
    _app, factory = authed_app
    root = tmp_path / "art"
    first, _rec = await _seed(factory, root)
    _version(root, "001-20260110T080000")
    async with factory() as session:
        run = await session.get(Task, first)
        run.recording_id = None
        run.status = TaskStatus.paused
        await session.commit()

    done = await _sweep(factory)

    assert (done.removed, done.unfinished) == (0, 1)
    assert _names(root) == ["001-20260110T080000"]


@pytest.mark.asyncio
async def test_a_run_that_became_unfinished_after_the_first_look_is_seen(
    authed_app, tmp_path, monkeypatch,
):
    """The check is read under the recording's lock, not before it."""
    from vts.services import versions_retention

    _app, factory = authed_app
    root = tmp_path / "art"
    first, _rec = await _seed(factory, root)
    _version(root, "001-20260110T080000")
    loop = asyncio.get_running_loop()
    scan, looks = versions_retention._scan, []

    def _scan_then_queue(*args):
        found = scan(*args)
        looks.append(found)
        if len(looks) == 1:
            asyncio.run_coroutine_threadsafe(
                _set_run(factory, first, TaskStatus.queued), loop,
            ).result(timeout=10)
        return found

    monkeypatch.setattr(versions_retention, "_scan", _scan_then_queue)

    done = await _sweep(factory)

    assert len(looks) == 1
    assert _names(root) == ["001-20260110T080000"]
    assert (done.removed, done.unfinished) == (0, 1)


@pytest.mark.asyncio
async def test_a_cancelled_rerun_keeps_its_base_until_it_is_deleted(authed_app, client, tmp_path):
    """`canceled` is a finished status, yet deleting such a rerun restores its
    base: the worker stopped it for a delete that has not been finished."""
    _app, factory = authed_app
    root = tmp_path / "art"
    first, rec_id = await _seed(factory, root)
    before = await _recording_state(factory, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    base = run.options["base_version"]
    _age(root, base)
    await _set_run(factory, run.id, TaskStatus.canceled, delete_requested=True)

    done = await _sweep(factory)

    assert _names(root) == [base]
    assert (done.removed, done.unfinished) == (0, 1)
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})
    assert resp.status_code == 200, resp.text
    after = await _recording_state(factory, rec_id)
    assert after["source_task_id"] == first
    assert after["prompt_results"] == before["prompt_results"]
    assert (root / "summary/final.md").read_text() == "# summary"


@pytest.mark.asyncio
async def test_a_directory_another_task_points_at_is_left_alone(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    await _seed(factory, root)
    _version(root, "001-20260110T080000")
    async with factory() as session:
        other = await Repo(session).create_task(
            user_id=USER_ID, source_url="https://example.com/other", options={},
            artifact_dir=str(root),
        )
        other.status = TaskStatus.completed
        await session.commit()

    done = await _sweep(factory)

    assert _names(root) == ["001-20260110T080000"]
    assert done.removed == 0


# --- directories that are not finished versions, or of unknown age -------------


@pytest.mark.asyncio
async def test_unfinished_and_unreadable_directories_are_left_alone(
    authed_app, tmp_path, caplog,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    _version(root, "001-20260110T080000", pending_move=True)
    _version(root, ".tmp-002-20260110T080000")
    _write(root, "versions/003-20260110T080000/outputs/transcript.txt", "no manifest")
    _write(root, "versions/004-20260110T080000/manifest.json", '{"created_at": "2026-01')
    _write(root, "versions/005-20260110T080000/manifest.json", "[]")
    _version(root, "006-20260110T080000", "last winter")
    _version(root, "007-20260110T080000", None)
    _version(root, "008-20260110T080000", 1_700_000_000)
    _version(root, "009-20260110T080000", "2026-01-10T08:00:00")  # no time zone
    _write(root, "versions/010-20260110T080000/manifest.json", b"\xff\xfe\x00")
    _version(root, "notes")
    _version(root, "011-20260110T080000")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    _write(outside, "manifest.json", json.dumps({"created_at": OLD}))
    (root / "versions/012-20260110T080000").symlink_to(outside)
    before = _names(root)

    with caplog.at_level(logging.WARNING, logger="vts.services.versions_retention"):
        done = await _sweep(factory)

    assert _names(root) == [name for name in before if name != "011-20260110T080000"]
    assert (outside / "manifest.json").is_file()
    assert (done.removed, done.unreadable) == (1, 8)
    [warning] = [r.getMessage() for r in caplog.records]
    assert warning == (
        "versions-gc: left 8 version(s) of unknown age alone: "
        + ", ".join(f"{rec_id}/{number}-20260110T080000" for number in (
            "003", "004", "005", "006", "007", "008", "009", "010",
        ))
    )


@pytest.mark.asyncio
async def test_a_recording_without_a_directory_touches_nothing(
    authed_app, tmp_path, monkeypatch,
):
    """`Path("")` is the working directory, not the recording's."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    here = tmp_path / "cwd"
    _version(here, "001-20260110T080000")
    monkeypatch.chdir(here)
    async with factory() as session:
        (await session.get(Recording, rec_id)).artifact_dir = ""
        await session.commit()

    assert (await _sweep(factory)).removed == 0
    assert _names(here) == ["001-20260110T080000"]


# --- locking ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_locked_recording_is_skipped_and_the_next_one_is_not(authed_app, tmp_path):
    _app, factory = authed_app
    roots = [tmp_path / "a", tmp_path / "b"]
    recs = [(await _seed(factory, root))[1] for root in roots]
    for root in roots:
        _version(root, "001-20260110T080000")

    async with factory() as holder:
        await holder.execute(select(Recording).where(Recording.id == recs[0]).with_for_update())
        done = await asyncio.wait_for(_sweep(factory), timeout=20)
        await holder.rollback()

    assert _names(roots[0]) == ["001-20260110T080000"]
    assert _names(roots[1]) == []
    assert (done.removed, done.locked) == (1, 1)
    assert (await _sweep(factory)).removed == 1
    assert _names(roots[0]) == []


@pytest.mark.asyncio
async def test_a_start_that_has_only_inserted_its_run_is_not_raced(authed_app, tmp_path):
    """A start inserts its run before it locks the recording; the insert's
    reference to the recording already keeps the sweep off it."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    _version(root, "001-20260110T080000")

    async with factory() as starting:
        recording = await starting.get(Recording, rec_id)
        await Repo(starting).create_task_for_recording(recording, {}, user_id=USER_ID)
        done = await asyncio.wait_for(_sweep(factory), timeout=20)
        await starting.rollback()

    assert _names(root) == ["001-20260110T080000"]
    assert (done.removed, done.locked) == (0, 1)


async def _lockable(factory, rec_id) -> bool:
    async with factory() as session:
        return await session.scalar(
            select(Recording.id).where(Recording.id == rec_id).with_for_update(skip_locked=True)
        ) is not None


@pytest.mark.asyncio
async def test_files_go_off_the_event_loop_under_that_recordings_lock_only(
    authed_app, tmp_path, monkeypatch,
):
    from vts.services import versions_retention

    _app, factory = authed_app
    roots = [tmp_path / "a", tmp_path / "b"]
    recs = [(await _seed(factory, root))[1] for root in roots]
    for root in roots:
        _version(root, "001-20260110T080000")
    loop = asyncio.get_running_loop()
    seen: dict[str, list[bool]] = {}

    def _rmtree(path, *args, **kwargs):
        # Answered by the event loop: it would time out if the sweep held it.
        async def _probe():
            return [await _lockable(factory, rec_id) for rec_id in recs]

        seen[Path(path).parents[1].name] = asyncio.run_coroutine_threadsafe(
            _probe(), loop,
        ).result(timeout=10)
        shutil.rmtree(path, *args, **kwargs)

    monkeypatch.setattr(versions_retention, "_rmtree", _rmtree)

    done = await _sweep(factory)

    assert done.removed == 2
    assert seen == {"a": [False, True], "b": [True, False]}


@pytest.mark.asyncio
async def test_a_cancelled_sweep_holds_the_lock_until_its_thread_is_done(
    authed_app, tmp_path, monkeypatch,
):
    from vts.services import versions_retention

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    for name in ("001-20260110T080000", "002-20260110T080001"):
        _version(root, name)
    loop = asyncio.get_running_loop()
    entered, go_on = asyncio.Event(), threading.Event()

    def _rmtree(path, *args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert go_on.wait(timeout=20)
        shutil.rmtree(path, *args, **kwargs)

    monkeypatch.setattr(versions_retention, "_rmtree", _rmtree)
    sweep = asyncio.create_task(_sweep(factory))
    await asyncio.wait_for(entered.wait(), timeout=10)

    sweep.cancel()
    held = not await _lockable(factory, rec_id)
    running = not sweep.done()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(sweep, timeout=10)

    assert (held, running) == (True, True)
    # The version it was at is gone whole; it went on to no other.
    assert _names(root) == ["002-20260110T080001"]
    assert await _lockable(factory, rec_id)


# --- failures -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_removal_that_stops_half_way_is_finished_by_the_next_sweep(
    authed_app, tmp_path, monkeypatch,
):
    from vts.services import versions_retention
    from vts.services.recording_versions import _next_version_id
    from vts.services.reprocess import _retry_versions

    _app, factory = authed_app
    root = tmp_path / "art"
    first, _rec = await _seed(factory, root)
    half, whole = "001-20260110T080000", "002-20260110T080001"
    _version(root, half, reason=f"retry-{first}")
    _version(root, whole)

    def _half_way(path, *args, **kwargs):
        if half in Path(path).name:
            (Path(path) / "outputs/transcript.txt").unlink()
            raise OSError("disk error")
        shutil.rmtree(path, *args, **kwargs)

    monkeypatch.setattr(versions_retention, "_rmtree", _half_way)
    done = await _sweep(factory)

    # The other version of the same recording went all the same.
    assert (done.removed, done.failed) == (1, 1)
    # What is left is no version to anybody.
    [remains] = _names(root)
    recording = SimpleNamespace(artifact_dir=str(root))
    with pytest.raises(FileNotFoundError):
        version_manifest(recording, half)
    assert list(_retry_versions(recording, first, {})) == []
    assert _next_version_id(recording).startswith("001-")
    left = _size(root / "versions" / remains)

    monkeypatch.setattr(versions_retention, "_rmtree", shutil.rmtree)
    done = await _sweep(factory)

    assert _names(root) == []
    assert (done.removed, done.freed_bytes, done.failed) == (1, left, 0)


@pytest.mark.asyncio
async def test_the_start_up_recovery_leaves_the_remains_to_the_sweep(authed_app, tmp_path):
    from vts.services.recording_versions import REMOVED_PREFIX
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app
    root = tmp_path / "art"
    await _seed(factory, root)
    name = f"{REMOVED_PREFIX}001-20260110T080000"
    _version(root, name, run_id=str(uuid.uuid4()), moved_in=["outputs/transcript.txt"])
    files = _files(root)

    async with factory() as session:
        assert await recover_interrupted_starts(session) == 0

    assert _names(root) == [name]
    assert _files(root) == files


@pytest.mark.asyncio
async def test_one_failing_recording_does_not_stop_the_others(
    authed_app, tmp_path, monkeypatch, caplog,
):
    from vts.services import versions_retention

    _app, factory = authed_app
    roots = {name: tmp_path / name for name in ("a", "b", "c")}
    for root in roots.values():
        await _seed(factory, root)
        _version(root, "001-20260110T080000")
    scan = versions_retention._scan

    def _broken(root, *args):
        if Path(root).name == "b":
            raise PermissionError("no")
        return scan(root, *args)

    monkeypatch.setattr(versions_retention, "_scan", _broken)
    with caplog.at_level(logging.ERROR, logger="vts.services.versions_retention"):
        done = await _sweep(factory)

    assert {name: _names(root) for name, root in roots.items()} == {
        "a": [], "b": ["001-20260110T080000"], "c": [],
    }
    assert (done.removed, done.failed) == (2, 1)
    assert len(caplog.records) == 1


# --- readers of a version that is gone ----------------------------------------


@pytest.mark.asyncio
async def test_a_completed_rerun_works_on_without_its_base(authed_app, client, tmp_path, caplog):
    from vts.delivery.queue import enqueue_deliveries
    from vts.services.reprocess import (
        recover_failed_reruns,
        recover_interrupted_starts,
    )
    from vts.services.storage import task_log_path

    _app, factory = authed_app
    root = tmp_path / "art"
    targets = await _targets(factory, ["a"])
    _first, rec_id = await _seed(factory, root)
    run = await _start(
        factory, rec_id,
        options={**BASE_OPTIONS, "delivery": [{"deliver_to": str(targets["a"])}]},
        start_stage=_stage("delivery"), resend=False,
    )
    # As if started in January, id included.
    base = "001-20260110T080000"
    (root / "versions" / run.options["base_version"]).rename(root / "versions" / base)
    _age(root, base)
    async with factory() as session:
        run = await session.get(Task, run.id)
        run.options = {**run.options, "base_version": base}
        await session.commit()
    await _complete(factory, run.id)
    results = _files(root)

    assert (await _sweep(factory)).removed == 1
    assert _names(root) == []

    # The log keeps its name: only the option is read.
    assert task_log_path(root / "logs", run.id, run.options) == root / f"logs/{run.id}.log"
    # Not known where it was sent before: nothing is sent twice.
    async with factory() as session:
        assert await enqueue_deliveries(
            Repo(session), await session.get(Task, run.id), max_attempts=3, now=utcnow(),
        ) == 0
    # The start-up sweeps find nothing to do.
    async with factory() as session:
        assert await recover_interrupted_starts(session) == 0
        assert await recover_failed_reruns(session) == []

    # A new reprocess makes a version of its own, numbered from one again,
    # and its failure or delete still finds it.
    again = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    new_base = again.options["base_version"]
    assert new_base.startswith("001-2") and new_base != base
    assert _names(root) == [new_base]
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(again.id)]})
    assert resp.status_code == 200, resp.text
    assert (await _recording_state(factory, rec_id))["source_task_id"] == run.id
    assert _files(root) == results

    # Deleting the completed run whose base is gone changes no result, and is
    # nothing to warn about.
    caplog.clear()
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})
    assert [r.getMessage() for r in caplog.records if r.name == "vts.services.reprocess"] == []
    assert resp.status_code == 200, resp.text
    async with factory() as session:
        assert await session.get(Task, run.id) is None
    assert _files(root) == results


@pytest.mark.asyncio
async def test_a_base_removed_right_after_completion_costs_no_delivery(
    authed_app, tmp_path, monkeypatch,
):
    """A run is finished from its commit on, and its deliveries are queued
    after it: a sweep in between takes a base that is old enough (the run was
    paused for long). A target added in the dialog still gets its delivery."""
    _app, factory = authed_app
    root = tmp_path / "art"
    targets = await _targets(factory, ["sent", "added"])
    sent = [{"deliver_to": str(targets["sent"])}]
    _first, rec_id = await _seed(factory, root, run_options={"delivery": sent})
    async with factory() as session:
        (await session.get(Recording, rec_id)).options = {**BASE_OPTIONS, "delivery": sent}
        await session.commit()
    run = await _start(
        factory, rec_id,
        options={**BASE_OPTIONS, "delivery": [*sent, {"deliver_to": str(targets["added"])}]},
        start_stage=_stage("delivery"), resend=False,
    )
    _age(root, run.options["base_version"])
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: [])
    proc = _processor(factory, tmp_path, monkeypatch)
    swept = []

    async def _push_while_the_sweep_runs(session, user_id, payload) -> None:
        swept.append((await _sweep(factory)).removed)

    monkeypatch.setattr(proc._ctx, "send_push_safe", _push_while_the_sweep_runs)

    await proc.process_task(run.id)

    assert swept == [1]
    async with factory() as session:
        rows = (await session.scalars(
            select(DeliveryAttempt.target_id).where(DeliveryAttempt.task_id == run.id)
        )).all()
    assert list(rows) == [targets["added"]]


# --- settings and the worker's loop -------------------------------------------


def test_the_settings_and_their_environment_names(monkeypatch):
    from vts.core.config import Settings, _normalize_yaml_overrides

    defaults = Settings()
    assert defaults.versions_retention_days == 60
    assert defaults.versions_gc_interval_seconds == 86_400

    monkeypatch.setenv("VTS_VERSIONS_RETENTION_DAYS", "30")
    monkeypatch.setenv("VTS_VERSIONS_GC_INTERVAL_SECONDS", "600")
    changed = Settings()
    assert (changed.versions_retention_days, changed.versions_gc_interval_seconds) == (30, 600)

    monkeypatch.setenv("VTS_VERSIONS_RETENTION_DAYS", "0")
    assert Settings().versions_retention_days == 0
    monkeypatch.setenv("VTS_VERSIONS_RETENTION_DAYS", "-1")
    with pytest.raises(ValidationError):
        Settings()

    yaml = _normalize_yaml_overrides({"versions": {"retention_days": 7, "gc_interval_seconds": 60}})
    assert yaml["versions_retention_days"] == 7
    assert yaml["versions_gc_interval_seconds"] == 60


@pytest.mark.asyncio
async def test_the_loop_ticks_after_the_delay_then_on_the_interval(monkeypatch, caplog):
    from vts.services.versions_retention import SweepResult

    naps: list[float] = []

    async def _sleep(seconds):
        naps.append(seconds)
        if len(naps) == 4:
            raise asyncio.CancelledError

    calls: list[tuple] = []

    async def _tick(session_factory, *, retention_days, now):
        calls.append((session_factory, retention_days, now.tzinfo is not None, len(naps)))
        if len(calls) == 1:
            raise RuntimeError("database gone")
        return SweepResult(
            removed=2, audio_dropped=7, freed_bytes=3_500_000, unfinished=1, locked=4, unreadable=5, failed=6,
        )

    monkeypatch.setattr(worker_main, "asyncio", SimpleNamespace(sleep=_sleep))
    monkeypatch.setattr(worker_main, "sweep_versions", _tick)
    monkeypatch.setattr(worker_main, "get_settings", lambda: SimpleNamespace(
        versions_retention_days=90, versions_gc_interval_seconds=86_400,
    ))

    with caplog.at_level(logging.INFO, logger="vts.worker"):
        with pytest.raises(asyncio.CancelledError):
            await worker_main._versions_gc_loop()

    assert naps == [5, 86_400, 86_400, 86_400]
    assert calls == [
        (worker_main.SessionLocal, 90, True, 1),
        (worker_main.SessionLocal, 90, True, 2),
        (worker_main.SessionLocal, 90, True, 3),
    ]
    line = (
        "versions-gc: removed 2 version(s) (kept for 90 days, 0 = forever) "
        "and the audio of 7 more, freed 3500000 bytes; "
        "skipped 1 recording(s) with an unfinished run and 4 in use; "
        "5 version(s) of unknown age, 6 failure(s)"
    )
    assert [r.getMessage() for r in caplog.records] == [
        "versions-gc loop iteration failed", line, line,
    ]


def stub_worker_loop(monkeypatch, *, days: int = 60) -> asyncio.Event:
    """`worker_loop` with nothing real around it: no Redis, no runs, no
    recovery, and background loops that do nothing. Returns the event set once
    it serves the queue."""
    ticking = asyncio.Event()

    async def _nothing(*args, **kwargs):
        return None

    async def _forever(*args, **kwargs):
        await asyncio.Event().wait()

    class _PubSub:
        subscribe = unsubscribe = aclose = _nothing

        async def listen(self):
            await asyncio.Event().wait()
            yield None

    class _Pool:
        active_count = 0

        def __init__(self, **kwargs):
            pass

        async def tick(self):
            ticking.set()
            return 0

        cancel_all = _nothing

    monkeypatch.setattr(worker_main, "get_settings", lambda: SimpleNamespace(
        redis_url="redis://x.invalid", redis_prefix="t:", worker_max_active_tasks=1,
        progress_weights_enabled=False, upload_gc_enabled=False, session_gc_enabled=False,
        versions_retention_days=days,
    ))
    monkeypatch.setattr(worker_main, "make_redis", lambda url: SimpleNamespace(
        pubsub=_PubSub, aclose=_nothing,
    ))
    for name in ("RedisBus", "LaneManager", "TaskProcessor"):
        monkeypatch.setattr(worker_main, name, lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(worker_main, "WorkerPool", _Pool)
    for name in ("recover_pending_tasks", "reconcile_diarization_jobs"):
        monkeypatch.setattr(worker_main, name, _nothing)
    monkeypatch.setattr(worker_main, "_finish_archives", _nothing)
    monkeypatch.setattr(worker_main, "delivery_loop", _forever)
    monkeypatch.setattr(worker_main, "_versions_gc_loop", _forever)
    return ticking


@pytest.mark.asyncio
@pytest.mark.parametrize("days", [60, 0])
async def test_worker_loop_runs_and_cancels_the_sweep(monkeypatch, days):
    """Also with 0, which keeps versions but not their audio."""
    log: list[str] = []
    ticking = stub_worker_loop(monkeypatch, days=days)

    async def _loop():
        log.append("started")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            log.append("cancelled")
            raise

    monkeypatch.setattr(worker_main, "_versions_gc_loop", _loop)

    worker = asyncio.create_task(worker_main.worker_loop())
    await asyncio.wait_for(ticking.wait(), timeout=5)
    await asyncio.sleep(0)
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(worker, timeout=5)

    assert log == ["started", "cancelled"]


@pytest.mark.asyncio
@pytest.mark.parametrize("loop", ["_versions_gc_loop", "_finish_archives"])
async def test_a_removal_that_does_not_end_holds_up_only_the_end_of_the_worker(
    monkeypatch, loop,
):
    """It is waited for, as the locks it holds must outlive it. On a disk that
    does not answer that takes for ever, and meanwhile deliveries went on and
    Redis stayed open: the worker was killed with both."""
    ticking = stub_worker_loop(monkeypatch)
    log: list[str] = []
    removed = asyncio.Event()

    async def _removing():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await removed.wait()
            log.append("removed")
            raise

    async def _delivering(*args):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            log.append("deliveries stopped")
            raise

    make_redis = worker_main.make_redis

    def _redis(url):
        redis = make_redis(url)

        async def _close():
            log.append("redis closed")

        redis.aclose = _close
        return redis

    monkeypatch.setattr(worker_main, loop, _removing)
    monkeypatch.setattr(worker_main, "delivery_loop", _delivering)
    monkeypatch.setattr(worker_main, "make_redis", _redis)

    worker = asyncio.create_task(worker_main.worker_loop())
    await asyncio.wait_for(ticking.wait(), timeout=5)
    await asyncio.sleep(0)
    worker.cancel()
    for _ in range(100):
        if "redis closed" in log:
            break
        await asyncio.sleep(0.01)
    assert log == ["deliveries stopped", "redis closed"]
    assert not worker.done()

    removed.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(worker, timeout=5)
    assert log == ["deliveries stopped", "redis closed", "removed"]
