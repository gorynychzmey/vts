"""The recording's files after an edit, a Retry or a delete that stopped
anywhere (vts-isid).

Files cannot be part of a commit. Whatever is left when a process ends, or a
disk refuses, is put in order by `settle_edit_files`, which may itself stop
anywhere and be called again. The first half here stops both at every single
file operation and compares the outcome byte for byte; the second half is what
users and the other code meet in such a state.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
import uuid
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_edit_apply import (  # noqa: F401 - the fixtures, two of them autouse
    _Died,
    _edit,
    _fake_steps,
    _files_at_the_first_step,
    _lock,
    _marks,
    _no_embeddings,
    _paused_rerun_from_transcription,
    _processor,
    _queued_first_run,
    _redis_bus,
    _run,
    _set,
    _without_logs,
    redis,
)
from tests.test_reprocess_start import (  # noqa: F401 - _wire_redis is an autouse fixture
    BASE_OPTIONS,
    _seed,
    _stage,
    _start,
    _versions,
    _wire_redis,
    _write,
)
from tests.test_rerun_lifecycle import _files
from vts.db.models import Recording, StepStatus, Task, TaskStatus
from vts.db.repo import Repo
from vts.pipeline.types import build_dag_steps
from vts.services import recording_versions, reprocess

T = "outputs/transcript.txt"


# --- stopping at the n-th file operation --------------------------------------


class _Faults:
    """Every operation that changes a file under `root` is counted. At the
    `at`-th:

    - "error": it fails, and the next ones work;
    - "full": it fails, and so does everything after it;
    - "died": the process is gone, so nothing after it happens either.

    A copy or a write that fails leaves half a file, a removed tree half of
    its files."""

    def __init__(self, monkeypatch, root: Path, at: int, mode: str) -> None:
        self._monkeypatch, self._root = monkeypatch, root
        self._at, self._mode = at, mode
        self.count = 0

    @property
    def fired(self) -> bool:
        return self.count >= self._at

    def _stops(self, path) -> bool:
        if not Path(path).is_relative_to(self._root):
            return False
        self.count += 1
        return self.count == self._at or (self._mode != "error" and self.count > self._at)

    def _raise(self):
        raise _Died() if self._mode == "died" else OSError("disk full")

    def __enter__(self) -> "_Faults":
        self._context = self._monkeypatch.context()
        patch = self._context.__enter__()
        real = {name: getattr(Path, name) for name in ("replace", "rename", "unlink", "write_text")}
        copy2, move, rmtree = shutil.copy2, shutil.move, shutil.rmtree

        def _moved(name):
            def _call(path, *args, **kwargs):
                if self._stops(path):
                    self._raise()
                return real[name](path, *args, **kwargs)
            return _call

        def _unlink(path, missing_ok=False):
            if path.exists() and self._stops(path):
                self._raise()
            return real["unlink"](path, missing_ok=missing_ok)

        def _write_text(path, data, *args, **kwargs):
            if self._stops(path):
                real["write_text"](path, data[: len(data) // 2], *args, **kwargs)
                self._raise()
            return real["write_text"](path, data, *args, **kwargs)

        def _copy2(source, dest, **kwargs):
            if self._stops(dest):
                data = Path(source).read_bytes()
                Path(dest).write_bytes(data[: len(data) // 2])
                self._raise()
            return copy2(source, dest, **kwargs)

        def _move(source, dest, *args, **kwargs):
            if self._stops(source):
                self._raise()
            return move(source, dest, *args, **kwargs)

        def _rmtree(path, ignore_errors=False, **kwargs):
            if Path(path).exists() and self._stops(path):
                files = sorted(p for p in Path(path).rglob("*") if p.is_file())
                for file in files[: len(files) // 2]:
                    real["unlink"](file)
                if ignore_errors and self._mode != "died":
                    return
                self._raise()
            rmtree(path, ignore_errors=ignore_errors, **kwargs)

        def _fsync(_fd):
            if self._stops(self._root):
                self._raise()

        patch.setattr(Path, "replace", _moved("replace"))
        patch.setattr(Path, "rename", _moved("rename"))
        patch.setattr(Path, "unlink", _unlink)
        patch.setattr(Path, "write_text", _write_text)
        patch.setattr(shutil, "copy2", _copy2)
        patch.setattr(shutil, "move", _move)
        patch.setattr(shutil, "rmtree", _rmtree)
        patch.setattr(os, "fsync", _fsync)
        return self

    def __exit__(self, *exc) -> None:
        self._context.__exit__(*exc)


class _Snapshot:
    """The directory and the run's columns, to start again from."""

    @classmethod
    async def take(cls, factory, root: Path, run_id, aside: Path) -> "_Snapshot":
        self = cls()
        self.factory, self.root, self.run_id, self.aside = factory, root, run_id, aside
        shutil.copytree(root, aside)
        run = await _run(factory, run_id)
        self.columns = {
            name: getattr(run, name) for name in ("options", "pending_edit", "error_message")
        }
        self.status = run.status.value
        return self

    async def put_back(self) -> None:
        shutil.rmtree(self.root)
        shutil.copytree(self.aside, self.root)
        await _set(
            self.factory, self.run_id, status=self.status,
            edit_lock_token=None, edit_lock_until=None, **self.columns,
        )


def _swap_marks(root: Path) -> list:
    return [
        mark for version in _versions(root)
        if (mark := json.loads((version / "manifest.json").read_text()).get("swapped_for"))
    ]


async def _settle(factory, run_id) -> None:
    async with factory() as session:
        run = await reprocess._lock_run(session, run_id)
        await reprocess.settle_edit_files(session, run)
        await session.commit()


async def _settle_with_faults(
    monkeypatch, factory, root: Path, run_id, mode: str, first: int = 1,
) -> int:
    """Settle again and again, each time over what the last one left and each
    time stopped later, until one is not stopped. Returns how many were."""
    at, stopped = first, 0
    while True:
        with _Faults(monkeypatch, root, at, mode) as faults:
            try:
                await _settle(factory, run_id)
            except (OSError, _Died):
                assert faults.fired
        if not faults.fired:
            return stopped
        stopped += 1
        at += 13


async def _parked_rerun(factory, root: Path, start: str) -> tuple:
    """A failed rerun whose recording shows its base again, changed since by
    the user. Returns (rec_id, run_id)."""
    if start == "transcription":
        rec_id, run_id = await _paused_rerun_from_transcription(factory, root, status="failed")
    else:
        rec_id, run_id = await _paused_rerun_from_prompts(factory, root, status="failed")
    async with factory() as session:
        assert await reprocess.recover_failed_reruns(session) == [run_id]
    _write(root, "summary/final.md", "changed while parked")
    return rec_id, run_id


async def _paused_rerun_from_prompts(factory, root: Path, *, status="paused") -> tuple:
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    _write(root, T, "of the rerun")
    _write(root, "summary/final.md", "partial")
    await _set(factory, run.id, status=status)
    return rec_id, run.id


async def _first_run(factory, root: Path, *, status="paused") -> tuple:
    run_id, rec_id = await _queued_first_run(factory, root)
    _write(root, T, "words")
    _write(root, "outputs/transcript.json", json.dumps({"entries": [{"text": "words"}]}))
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.transcript_path = str(root / T)
        await session.commit()
    await _set(factory, run_id, status=status, steps={
        name: StepStatus.completed for name in build_dag_steps(BASE_OPTIONS)[:-1]
    })
    return rec_id, run_id


_RUNS = {
    "a first run": _first_run,
    "a paused rerun": _paused_rerun_from_transcription,
    "a paused rerun, an earlier start": _paused_rerun_from_prompts,
    "a parked rerun": lambda factory, root: _parked_rerun(factory, root, "transcription"),
    "a parked rerun, an earlier start": lambda factory, root: _parked_rerun(
        factory, root, "prompts",
    ),
}
_MODES = ["error", "full", "died"]


async def _start_an_edit(client, factory, redis, run_id) -> None:
    held = await _lock(client, run_id)
    async with factory() as session:
        await reprocess.submit_edit(
            session, _redis_bus(redis), await session.get(Task, run_id),
            lock_token=uuid.UUID(held["token"]), options={**BASE_OPTIONS, "language": "de"},
            start_stage=_stage("transcription"), resend=True,
        )


async def _retry(factory, run_id) -> None:
    """What a Resume of a failed rerun does, up to its commit."""
    async with factory() as session:
        run = await session.get(Task, run_id)
        try:
            await reprocess.on_rerun_retry(session, run)
            await session.commit()
        except Exception:
            await reprocess.undo_failed_retry(session, run_id)
            raise


@pytest.mark.asyncio
@pytest.mark.parametrize(("run_of", "mode"), [
    *((run_of, mode) for run_of in _RUNS for mode in ("error", "died")),
    # The edit's own undo stops too. The richest run is enough for it.
    ("a parked rerun, an earlier start", "full"),
])
async def test_an_edit_that_stops_anywhere_leaves_files_that_can_be_settled(
    authed_app, client, redis, tmp_path, monkeypatch, run_of, mode,
):
    """The edit is stopped at each of its file operations in turn, and each
    settle after it as well. The files end up those of the rows: the run's
    before the edit, or, once it committed, those the edit left."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _RUNS[run_of](factory, root)
    before = _files(root)
    start = await _Snapshot.take(factory, root, run_id, tmp_path / "aside")

    at, settles_stopped = 1, 0
    while True:
        with _Faults(monkeypatch, root, at, mode) as faults:
            try:
                await _start_an_edit(client, factory, redis, run_id)
                committed = True
            except (OSError, _Died):
                committed = False
        if committed:
            break
        assert faults.fired
        # Another operation first for each: all of them would take minutes, and
        # `test_a_settle_that_stops_anywhere_can_be_done_again` has them all.
        settles_stopped += await _settle_with_faults(
            monkeypatch, factory, root, run_id, mode, first=at % 5 + 1,
        )
        assert _files(root) == before, f"stopped at operation {at}"
        assert (_marks(root), _swap_marks(root)) == ([], []), f"stopped at operation {at}"
        await start.put_back()
        at += 1

    # The commit came through, so nothing of the edit was left out.
    assert not faults.fired
    assert at > 10
    if mode == "error":
        # A single one is over by the time the edit itself puts the files back.
        assert settles_stopped == 0
    else:
        assert settles_stopped > 0
    edited = _files(root)
    assert T not in edited
    await _settle_with_faults(monkeypatch, factory, root, run_id, mode)
    assert _files(root) == edited
    # Not the mark of a base's predecessor: that one is never looked at again.
    options = (await _run(factory, run_id)).options
    assert reprocess._marked_edits(SimpleNamespace(artifact_dir=str(root)), run_id, options) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("start", ["transcription", "prompts"])
async def test_a_retry_that_stops_anywhere_leaves_files_that_can_be_settled(
    authed_app, tmp_path, monkeypatch, start, mode,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _parked_rerun(factory, root, start)
    parked = _files(root)
    partial = root / "versions" / (await _run(factory, run_id)).options["partial_version"]
    begin = await _Snapshot.take(factory, root, run_id, tmp_path / "aside")

    at = 1
    while True:
        with _Faults(monkeypatch, root, at, mode) as faults:
            try:
                await _retry(factory, run_id)
                break
            except (OSError, _Died):
                assert faults.fired
        await _settle_with_faults(
            monkeypatch, factory, root, run_id, mode, first=at % 5 + 1,
        )
        assert _files(root) == parked, f"stopped at operation {at}"
        assert _swap_marks(root) == []
        await begin.put_back()
        at += 1

    assert at > 10 and not faults.fired
    # Committed: the run's own results, and its mark means nothing any more.
    assert _files(root)[T] == (partial / T).read_bytes()
    retried = _files(root)
    await _settle(factory, run_id)
    assert _files(root) == retried


async def _parked_edit_that_died(client, factory, redis, monkeypatch, root: Path) -> tuple:
    """A parked rerun whose edit died with both swaps done. Returns (rec_id,
    run_id, the files it was parked with)."""
    rec_id, run_id = await _parked_rerun(factory, root, "transcription")
    parked = _files(root)

    async def _die(*args, **kwargs):
        raise _Died()

    with monkeypatch.context() as dying:
        dying.setattr(reprocess, "_undo_edit_files", _die)
        dying.setattr(reprocess, "clear_results_from_stage", _die)
        with pytest.raises(_Died):
            await _start_an_edit(client, factory, redis, run_id)
    await _set(factory, run_id, pending_edit=None, edit_lock_token=None, edit_lock_until=None)
    assert (len(_marks(root)), len(_swap_marks(root))) == (1, 1)
    assert _files(root) != parked
    return rec_id, run_id, parked


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", _MODES)
async def test_a_settle_that_stops_anywhere_can_be_done_again(
    authed_app, client, redis, tmp_path, monkeypatch, mode,
):
    """Two swaps lie on top of each other. A settle that removed the lower
    one's mark while the upper one's stayed made the next put the upper one's
    files, the run's partial results, over the right ones."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id, parked = await _parked_edit_that_died(client, factory, redis, monkeypatch, root)
    begin = await _Snapshot.take(factory, root, run_id, tmp_path / "aside")

    at = 1
    while True:
        with _Faults(monkeypatch, root, at, mode) as faults:
            try:
                await _settle(factory, run_id)
            except (OSError, _Died):
                assert faults.fired
        await _settle(factory, run_id)
        assert _files(root) == parked, f"stopped at operation {at}"
        assert (_marks(root), _swap_marks(root)) == ([], [])
        if not faults.fired:
            break
        await begin.put_back()
        at += 1
    assert at > 10


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", _MODES)
async def test_a_delete_that_stops_anywhere_is_finished_by_the_next(
    authed_app, client, redis, tmp_path, monkeypatch, mode,
):
    from vts.api._helpers.recordings import finish_requested_delete

    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id, parked = await _parked_edit_that_died(client, factory, redis, monkeypatch, root)
    await _set(factory, run_id, options={
        **(await _run(factory, run_id)).options, "delete_requested": True,
    })
    begin = await _Snapshot.take(factory, root, run_id, tmp_path / "aside")

    async def _delete():
        async with factory() as session:
            return await finish_requested_delete(session, run_id)

    at = 1
    while True:
        with _Faults(monkeypatch, root, at, mode) as faults:
            try:
                assert await _delete() is not None
                break
            except (reprocess.FilesUnsettled, _Died):
                assert faults.fired
        assert (await _run(factory, run_id)).status is TaskStatus.failed
        await _settle(factory, run_id)
        assert _files(root) == parked, f"stopped at operation {at}"
        await begin.put_back()
        at += 1
    assert at > 10 and not faults.fired
    assert await _run(factory, run_id) is None
    assert _files(root) == parked


# --- what a delete does with a version that is damaged ------------------------


async def _delete_run(client, run_id):
    return await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})


def _no_space(*args, **kwargs):
    raise OSError("disk full")


def _disk_full_for(monkeypatch, *names: str) -> None:
    for name in names:
        monkeypatch.setattr(reprocess, name, _no_space)


def _version_made_for(root: Path, reason: str) -> Path:
    [version] = [
        v for v in _versions(root)
        if json.loads((v / "manifest.json").read_text())["reason"].startswith(reason)
    ]
    return version


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", [
    "a file of the base is gone", "the base's manifest is cut off",
    "a file of the Retry's copy is gone", "the Retry's manifest is cut off",
    "the edit's manifest is cut off",
])
async def test_a_parked_run_can_be_deleted_whatever_was_lost(
    authed_app, client, redis, tmp_path, monkeypatch, damage,
):
    """Its Resume and its edit are refused in such a state, so the delete is
    the only way out. What can be put back is."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id, parked = await _parked_edit_that_died(
        client, factory, redis, monkeypatch, root,
    )
    base = root / "versions" / (await _run(factory, run_id)).options["base_version"]
    expected = dict(parked)
    if damage == "a file of the base is gone":
        (base / T).unlink()
    elif damage == "the base's manifest is cut off":
        (base / "manifest.json").write_text('{"files": [')
    elif damage == "a file of the Retry's copy is gone":
        (_version_made_for(root, "retry-") / "summary/final.md").unlink()
        # The next best: what the recording was parked with.
        expected["summary/final.md"] = (base / "summary/final.md").read_bytes()
    elif damage == "the Retry's manifest is cut off":
        (_version_made_for(root, "retry-") / "manifest.json").write_text("{")
        expected["summary/final.md"] = (base / "summary/final.md").read_bytes()
    else:
        (_version_made_for(root, "edit-") / "manifest.json").write_text("{")

    resp = await _delete_run(client, run_id)

    assert (resp.status_code, resp.json()) == (200, {"results": {str(run_id): "deleted"}})
    assert await _run(factory, run_id) is None
    assert _without_logs(_files(root)) == _without_logs(expected)
    async with factory() as session:
        assert (await session.get(Recording, rec_id)).transcript_path == str(root / T)


@pytest.mark.asyncio
@pytest.mark.parametrize("run_of", ["a parked rerun", "a first run"])
async def test_a_delete_that_meets_a_full_disk_is_refused_and_the_run_goes_on(
    authed_app, client, redis, tmp_path, monkeypatch, run_of,
):
    """The refused delete left `delete_requested` on the run, which could then
    be neither resumed nor edited."""
    _app, factory = authed_app
    root = tmp_path / "art"
    if run_of == "a parked rerun":
        _rec, run_id, own = await _parked_edit_that_died(
            client, factory, redis, monkeypatch, root,
        )
    else:
        _rec, run_id = await _first_run(factory, root, status="failed")
        own = _files(root)
        await _edit_nobody_can_answer_for(client, factory, redis, monkeypatch, run_id)
        await _set(factory, run_id, pending_edit=None)
    before = await _run(factory, run_id)

    with monkeypatch.context() as full:
        _disk_full_for(full, "restore_version_files")
        for _ in range(2):
            resp = await _delete_run(client, run_id)
            assert (resp.status_code, resp.json()) == (409, {"detail": "delete_unsettled"})
    after = await _run(factory, run_id)
    assert (after.status, after.options) == (before.status, before.options)
    assert not await _redis_bus(redis).is_cancel_requested(run_id)

    if run_of == "a parked rerun":
        partial = root / "versions" / before.options["partial_version"]
        resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
        assert resp.json()["results"] == {str(run_id): "queued"}
        seen = await _files_at_the_first_step(
            factory, tmp_path, monkeypatch, redis, run_id, root,
        )
        assert seen[T] == (partial / T).read_bytes() != own[T]
    else:
        assert (await _delete_run(client, run_id)).json()["results"] == {str(run_id): "deleted"}
        assert _files(root) == own


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["paused", "awaiting_input", "queued"])
async def test_a_refused_delete_leaves_the_run_as_it_was(
    authed_app, client, redis, tmp_path, monkeypatch, status,
):
    """It read failed from then on: a run that waited for names no longer
    said so, and a paused one looked broken."""
    _app, factory = authed_app
    root, away = tmp_path / "art", tmp_path / "away"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    await _set(
        factory, run_id, status=status,
        awaiting_step="match_speakers" if status == "awaiting_input" else None,
    )

    async def _state():
        run = await _run(factory, run_id)
        async with factory() as session:
            recording = await session.get(Recording, rec_id)
        return run.status, run.awaiting_step, run.options, recording.state

    before = await _state()
    root.rename(away)
    bus, statuses = _redis_bus(redis), []
    clear = type(bus).clear_cancel_request

    async def _clear(self, task_id):
        # A worker would take a queued run, find the flag and cancel it.
        statuses.append((await _run(factory, task_id)).status)
        await clear(self, task_id)

    woken = []

    async def _wake(self):
        woken.append((await _run(factory, run_id)).status)

    monkeypatch.setattr(type(bus), "clear_cancel_request", _clear)
    monkeypatch.setattr(type(bus), "notify_queued", _wake)
    resp = await _delete_run(client, run_id)

    assert (resp.status_code, resp.json()) == (409, {"detail": "delete_unsettled"})
    assert await _state() == before
    assert statuses == [TaskStatus.failed]
    assert woken == ([TaskStatus.queued] if status == "queued" else [])
    assert not await bus.is_cancel_requested(run_id)
    away.rename(root)
    assert (await _delete_run(client, run_id)).json()["results"] == {str(run_id): "deleted"}


_which_delete: ContextVar[str] = ContextVar("which_delete", default="")


class _Deletes:
    """Deletes of one run that overlap: each is held once its mark is
    committed, until it is let go."""

    def __init__(self, monkeypatch, redis, client, run_id) -> None:
        from vts.api.routers import tasks

        self._client, self._run_id = client, run_id
        self._held: dict[str, tuple[asyncio.Event, asyncio.Event]] = {}
        # Whether the run would be cancelled, as each begins its work.
        self.flagged: list[bool] = []
        bus = _redis_bus(redis)
        request, finish = type(bus).request_cancel, tasks.finish_requested_delete

        async def _hold() -> None:
            reached, go = self._held[_which_delete.get()]
            reached.set()
            await go.wait()

        async def _request_cancel(bus, task_id):
            await _hold()
            await request(bus, task_id)

        async def _finish(session, task_id, **kwargs):
            await _hold()
            self.flagged.append(await bus.is_cancel_requested(task_id))
            return await finish(session, task_id, **kwargs)

        monkeypatch.setattr(type(bus), "request_cancel", _request_cancel)
        monkeypatch.setattr(tasks, "finish_requested_delete", _finish)

    async def send(self, name: str) -> asyncio.Task:
        async def _send():
            _which_delete.set(name)
            return await _delete_run(self._client, self._run_id)

        reached = asyncio.Event()
        self._held[name] = (reached, asyncio.Event())
        sent = asyncio.create_task(_send())
        await asyncio.wait_for(reached.wait(), timeout=10)
        return sent

    async def let_go(self, name: str, sent: asyncio.Task):
        self._held[name][1].set()
        return await asyncio.wait_for(sent, timeout=10)


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [("first", "second"), ("second", "first")])
@pytest.mark.parametrize("status", ["awaiting_input", "queued"])
async def test_two_refused_deletes_at_once_leave_the_run_as_it_was(
    authed_app, client, redis, tmp_path, monkeypatch, status, order,
):
    """The first took the mark off, and the second read its absence as "it is
    deleted": it said so of a run that was there, whose cancel it had asked
    for. Only the first knows how the run stood."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _paused_rerun_from_transcription(factory, root)
    step = "match_speakers" if status == "awaiting_input" else None
    await _set(factory, run_id, status=status, awaiting_step=step)
    before = (await _run(factory, run_id)).options
    root.rename(tmp_path / "away")
    deletes = _Deletes(monkeypatch, redis, client, run_id)
    sent = {name: await deletes.send(name) for name in ("first", "second")}

    answers = [await deletes.let_go(name, sent[name]) for name in order]

    assert [(resp.status_code, resp.json()) for resp in answers] == (
        [(409, {"detail": "delete_unsettled"})] * 2
    )
    run = await _run(factory, run_id)
    assert (run.status.value, run.awaiting_step, run.options) == (status, step, before)
    assert not await _redis_bus(redis).is_cancel_requested(run_id)
    # A worker may have taken the run by the time the second goes on.
    assert deletes.flagged == [False, False]
    assert redis.status_events()[-1][1]["status"] == status


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["another delete was refused", "nobody else"])
async def test_a_refused_delete_of_a_run_its_worker_has_just_let_go_of_leaves_it_paused(
    authed_app, client, redis, tmp_path, monkeypatch, other,
):
    """It had left the delete to the worker, which honoured the pause before it
    could see the mark."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _paused_rerun_from_transcription(factory, root)
    before = (await _run(factory, run_id)).options
    bus = _redis_bus(redis)
    await bus.request_pause(run_id)
    root.rename(tmp_path / "away")
    deletes = _Deletes(monkeypatch, redis, client, run_id)
    deferred = await deletes.send("deferred")
    await bus.clear_pause_request(run_id)
    if other == "another delete was refused":
        resp = await deletes.let_go("other", await deletes.send("other"))
        assert resp.status_code == 409

    resp = await deletes.let_go("deferred", deferred)

    assert (resp.status_code, resp.json()) == (409, {"detail": "delete_unsettled"})
    run = await _run(factory, run_id)
    assert (run.status, run.options) == (TaskStatus.paused, before)
    assert not await bus.is_cancel_requested(run_id)
    assert redis.status_events()[-1][1]["status"] == "paused"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["awaiting_input", "queued"])
async def test_a_refused_delete_while_redis_is_away_leaves_the_run_as_it_was(
    authed_app, client, redis, tmp_path, monkeypatch, status,
):
    """It read failed, for fear of a cancel left up. The worker drops one that
    no delete stands behind (test_worker_pool)."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _paused_rerun_from_transcription(factory, root)
    step = "match_speakers" if status == "awaiting_input" else None
    await _set(factory, run_id, status=status, awaiting_step=step)
    before = (await _run(factory, run_id)).options
    root.rename(tmp_path / "away")

    async def _down(self, task_id):
        raise ConnectionError("Redis is away")

    monkeypatch.setattr(type(_redis_bus(redis)), "clear_cancel_request", _down)
    resp = await _delete_run(client, run_id)

    assert (resp.status_code, resp.json()) == (409, {"detail": "delete_unsettled"})
    run = await _run(factory, run_id)
    assert (run.status.value, run.awaiting_step, run.options) == (status, step, before)


@pytest.mark.asyncio
async def test_a_delete_that_stopped_while_replacing_files_lets_no_worker_at_them(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Not refused but unfinished: the files may be a mix by now, so the run
    does not go on, and the next delete finishes it."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _paused_rerun_from_transcription(factory, root)
    await _set(factory, run_id, status="queued")

    with monkeypatch.context() as full:
        full.setattr(recording_versions, "_swap_files", _no_space)
        with pytest.raises(OSError, match="disk full"):
            await _delete_run(client, run_id)
    run = await _run(factory, run_id)
    assert run.status is TaskStatus.failed
    assert run.options["delete_requested"]

    assert (await _delete_run(client, run_id)).json()["results"] == {str(run_id): "deleted"}


@pytest.mark.asyncio
async def test_one_refused_delete_does_not_keep_the_others(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    stuck_root, root = tmp_path / "stuck", tmp_path / "art"
    _rec, stuck, _parked = await _parked_edit_that_died(
        client, factory, redis, monkeypatch, stuck_root,
    )
    _rec, other = await _first_run(factory, root)

    _disk_full_for(monkeypatch, "restore_version_files")
    resp = await client.request(
        "DELETE", "/api/tasks", json={"task_ids": [str(stuck), str(other)]},
    )

    assert (resp.status_code, resp.json()) == (409, {"detail": "delete_unsettled"})
    assert await _run(factory, other) is None
    assert "delete_requested" not in (await _run(factory, stuck)).options


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", ["a file", "the manifest"])
async def test_a_rerun_whose_base_is_damaged_can_be_deleted(
    authed_app, client, tmp_path, lost,
):
    """Not parked: its delete restores the base. Without the base's manifest
    nothing says what that was, and the recording keeps what the run made."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    mine = _files(root)
    base = root / "versions" / (await _run(factory, run_id)).options["base_version"]
    held = {rel: data for rel, data in _files(base).items() if "/" in rel}
    if lost == "a file":
        (base / "summary/final.md").unlink()
        (base / "decisions.json").unlink()
    else:
        (base / "manifest.json").unlink()

    resp = await _delete_run(client, run_id)

    assert resp.json() == {"results": {str(run_id): "deleted"}}
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
    files = _files(root)
    if lost == "a file":
        assert files[T] == held[T] != mine[T]
        assert recording.state.value == "complete"
    else:
        assert _without_logs(files) == _without_logs(mine)
        assert recording.state.value == "incomplete"


# --- a mark that cannot be read -----------------------------------------------


@pytest.mark.asyncio
async def test_a_run_does_not_go_on_while_a_mark_may_be_unreadable(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """A cut off manifest of the edit's version read as "no mark", and the run
    went on over the previous version's files."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _paused_rerun_from_prompts(factory, root)

    async def _die(*args, **kwargs):
        raise _Died()

    with monkeypatch.context() as dying:
        dying.setattr(reprocess, "_undo_edit_files", _die)
        dying.setattr(reprocess, "_reset_steps", _die)
        with pytest.raises(_Died):
            await _start_an_edit(client, factory, redis, run_id)
    await _set(factory, run_id, pending_edit=None)
    base = root / "versions" / (await _run(factory, run_id)).options["base_version"]
    (_version_made_for(root, "edit-") / "manifest.json").write_text("")

    with pytest.raises(reprocess.VersionUnreadable):
        await _settle(factory, run_id)
    assert await _files_at_the_first_step(
        factory, tmp_path, monkeypatch, redis, run_id, root,
    ) is None
    assert (await _run(factory, run_id)).status is TaskStatus.failed

    resp = await _delete_run(client, run_id)
    assert resp.json() == {"results": {str(run_id): "deleted"}}
    # The run started from Prompts: the base holds no transcript of its stage,
    # but every file the recording owns.
    assert _files(root)[T] == (base / T).read_bytes()


@pytest.mark.asyncio
async def test_an_old_damaged_version_stops_nobody(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """It was made before the run's base, so no mark on it means anything."""
    _app, factory = authed_app
    root = tmp_path / "art"
    old = root / "versions" / "001-20260101T000000"
    _write(old, "manifest.json", json.dumps({"reason": "reprocess", "files": []}))
    _rec, run_id = await _paused_rerun_from_transcription(factory, root)
    (old / "manifest.json").write_text("{")

    seen = await _files_at_the_first_step(factory, tmp_path, monkeypatch, redis, run_id, root)

    assert seen is not None


# --- archive and naming voices, over files that are not the rows' -------------


async def _edit_nobody_can_answer_for(client, factory, redis, monkeypatch, run_id) -> None:
    """An edit whose commit was lost with the database: neither undone nor
    known to stand, and stored still."""
    from vts.services import edit_lock

    async def _lost(session, *args, **kwargs):
        await session.rollback()
        raise ConnectionError("the database is away")

    async def _nobody_knows(*args):
        return None

    async def _unknown(*args):
        return "unknown"

    with monkeypatch.context() as away:
        away.setattr(edit_lock, "release", _lost)
        away.setattr(reprocess, "_edit_committed", _nobody_knows)
        away.setattr(reprocess, "_withdraw_edit", _unknown)
        with pytest.raises(reprocess.EditStored):
            await _start_an_edit(client, factory, redis, run_id)
    await _set(factory, run_id, edit_lock_token=None, edit_lock_until=None)


async def _archive(client, rec_id, run_id, way: str) -> str:
    """Archive one way or the other: "archived", or the refusal's code."""
    if way == "the recording":
        resp = await client.post(f"/api/recordings/{rec_id}/archive")
        if resp.status_code == 409:
            return resp.json()["detail"]
        assert resp.status_code == 200, resp.text
        return "archived"
    resp = await client.post("/api/tasks/archive", json={"task_ids": [str(run_id)]})
    assert resp.status_code == 200, resp.text
    return resp.json()["results"][str(run_id)].removeprefix("cannot_archive:")


async def _archived_at(factory, rec_id):
    async with factory() as session:
        return (await session.get(Recording, rec_id)).archived_at


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["the recording", "its tasks"])
@pytest.mark.parametrize("run_of", ["a first run", "a parked rerun"])
async def test_an_archive_keeps_the_recordings_own_files(
    authed_app, client, redis, tmp_path, monkeypatch, run_of, way,
):
    """It kept what the interrupted edit had left there, a recording without
    its text, for good."""
    _app, factory = authed_app
    root = tmp_path / "art"
    if run_of == "a parked rerun":
        rec_id, run_id, own = await _parked_edit_that_died(
            client, factory, redis, monkeypatch, root,
        )
    else:
        rec_id, run_id = await _first_run(factory, root, status="failed")
        own = _files(root)
        await _edit_nobody_can_answer_for(client, factory, redis, monkeypatch, run_id)
        # The edit still waits: applied later, it would find the media gone.
        left = _files(root)
        assert await _archive(client, rec_id, run_id, way) == "edit_waiting"
        assert (_files(root), await _archived_at(factory, rec_id)) == (left, None)
        await _set(factory, run_id, pending_edit=None)
    assert _files(root).get(T) != own[T]

    with monkeypatch.context() as full:
        _disk_full_for(full, "restore_version_files")
        assert await _archive(client, rec_id, run_id, way) == "files_unsettled"
    assert await _archived_at(factory, rec_id) is None
    assert (await _run(factory, run_id)).status is TaskStatus.failed
    assert "media/audio.original.m4a" in _files(root)

    assert await _archive(client, rec_id, run_id, way) == "archived"
    assert await _archived_at(factory, rec_id) is not None
    kept = _files(root)
    assert "media/audio.original.m4a" not in kept
    assert kept[T] == own[T]
    assert kept["outputs/transcript.json"] == own["outputs/transcript.json"]
    assert (_marks(root), _swap_marks(root)) == ([], [])


async def _name_a_voice(client, run_id, name: str = "Zoe"):
    return await client.post(f"/api/tasks/{run_id}/speakers", json={
        "resolutions": [{
            "speaker_label": "SPEAKER_00", "action": "bind_new", "new_name": name,
            "add_fragment": False, "outcome": "manual_match",
        }],
        "continue_task": False,
    })


async def _waiting_for_names(factory, root: Path) -> tuple:
    rec_id, run_id = await _paused_rerun_from_prompts(factory, root, status="awaiting_input")
    _write(root, "outputs/transcript.json", json.dumps({"entries": [
        {"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00", "text": "aa"},
        {"start": 1.0, "end": 2.0, "speaker": "SPEAKER_01", "text": "bb"},
    ]}))
    _write(root, "outputs/speaker_matches.json", '{"SPEAKER_00": {}}')
    return rec_id, run_id


@pytest.mark.asyncio
async def test_names_given_to_voices_outlive_the_next_settle(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _waiting_for_names(factory, root)
    own = _files(root)

    async def _die(*args, **kwargs):
        raise _Died()

    with monkeypatch.context() as dying:
        dying.setattr(reprocess, "_undo_edit_files", _die)
        dying.setattr(reprocess, "clear_results_from_stage", _die)
        held = await _lock(client, run_id)
        async with factory() as session:
            with pytest.raises(_Died):
                await reprocess.submit_edit(
                    session, _redis_bus(redis), await session.get(Task, run_id),
                    lock_token=uuid.UUID(held["token"]), options=dict(BASE_OPTIONS),
                    start_stage=_stage("prompts"), resend=True,
                )
    await _set(factory, run_id, pending_edit=None, edit_lock_token=None, edit_lock_until=None)
    assert len(_marks(root)) == 1

    # Not over files that may be another version's.
    with monkeypatch.context() as full:
        _disk_full_for(full, "restore_version_files")
        resp = await _name_a_voice(client, run_id)
    assert (resp.status_code, resp.json()) == (409, {"detail": "files_unsettled"})
    assert _files(root) == own

    resp = await _name_a_voice(client, run_id)
    assert resp.status_code == 200, resp.text
    assert b"Zoe" in _files(root)[T]
    await _settle(factory, run_id)
    assert b"Zoe" in _files(root)[T]


@pytest.mark.asyncio
async def test_voices_are_not_named_while_the_previous_version_comes_back(
    authed_app, client, tmp_path,
):
    """The failure hook stopped between its two steps: what the user wrote
    there would go with the restore that is still to come."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _waiting_for_names(factory, root)
    await _set(factory, run_id, status="failed", options={
        **(await _run(factory, run_id)).options, "partial_version": "002-20260101T000000",
    })
    before = _files(root)

    resp = await _name_a_voice(client, run_id)

    assert (resp.status_code, resp.json()) == (409, {"detail": "not_current_run"})
    assert _files(root) == before


# --- the checks around a settle -----------------------------------------------


@pytest.mark.asyncio
async def test_a_settle_leaves_the_files_of_a_newer_run_alone(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """An older run with a mark nobody removed is deleted next to a newer one:
    the files are the newer one's."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, old, _parked = await _parked_edit_that_died(client, factory, redis, monkeypatch, root)
    await _set(factory, old, status="canceled")
    newer = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    _write(root, T, "of the newer run")
    before = _files(root)

    await _settle(factory, old)
    assert _files(root) == before
    assert len(_marks(root)) == 1

    assert (await _delete_run(client, old)).json()["results"] == {str(old): "deleted"}
    assert _files(root) == before
    assert await _run(factory, newer.id) is not None


@pytest.mark.asyncio
async def test_a_retry_after_one_that_died_keeps_what_the_recording_showed(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The first Retry died with the run's partial results in place. The next
    must not keep those as what the recording showed: it fails too, and its
    copy is what is put back."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _parked_rerun(factory, root, "transcription")
    parked = _files(root)
    async with factory() as session:
        await reprocess.on_rerun_retry(session, await session.get(Task, run_id))
        # The process ends here: nothing commits.
        await session.rollback()
    assert _files(root) != parked

    async def _fail(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as failing:
        failing.setattr(recording_versions, "_reindex_restored", _fail)
        resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "error"}

    copies = [
        v for v in _versions(root)
        if json.loads((v / "manifest.json").read_text())["reason"] == f"retry-{run_id}"
    ]
    assert len(copies) == 2
    assert [(v / T).read_bytes() for v in copies] == [parked[T]] * 2
    await _settle(factory, run_id)
    assert _files(root) == parked
    assert _swap_marks(root) == []


# --- one manifest, several writers --------------------------------------------


def _bare_version(root: Path, **manifest) -> Path:
    version = root / "versions" / "001-20260101T000000"
    _write(version, "manifest.json", json.dumps({"reason": "edit-1", "files": [T], **manifest}))
    _write(version, T, "words")
    return version


def test_changes_of_a_manifest_at_the_same_moment_are_all_kept(tmp_path):
    version = _bare_version(tmp_path)
    recording = SimpleNamespace(artifact_dir=str(tmp_path))
    together, errors = threading.Barrier(4), []

    def _annotate(who: int) -> None:
        together.wait()
        try:
            for n in range(40):
                recording_versions.annotate_version(recording, version.name, **{f"{who}-{n}": n})
        except Exception as exc:  # noqa: BLE001 - asserted below
            errors.append(exc)

    writers = [threading.Thread(target=_annotate, args=(who,)) for who in range(4)]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()

    assert errors == []
    kept = json.loads((version / "manifest.json").read_text())
    assert kept == {
        "reason": "edit-1", "files": [T],
        **{f"{who}-{n}": n for who in range(4) for n in range(40)},
    }


def test_a_manifest_that_could_not_be_written_leaves_the_old_one_and_nothing_else(
    tmp_path, monkeypatch,
):
    version = _bare_version(tmp_path)
    recording = SimpleNamespace(artifact_dir=str(tmp_path))
    before = _files(version)

    def _full(_fd):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", _full)
    with pytest.raises(OSError):
        recording_versions.annotate_version(recording, version.name, edit_swap="E")

    assert _files(version) == before


@pytest.mark.asyncio
async def test_a_manifest_write_that_died_leaves_nothing_that_counts(
    authed_app, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        first = await recording_versions.snapshot_version(
            session, recording, reason="one", include_asr=False,
        )
    recording = SimpleNamespace(artifact_dir=str(root))
    version = root / "versions" / first
    real = Path.unlink

    def _dead(path, missing_ok=False):
        if path.suffix != ".tmp":
            real(path, missing_ok=missing_ok)

    with monkeypatch.context() as dying:
        dying.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(_Died()))
        dying.setattr(Path, "unlink", _dead)
        with pytest.raises(_Died):
            recording_versions.annotate_version(recording, first, edit_swap="E")
    [left] = version.glob(".*")
    assert left.name.startswith(".manifest.json.")

    before = _files(root)
    async with factory() as session:
        row = await session.get(Recording, rec_id)
        recording_versions.restore_version_files(reprocess._plain_row(row), first)
        assert _files(root) == before
        second = await recording_versions.snapshot_version(
            session, row, reason="two", include_asr=False,
        )
    assert second.startswith("002-")
    assert list((root / "versions" / second).glob(".*")) == []
    # Nor when the manifest itself is lost, and the files are all there is.
    assert left.name not in recording_versions._held_files(version)
    assert T in recording_versions._held_files(version)


@pytest.mark.asyncio
async def test_an_edit_changes_no_file_once_it_has_committed(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """From the commit on the run is the worker's. The mark was removed after
    it, next to a worker removing the same one, and the run failed on that."""
    from vts.services import edit_lock

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    held = await _lock(client, run_id)
    real, at_commit = edit_lock.release, []

    async def _release(*args, **kwargs):
        await real(*args, **kwargs)
        at_commit.append(faults.count)

    monkeypatch.setattr(edit_lock, "release", _release)
    with _Faults(monkeypatch, root, 10**6, "error") as faults:
        resp = await _edit(
            client, rec_id, token=held["token"],
            options={**BASE_OPTIONS, "language": "en"}, start_stage="transcription",
        )
    assert resp.status_code == 200, resp.text
    assert at_commit == [faults.count] and faults.count > 10
    assert len(_marks(root)) == 1

    _fake_steps(monkeypatch, ["a_step"], {})
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run_id)
    assert (await _run(factory, run_id)).status is TaskStatus.completed
    assert _marks(root) == []


@pytest.mark.asyncio
async def test_undoing_an_edit_waits_for_whoever_has_the_run(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The edit's rollback lets go of the run. A delete that came next had put
    the previous version back, and the undo wrote the run's files over it."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _paused_rerun_from_transcription(factory, root)
    base = root / "versions" / (await _run(factory, run_id)).options["base_version"]
    real = reprocess._undo_edit_files

    async def _fail(*args, **kwargs):
        raise OSError("disk full")

    async def _deleted_first(*args):
        assert (await _delete_run(client, run_id)).json()["results"] == {str(run_id): "deleted"}
        await real(*args)

    monkeypatch.setattr(reprocess, "clear_results_from_stage", _fail)
    monkeypatch.setattr(reprocess, "_undo_edit_files", _deleted_first)
    with pytest.raises(OSError):
        await _start_an_edit(client, factory, redis, run_id)

    assert await _run(factory, run_id) is None
    assert _files(root)[T] == (base / T).read_bytes()


# --- a disk that is not there --------------------------------------------------


async def _start_the_worker(monkeypatch, factory) -> None:
    import logging

    from vts.worker import main as worker_main

    monkeypatch.setattr(worker_main, "SessionLocal", factory)
    await worker_main.recover_pending_tasks(logging.getLogger("test"))


async def _retry_that_died(factory, run_id) -> None:
    async with factory() as session:
        await reprocess.on_rerun_retry(session, await session.get(Task, run_id))
        # The process ends here: nothing commits.
        await session.rollback()


@pytest.mark.asyncio
@pytest.mark.parametrize("left", ["nothing", "a directory without versions"])
@pytest.mark.parametrize("run_of", ["a paused rerun", "a parked rerun"])
async def test_a_rerun_is_not_deleted_while_its_recordings_files_are_away(
    authed_app, client, redis, tmp_path, monkeypatch, run_of, left,
):
    """The data disk was not mounted. That read as a version lost for good:
    the run went, and nothing was left that knew of the right files."""
    _app, factory = authed_app
    root, away = tmp_path / "art", tmp_path / "away"
    rec_id, run_id = await _RUNS[run_of](factory, root)
    parked = _files(root)
    if run_of == "a parked rerun":
        await _retry_that_died(factory, run_id)
    own = _files(root)
    base = root / "versions" / (await _run(factory, run_id)).options["base_version"]
    root.rename(away)
    if left != "nothing":
        root.mkdir()

    resp = await _delete_run(client, run_id)
    assert (resp.status_code, resp.json()) == (409, {"detail": "delete_unsettled"})
    if run_of == "a parked rerun":
        assert await _archive(client, rec_id, run_id, "the recording") == "files_unsettled"

    # A delete that was asked for earlier is tried at every start.
    await _set(factory, run_id, status="failed", options={
        **(await _run(factory, run_id)).options, "delete_requested": True,
    })
    await _start_the_worker(monkeypatch, factory)
    assert (await _run(factory, run_id)).options["delete_requested"] is True
    assert not root.exists() or list(root.iterdir()) == []

    if left != "nothing":
        root.rmdir()
    away.rename(root)
    assert _files(root) == own
    await _start_the_worker(monkeypatch, factory)
    assert await _run(factory, run_id) is None
    expected = parked[T] if run_of == "a parked rerun" else (base / T).read_bytes()
    assert _files(root)[T] == expected != own[T]


@pytest.mark.asyncio
async def test_a_recording_whose_files_are_gone_can_be_deleted_with_its_runs(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    shutil.rmtree(root)

    resp = await client.delete(f"/api/recordings/{rec_id}")

    assert resp.is_success, resp.text
    assert await _run(factory, run_id) is None
    async with factory() as session:
        assert await session.get(Recording, rec_id) is None


# --- versions that are damaged, and no swap to undo ----------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("base_is", [
    "gone", "without its manifest", "without its files", "half removed",
])
async def test_a_base_that_is_lost_takes_no_file_of_the_recording_with_it(
    authed_app, client, redis, tmp_path, base_is,
):
    """Another version cannot be read, so the base was put back to be safe:
    with nothing in it, that removed every file of the recording, and without
    a manifest every file it no longer had."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _parked_rerun(factory, root, "transcription")
    _write(root, "summary/results/user__new.md", "made while parked")
    before = _files(root)
    base = root / "versions" / (await _run(factory, run_id)).options["base_version"]
    if base_is == "gone":
        shutil.rmtree(base)
    else:
        for path in list(base.iterdir()):
            # Of the half removed one, the transcript is left, as it is now.
            if path.is_dir() and not (base_is == "half removed" and path.name == "outputs"):
                shutil.rmtree(path)
        if base_is != "without its files":
            (base / "manifest.json").unlink()
    _write(root / "versions/009-20260101T000000", "manifest.json", "{")

    resp = await _delete_run(client, run_id)

    assert (resp.status_code, resp.json()) == (200, {"results": {str(run_id): "deleted"}})
    assert _files(root) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["archive", "delete", "retry"])
async def test_a_damaged_partial_version_holds_no_mark(
    authed_app, client, redis, tmp_path, then,
):
    """Nobody writes one there, yet it refused every archive, and a delete put
    the base over what the user had changed since."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _parked_rerun(factory, root, "transcription")
    before = _files(root)
    options = (await _run(factory, run_id)).options
    (root / "versions" / options["partial_version"] / "manifest.json").write_text("{")

    if then == "archive":
        assert await _archive(client, rec_id, run_id, "the recording") == "archived"
        after = _files(root)
        assert after["summary/final.md"] == b"changed while parked"
        assert after[T] == before[T]
    elif then == "delete":
        assert (await _delete_run(client, run_id)).json() == {"results": {str(run_id): "deleted"}}
        assert _files(root) == before
    else:
        # Its results are lost, so it cannot go on; nothing else changes.
        resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
        assert resp.json()["results"] == {str(run_id): "error"}
        assert _files(root) == before
        assert (await _run(factory, run_id)).options == options


@pytest.mark.asyncio
async def test_an_old_run_does_not_keep_the_recording_from_its_archive(
    authed_app, client, redis, tmp_path,
):
    """The files are the newest run's. A version damaged since the old run was
    looked at all the same, and the archive refused for good."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, old = await _paused_rerun_from_prompts(factory, root, status="canceled")
    newer = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    _write(root, T, "of the newer run")
    await _set(factory, newer.id, status="completed", options={
        **(await _run(factory, newer.id)).options, "rerun_completed": True,
    })
    _write(root / "versions/009-20260101T000000", "manifest.json", "{")

    assert await _archive(client, rec_id, old, "the recording") == "archived"
    assert _files(root)[T] == b"of the newer run"


@pytest.mark.asyncio
@pytest.mark.parametrize("later", ["it failed again", "it failed again and was canceled"])
async def test_a_partial_version_a_retry_has_used_does_not_keep_an_archive_back(
    authed_app, client, redis, tmp_path, later,
):
    """Nothing names it any more, so it read as one that might hold a mark,
    and the archive was refused until the run was deleted."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _parked_rerun(factory, root, "transcription")
    used = (await _run(factory, run_id)).options["partial_version"]
    await _retry(factory, run_id)
    assert "partial_version" not in (await _run(factory, run_id)).options
    async with factory() as session:
        assert await reprocess.recover_failed_reruns(session) == [run_id]
    if later != "it failed again":
        await _set(factory, run_id, status="canceled")
    (root / "versions" / used / "manifest.json").write_text("{")
    shown = _files(root)

    assert await _archive(client, rec_id, run_id, "the recording") == "archived"
    assert _files(root)[T] == shown[T]


@pytest.mark.asyncio
async def test_a_damaged_version_settled_by_a_later_retry_stops_nobody(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The Retry's copy is readable and was made after a settle that had read
    the older one. Nothing else says so once the run goes on."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _parked_rerun(factory, root, "transcription")
    used = (await _run(factory, run_id)).options["partial_version"]
    await _retry(factory, run_id)
    await _set(factory, run_id, status="paused")
    (root / "versions" / used / "manifest.json").write_text("{")

    await _settle(factory, run_id)


@pytest.mark.asyncio
async def test_an_edits_damaged_copy_does_not_keep_an_archive_back_once_the_run_has_failed(
    authed_app, client, redis, tmp_path,
):
    """The failure read it and found no mark before it made the partial
    version. No Retry has said so since."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _paused_rerun_from_transcription(factory, root)
    base = (await _run(factory, run_id)).options["base_version"]
    await _start_an_edit(client, factory, redis, run_id)
    await _set(factory, run_id, status="failed")
    async with factory() as session:
        assert await reprocess.recover_failed_reruns(session) == [run_id]
    options = (await _run(factory, run_id)).options
    edited = _version_made_for(root, "edit-")
    assert options["base_version"] == base < edited.name < options["partial_version"]
    (edited / "manifest.json").write_text("{")
    shown = _files(root)

    assert await _archive(client, rec_id, run_id, "the recording") == "archived"
    assert _files(root)[T] == shown[T]


@pytest.mark.asyncio
@pytest.mark.parametrize("damaged", ["retry-", "edit-"])
async def test_an_archive_is_refused_while_a_damaged_version_may_hold_the_right_files(
    authed_app, client, redis, tmp_path, monkeypatch, damaged,
):
    """An edit of a parked run makes both copies without a settle in between:
    the second one says nothing about the first."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id, _parked = await _parked_edit_that_died(
        client, factory, redis, monkeypatch, root,
    )
    (_version_made_for(root, damaged) / "manifest.json").write_text("{")
    left = _files(root)

    assert await _archive(client, rec_id, run_id, "the recording") == "files_unsettled"
    assert _files(root) == left


# --- a Retry that died, and nobody who touches the run --------------------------


@pytest.mark.asyncio
async def test_the_workers_start_puts_back_what_a_retry_that_died_replaced(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Pages, downloads and MCP showed the failed run's text until somebody
    resumed or canceled it. One run that cannot be helped stops no other."""
    _app, factory = authed_app
    broken, root = tmp_path / "broken", tmp_path / "art"
    _rec, broken_run = await _parked_rerun(factory, broken, "transcription")
    _rec, run_id = await _parked_rerun(factory, root, "transcription")
    parked = _files(root)
    options = (await _run(factory, run_id)).options
    await _retry_that_died(factory, broken_run)
    await _retry_that_died(factory, run_id)
    assert _files(root)[T] != parked[T]
    (_version_made_for(broken, "retry-") / "manifest.json").write_text("{")
    left = _files(broken)

    await _start_the_worker(monkeypatch, factory)

    assert _files(root) == parked
    assert _swap_marks(root) == []
    run = await _run(factory, run_id)
    assert (run.status, run.options) == (TaskStatus.failed, options)
    assert _files(broken) == left


@pytest.mark.asyncio
async def test_the_workers_start_looks_only_at_parked_runs(
    authed_app, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    _rec, parked = await _parked_rerun(factory, tmp_path / "parked", "transcription")
    await _paused_rerun_from_transcription(factory, tmp_path / "paused")
    await _first_run(factory, tmp_path / "first", status="failed")
    _rec, doomed = await _parked_rerun(factory, tmp_path / "doomed", "transcription")
    await _set(factory, doomed, status="completed")
    seen = []

    async def _settle_seen(session, run, **kwargs):
        seen.append(run.id)

    monkeypatch.setattr(reprocess, "settle_edit_files", _settle_seen)
    async with factory() as session:
        await reprocess.settle_parked_reruns(session)

    assert seen == [parked]


@pytest.mark.asyncio
async def test_names_given_through_the_run_shown_outlive_a_retry_that_died(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """While a rerun is parked the recording points at the run before it, and
    the MCP view names the voices of that one. The names went into the failed
    run's files, and with them once the right ones were put back."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _parked_rerun(factory, root, "transcription")
    _write(root, "outputs/transcript.json", json.dumps({"entries": [
        {"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00", "text": "of the base"},
        {"start": 1.0, "end": 2.0, "speaker": "SPEAKER_01", "text": "bb"},
    ]}))
    _write(root, "outputs/speaker_matches.json", '{"SPEAKER_00": {}}')
    async with factory() as session:
        shown = (await session.get(Recording, rec_id)).source_task_id
    assert shown != run_id
    await _retry_that_died(factory, run_id)
    left = _files(root)

    with monkeypatch.context() as full:
        _disk_full_for(full, "restore_version_files")
        resp = await _name_a_voice(client, shown)
    assert (resp.status_code, resp.json()) == (409, {"detail": "files_unsettled"})
    assert _files(root) == left

    resp = await _name_a_voice(client, shown)
    assert resp.status_code == 200, resp.text
    named = _files(root)
    assert b"Zoe" in named[T] and b"of the base" in named[T]
    assert _swap_marks(root) == []
    await _settle(factory, run_id)
    assert _files(root) == named


@pytest.mark.asyncio
async def test_naming_voices_locks_the_runs_in_the_order_an_archive_does(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """Both take two runs of one recording: in another order each would wait
    for the other's."""
    _app, factory = authed_app
    real, locked = Repo.lock_task, []

    async def _lock_task(self, task_id, **kwargs):
        locked.append(task_id)
        return await real(self, task_id, **kwargs)

    # Random ids: enough of them that the newer run's sorts first in one.
    for n in range(8):
        rec_id, run_id = await _parked_rerun(factory, tmp_path / f"art{n}", "prompts")
        async with factory() as session:
            shown = (await session.get(Recording, rec_id)).source_task_id
        with monkeypatch.context() as watching:
            watching.setattr(Repo, "lock_task", _lock_task)
            locked.clear()
            await _name_a_voice(client, shown)
        assert locked[:2] == sorted([shown, run_id], key=str)


@pytest.mark.asyncio
async def test_a_save_that_waits_for_the_newest_run_lets_others_refer_to_the_one_shown(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """A Retry or a failure holds the newest run and writes rows that name the
    run shown: a save holding that one while it waits would lock both up."""
    from sqlalchemy import text

    _app, factory = authed_app
    # The save locks the run shown first when that one's random id is lower.
    for n in range(20):
        rec_id, run_id = await _parked_rerun(factory, tmp_path / f"art{n}", "prompts")
        async with factory() as session:
            shown = (await session.get(Recording, rec_id)).source_task_id
        if str(shown) < str(run_id):
            break
    real, waits = Repo.lock_task, asyncio.Event()

    async def _lock_task(self, task_id, **kwargs):
        if task_id == run_id:
            waits.set()
        return await real(self, task_id, **kwargs)

    async with factory() as session:
        await reprocess._lock_run(session, run_id)
        monkeypatch.setattr(Repo, "lock_task", _lock_task)
        saving = asyncio.create_task(_name_a_voice(client, shown))
        await waits.wait()
        await session.execute(text("SET LOCAL lock_timeout = '2s'"))
        # What a foreign key to the run shown makes the database do.
        await session.execute(
            text("SELECT 1 FROM tasks WHERE id = :id FOR KEY SHARE"), {"id": shown},
        )
        assert not saving.done()
        await session.commit()
    await saving
