"""Naming voices next to something else that writes the recording, and naming
that stops half way (vts-63dt).

The transcript's files hold the names, and cannot be part of the commit that
stores them. Whatever happens in between, files and rows must say the same.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import delete, select, text

from tests.mcp.test_speakers_view import mcp_for  # noqa: F401 - a fixture
from tests.test_edit_apply import (  # noqa: F401 - the fixtures, two of them autouse
    _Died,
    _no_embeddings,
    _redis_bus,
    _run,
    _set,
    redis,
)
from tests.test_reprocess_start import (  # noqa: F401 - _wire_redis is an autouse fixture
    BASE_OPTIONS,
    USER_ID,
    _seed,
    _stage,
    _start,
    _versions,
    _wire_redis,
    _write,
)
from tests.test_rerun_lifecycle import _files, _wait_until_blocked
from tests.test_speaker_api import _FakeDiarizationBackend, _override_diarization_backend
# Read here: conftest replaces it for the app under test.
from vts.api.main import _recover_interrupted_starts_in_background as _the_apis_start
from vts.db.models import MatchDecision, Recording, Speaker, Task, TranscriptChunk
from vts.db.repo import Repo
from vts.services import recording_versions, redis_outage, reprocess, speaker_resolution
from vts.services.voice_names_undo import undo_copies

T = "outputs/transcript.txt"
J = "outputs/transcript.json"


def _voices(root: Path, words: str) -> None:
    """A transcript of two voices, the second one probably noise, and a clip
    of the first. Shown as matching leaves it: nobody has judged the noise."""
    entries = [
        {"start": 0.0, "end": 1.0, "speaker": "SPEAKER_00", "text": f"{words} one"},
        {"start": 1.0, "end": 2.0, "speaker": "SPEAKER_01", "text": f"{words} two"},
    ]
    text = f"Speaker 1: {words} one\n\nSpeaker 2: {words} two"
    _write(root, J, json.dumps({"entries": entries, "all_entries": entries, "text": text}))
    _write(root, T, text)
    _write(root, "outputs/diarization.json", json.dumps({
        "embedding_model": "ecapa", "segments": entries,
    }))
    _write(root, "outputs/speaker_matches.json", json.dumps({
        "SPEAKER_00": {"outcome": "miss"}, "SPEAKER_01": {"outcome": "miss", "noise": True},
    }))
    clip = root / "outputs/preview_SPEAKER_00_0.wav"
    _write(root, "outputs/preview_SPEAKER_00_0.wav", f"RIFF {words}".encode())
    _write(root, "outputs/speaker_previews.json", json.dumps({
        "SPEAKER_00": [{"path": str(clip), "start": 0.0, "end": 1.0}],
    }))


async def _rerun(factory, root: Path, *, status: str = "awaiting_input") -> tuple:
    """A finished recording and a rerun of it from Transcription. Returns
    (rec_id, the first run, the rerun)."""
    _seeded, rec_id = await _seed(factory, root)
    _voices(root, "base")
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    _voices(root, "rerun")
    async with factory() as session:
        (await session.get(Recording, rec_id)).transcript_path = str(root / T)
        await session.commit()
    await _set(factory, run.id, status=status, awaiting_step=(
        "match_speakers" if status == "awaiting_input" else None
    ))
    return rec_id, _seeded, run.id


async def _park(factory, run_id) -> None:
    await _set(factory, run_id, status="failed", awaiting_step=None)
    async with factory() as session:
        await reprocess.on_rerun_failed(session, await session.get(Task, run_id))


async def _name(client, run_id, *, fragment: bool = False, name: str = "Zoe"):
    return await client.post(f"/api/tasks/{run_id}/speakers", json={
        "resolutions": [{
            "speaker_label": "SPEAKER_00", "action": "bind_new", "new_name": name,
            "add_fragment": fragment, "outcome": "manual_match",
        }],
        "continue_task": False,
    })


async def _names(factory, rec_id) -> dict[str, str | None]:
    """Who the rows say each voice of the recording is."""
    async with factory() as session:
        rows = await session.execute(
            select(MatchDecision.speaker_label, Speaker.name)
            .outerjoin(Speaker, Speaker.id == MatchDecision.speaker_id)
            .where(MatchDecision.recording_id == rec_id)
            .order_by(MatchDecision.created_at)
        )
        return {label: name for label, name in rows}


async def _people(factory) -> list[str]:
    async with factory() as session:
        return list(await session.scalars(select(Speaker.name)))


class _PausedBackend(_FakeDiarizationBackend):
    """Holds the save in the middle of computing a fragment's embedding."""

    def __init__(self) -> None:
        super().__init__()
        self.started, self.go = asyncio.Event(), asyncio.Event()

    async def embed(self, audio_path) -> list[float]:
        self.started.set()
        await self.go.wait()
        return await super().embed(audio_path)


# --- next to another writer ---------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["a delete of the run", "a Retry of a newer run"])
async def test_computing_the_embeddings_holds_up_nobody_and_a_stale_save_changes_nothing(
    authed_app, client, redis, tmp_path, other,
):
    """The save held the run, and the newest one, for as long as the remote
    calls took. What it embedded is another version's by the time it saves."""
    app, factory = authed_app
    root = tmp_path / "art"
    rec_id, first, run_id = await _rerun(factory, root)
    named = run_id
    if other == "a Retry of a newer run":
        await _park(factory, run_id)
        named = first
    backend = _PausedBackend()
    _override_diarization_backend(app, backend)

    saving = asyncio.create_task(_name(client, named, fragment=True))
    try:
        await asyncio.wait_for(backend.started.wait(), timeout=10)
        if other == "a delete of the run":
            resp = await asyncio.wait_for(client.request(
                "DELETE", "/api/tasks", json={"task_ids": [str(run_id)]},
            ), timeout=5)
            assert resp.json() == {"results": {str(run_id): "deleted"}}
            words, refused = b"base", (404, "Task not found")
        else:
            resp = await asyncio.wait_for(client.post(
                "/api/tasks/resume", json={"task_ids": [str(run_id)]},
            ), timeout=5)
            assert resp.json()["results"] == {str(run_id): "queued"}
            words, refused = b"rerun", (409, "voices_changed")
        files, names = _files(root), await _names(factory, rec_id)
    finally:
        backend.go.set()
        resp = await asyncio.wait_for(saving, timeout=10)

    assert (resp.status_code, resp.json()["detail"]) == refused
    assert _files(root) == files
    assert words in files[T]
    assert await _names(factory, rec_id) == names
    assert await _people(factory) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["the clip", "the diarization", "where the clips are from"])
async def test_voices_that_changed_while_they_were_embedded_are_not_saved(
    authed_app, client, redis, tmp_path, changed,
):
    """The embedding is of the voice that was there. The run itself is still
    the current one: only its voices are others. The clip alone does not tell:
    it may sound the same and be another label's now, or another model's."""
    app, factory = authed_app
    root = tmp_path / "art"
    rec_id, _first, run_id = await _rerun(factory, root)
    backend = _PausedBackend()
    _override_diarization_backend(app, backend)

    saving = asyncio.create_task(_name(client, run_id, fragment=True))
    await asyncio.wait_for(backend.started.wait(), timeout=10)
    if changed == "the clip":
        _write(root, "outputs/preview_SPEAKER_00_0.wav", b"RIFF cut again")
    elif changed == "the diarization":
        _write(root, "outputs/diarization.json", json.dumps({
            "embedding_model": "ecapa", "segments": [],
        }))
    else:
        clip = root / "outputs/preview_SPEAKER_00_0.wav"
        _write(root, "outputs/speaker_previews.json", json.dumps({
            "SPEAKER_00": [{"path": str(clip), "start": 7.0, "end": 8.0}],
        }))
    files = _files(root)
    backend.go.set()
    resp = await asyncio.wait_for(saving, timeout=10)

    assert (resp.status_code, resp.json()) == (409, {"detail": "voices_changed"})
    assert _files(root) == files
    assert (await _names(factory, rec_id), await _people(factory)) == ({}, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("restore_is", ["about to begin", "about to replace the files"])
async def test_names_given_while_the_previous_version_comes_back_are_not_lost(
    authed_app, client, redis, tmp_path, monkeypatch, restore_is,
):
    """The failed rerun is still in its worker's hands, so the save does not
    wait for it. Before the restore the recording is the rerun's: names saved
    through the run before it went with the restore, although the save had
    answered that they were stored."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, first, run_id = await _rerun(factory, root, status="failed")
    stopped, go = asyncio.Event(), asyncio.Event()
    real_restore, real_thread = reprocess.restore_version, recording_versions.run_in_thread

    async def _restore(*args, **kwargs):
        if restore_is == "about to begin":
            stopped.set()
            await go.wait()
        return await real_restore(*args, **kwargs)

    async def _in_thread(call, *args, **kwargs):
        if call is recording_versions._swap_files and not stopped.is_set():
            stopped.set()
            await go.wait()
        return await real_thread(call, *args, **kwargs)

    monkeypatch.setattr(reprocess, "restore_version", _restore)
    monkeypatch.setattr(recording_versions, "run_in_thread", _in_thread)

    async def _fail() -> None:
        async with factory() as session:
            await reprocess.on_rerun_failed(session, await session.get(Task, run_id))

    # As the save saw it a moment before the failure.
    async def _nobody_else(repo, user_id, task_id):
        task = await repo.lock_task(task_id, may_be_named=True)
        return task, None

    monkeypatch.setattr(speaker_resolution, "_lock_run_with_newest", _nobody_else)
    failing = asyncio.create_task(_fail())
    await asyncio.wait_for(stopped.wait(), timeout=10)
    saving = asyncio.create_task(_name(client, first))
    if restore_is == "about to begin":
        resp = await asyncio.wait_for(saving, timeout=10)
        go.set()
    else:
        await _wait_until_blocked(factory)
        go.set()
        resp = await asyncio.wait_for(saving, timeout=10)
    await asyncio.wait_for(failing, timeout=10)

    text = _files(root)[T]
    if restore_is == "about to begin":
        assert (resp.status_code, resp.json()) == (409, {"detail": "voices_changed"})
        assert await _people(factory) == []
        assert text == b"Speaker 1: base one\n\nSpeaker 2: base two"
    else:
        assert resp.status_code == 200, resp.text
        assert await _names(factory, rec_id) == {"SPEAKER_00": "Zoe"}
        assert b"Zoe: base one" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["running", "awaiting_input"])
async def test_an_older_run_does_not_name_the_voices_of_a_newer_one(
    authed_app, client, redis, tmp_path, status,
):
    """The files are the newer run's: a dialog that was opened before it wrote
    the names of its own voices over them."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, first, _run_id = await _rerun(factory, root, status=status)
    files = _files(root)

    resp = await _name(client, first)

    assert (resp.status_code, resp.json()) == (409, {"detail": "voices_changed"})
    assert _files(root) == files
    assert (await _names(factory, rec_id), await _people(factory)) == ({}, [])


@pytest.mark.asyncio
async def test_a_run_that_goes_on_after_its_voices_are_named_is_not_cancelled(
    authed_app, client, redis, tmp_path,
):
    """A Resume withdraws a cancel left over; this way on did not, and the
    worker cancelled the run without starting it."""
    _app, factory = authed_app
    _rec, _first, run_id = await _rerun(factory, tmp_path / "art")
    bus = _redis_bus(redis)
    await bus.request_cancel(run_id)

    resp = await client.post(
        f"/api/tasks/{run_id}/speakers", json={"resolutions": [], "continue_task": True},
    )

    assert resp.status_code == 200, resp.text
    assert (await _run(factory, run_id)).status.value == "queued"
    assert not await bus.is_cancel_requested(run_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    RedisConnectionError("refused"), RedisTimeoutError("late"), ResponseError("MISCONF"),
])
async def test_names_saved_while_redis_is_away_are_answered_as_saved_and_the_run_goes_on(
    authed_app, client, redis, tmp_path, monkeypatch, error,
):
    """The names were stored, but the answer was an error and the run went on
    waiting, because the requests against it could not be withdrawn."""
    _app, factory = authed_app
    rec_id, _first, run_id = await _rerun(factory, tmp_path / "art")
    monkeypatch.setattr(redis_outage, "redis_outage", redis_outage.RedisOutage())

    async def _fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(redis, "delete", _fail)
    if not isinstance(error, ResponseError):
        monkeypatch.setattr(redis, "publish", _fail)
    resp = await client.post(f"/api/tasks/{run_id}/speakers", json={
        "resolutions": [{
            "speaker_label": "SPEAKER_00", "action": "bind_new", "new_name": "Zoe",
            "add_fragment": False, "outcome": "manual_match",
        }],
        "continue_task": True,
    })

    assert (resp.status_code, resp.json()) == (200, {"results": {"SPEAKER_00": "resolved"}})
    assert await _names(factory, rec_id) == {"SPEAKER_00": "Zoe"}
    assert (await _run(factory, run_id)).status.value == "queued"


# --- a save that stops half way -----------------------------------------------


async def _finished(factory, root: Path) -> tuple:
    """A completed recording whose voices nobody has named. Returns (rec_id, run_id)."""
    run_id, rec_id = await _seed(factory, root)
    _voices(root, "base")
    async with factory() as session:
        for row in await session.scalars(select(MatchDecision)):
            await session.delete(row)
        await session.commit()
    return rec_id, run_id


async def _name_with_a_commit_that(factory, fake, run_id, outcome: str, *, noise: bool = False):
    """Name a voice; the commit that stores it raises. "lost": nothing was
    committed. "unanswered": it was. "died": the process ends there, and
    "died after": right after the commit."""
    from types import SimpleNamespace

    from vts.core.config import get_settings
    from vts.services.speaker_resolution import resolve_and_continue

    async with factory() as session:
        real, dead = session.commit, False

        async def _commit():
            nonlocal dead
            if dead:
                raise _Died()
            if not await session.scalar(select(MatchDecision.id).limit(1)):
                return await real()
            session.commit = real
            if outcome in ("unanswered", "died after"):
                await real()
            if outcome.startswith("died"):
                dead = True
                session.commit = _commit
                # Nothing of this process happens after it.
                session.scalar = session.execute = session.scalars = _commit
                await session.rollback()
                raise _Died()
            raise ConnectionError("the connection was lost during the commit")

        session.commit = _commit
        return await resolve_and_continue(
            session, user_id=USER_ID, task_id=run_id, continue_task=False,
            resolutions=[SimpleNamespace(
                speaker_label="SPEAKER_00", action="bind_new", new_name="Zoe",
                speaker_id=None, voice_sample_id=None, add_fragment=False,
                outcome="manual_match", distance=None, is_noise=noise,
            )],
            redis=fake, settings=get_settings(), diarization=None,
        )


@pytest.mark.asyncio
async def test_a_save_that_is_not_committed_leaves_the_transcript_as_it_was(
    authed_app, client, redis, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)
    before = _files(root)

    with pytest.raises(ConnectionError):
        await _name_with_a_commit_that(factory, redis, run_id, "lost")

    assert await _names(factory, rec_id) == {}
    assert _files(root) == before


@pytest.mark.asyncio
async def test_a_save_whose_commit_went_through_unanswered_stands(
    authed_app, client, redis, tmp_path,
):
    """Answered as failed, it was made again, and the person was there twice."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)

    results, queued = await _name_with_a_commit_that(factory, redis, run_id, "unanswered")

    assert (results, queued) == ({"SPEAKER_00": "resolved"}, False)
    assert await _names(factory, rec_id) == {"SPEAKER_00": "Zoe"}
    assert b"Zoe: base one" in _files(root)[T]
    assert not list((root / "outputs").glob(".*"))


async def _failed_save(
    factory, redis, monkeypatch, run_id, outcome: str, *, noise: bool = False,
) -> tuple:
    """A save whose commit raised (`_name_with_a_commit_that`), held once its
    locks are gone and before it looks whether it was committed. Returns
    (the save, what lets it go on)."""
    released, go = asyncio.Event(), asyncio.Event()
    real = speaker_resolution._settle_failed_save

    async def _settle(session, *args, **kwargs):
        await session.rollback()
        released.set()
        await go.wait()
        return await real(session, *args, **kwargs)

    monkeypatch.setattr(speaker_resolution, "_settle_failed_save", _settle)
    saving = asyncio.create_task(
        _name_with_a_commit_that(factory, redis, run_id, outcome, noise=noise),
    )
    await asyncio.wait_for(released.wait(), timeout=10)
    return saving, go


@pytest.mark.asyncio
async def test_a_save_that_is_not_committed_does_not_take_the_next_ones_for_its_own(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """It found the other's copy, saw that one was committed, and answered that
    its own names were saved."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)
    saving, go = await _failed_save(factory, redis, monkeypatch, run_id, "lost")

    committed, forget = asyncio.Event(), asyncio.Event()
    real = speaker_resolution.forget_transcript

    async def _forget(*args):
        committed.set()
        await forget.wait()
        await real(*args)

    monkeypatch.setattr(speaker_resolution, "forget_transcript", _forget)
    other = asyncio.create_task(_name(client, run_id, name="Ben"))
    await asyncio.wait_for(committed.wait(), timeout=10)
    assert len(undo_copies(root)) == 1
    go.set()
    # Before the save itself: on success it would wait in `_forget`, too.
    await asyncio.wait({saving}, timeout=1)
    forget.set()

    with pytest.raises(ConnectionError):
        await asyncio.wait_for(saving, timeout=10)
    assert (await asyncio.wait_for(other, timeout=10)).status_code == 200
    assert await _names(factory, rec_id) == {"SPEAKER_00": "Ben"}
    assert b"Ben: base one" in _files(root)[T]
    assert undo_copies(root) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("settled_by", ["another save", "the next start"])
async def test_a_committed_save_is_answered_as_saved_whoever_settled_its_copy(
    authed_app, client, redis, tmp_path, monkeypatch, settled_by,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)
    saving, go = await _failed_save(factory, redis, monkeypatch, run_id, "unanswered")
    if settled_by == "another save":
        assert (await _name(client, run_id, name="Ben")).status_code == 200
    else:
        async with factory() as session:
            await reprocess.recover_interrupted_starts(session)
    assert undo_copies(root) == []
    go.set()

    results, _queued = await asyncio.wait_for(saving, timeout=10)

    assert results == {"SPEAKER_00": "resolved"}
    shown = "Ben" if settled_by == "another save" else "Zoe"
    assert await _names(factory, rec_id) == {"SPEAKER_00": shown}
    assert f"{shown}: base one".encode() in _files(root)[T]


@pytest.mark.asyncio
async def test_a_failed_save_waits_for_the_one_under_way(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """That one's names are in the transcript and not committed yet: put back
    now, they would be stored and not shown."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)
    saving, go = await _failed_save(factory, redis, monkeypatch, run_id, "lost")

    written, commit = asyncio.Event(), asyncio.Event()
    real = speaker_resolution.rerender_transcript

    async def _rerender(*args, **kwargs):
        await real(*args, **kwargs)
        written.set()
        await commit.wait()

    monkeypatch.setattr(speaker_resolution, "rerender_transcript", _rerender)
    other = asyncio.create_task(_name(client, run_id, name="Ben"))
    await asyncio.wait_for(written.wait(), timeout=10)
    go.set()
    try:
        await _wait_until_blocked(factory)
    finally:
        commit.set()
        resp = await asyncio.wait_for(other, timeout=10)
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(saving, timeout=10)

    assert resp.status_code == 200, resp.text
    assert await _names(factory, rec_id) == {"SPEAKER_00": "Ben"}
    assert b"Ben: base one" in _files(root)[T]


@pytest.mark.asyncio
@pytest.mark.parametrize("next_one", [
    "the next start", "another save", "an archive", "a new run", "a delete of the run",
])
@pytest.mark.parametrize("when", ["died", "died after"])
async def test_a_save_that_died_is_settled_by_whoever_comes_next(
    authed_app, client, redis, tmp_path, when, next_one,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)
    before = _files(root)
    with pytest.raises(_Died):
        await _name_with_a_commit_that(factory, redis, run_id, when)
    committed = when == "died after"
    assert await _names(factory, rec_id) == ({"SPEAKER_00": "Zoe"} if committed else {})
    assert b"Zoe" in _files(root)[T]

    where = root
    if next_one == "the next start":
        async with factory() as session:
            await reprocess.recover_interrupted_starts(session)
    elif next_one == "another save":
        resp = await client.post(f"/api/tasks/{run_id}/speakers", json={
            "resolutions": [], "continue_task": False,
        })
        assert resp.status_code == 200, resp.text
    elif next_one == "an archive":
        resp = await client.post(f"/api/recordings/{rec_id}/archive")
        assert resp.status_code == 200, resp.text
    elif next_one == "a new run":
        await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
        [where] = _versions(root)
    else:
        resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
        assert resp.json() == {"results": {str(run_id): "deleted"}}

    text = _files(where)[T]
    if committed:
        assert b"Zoe: base one" in text
    elif next_one != "another save":
        assert text == before[T]
        assert _files(where)[J] == before[J]
    else:
        # It renders the transcript itself, from the rows.
        assert b"Zoe" not in text
    assert not list((root / "outputs").glob(".*"))


async def _died_with_a_copy_that(factory, redis, root: Path, holds: bytes) -> tuple:
    """A save that died uncommitted, whose copy of the transcript reads
    `holds`. Returns (rec_id, run_id, the copy)."""
    rec_id, run_id = await _finished(factory, root)
    with pytest.raises(_Died):
        await _name_with_a_commit_that(factory, redis, run_id, "died")
    [copy] = undo_copies(root)
    copy.write_bytes(holds)
    return rec_id, run_id, copy


@pytest.mark.asyncio
@pytest.mark.parametrize("holds", [
    b"{", b"[]", b'{"transcript.txt": 1}', b"\xff",
], ids=["cut off", "no names", "no text", "no ascii"])
async def test_a_damaged_copy_of_the_transcript_does_not_keep_the_run_from_its_delete(
    authed_app, client, redis, tmp_path, holds,
):
    """Trying again would not help. What it held is not known, so what lies
    there stays."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id, copy = await _died_with_a_copy_that(factory, redis, root, holds)
    left = {rel: data for rel, data in _files(root).items() if rel in (T, J)}
    assert len(left) == 2

    # Whoever builds on the files does not: they may not be the rows'.
    resp = await client.post(f"/api/recordings/{rec_id}/archive")
    assert (resp.status_code, resp.json()) == (409, {"detail": "files_unsettled"})
    assert copy.exists()

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert (resp.status_code, resp.json()) == (200, {"results": {str(run_id): "deleted"}})
    assert not copy.exists()
    assert {rel: _files(root)[rel] for rel in left} == left


@pytest.mark.asyncio
async def test_a_copy_of_the_transcript_the_disk_does_not_give_refuses_the_delete(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """That may pass, and the copy is the only one."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _finished(factory, root)
    before = _files(root)
    with pytest.raises(_Died):
        await _name_with_a_commit_that(factory, redis, run_id, "died")
    [copy] = undo_copies(root)
    real = Path.read_text

    def _read_text(path, *args, **kwargs):
        if path == copy:
            raise OSError("the disk did not answer")
        return real(path, *args, **kwargs)

    with monkeypatch.context() as away:
        away.setattr(Path, "read_text", _read_text)
        resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert (resp.status_code, resp.json()) == (409, {"detail": "delete_unsettled"})
    assert copy.exists()

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert resp.json() == {"results": {str(run_id): "deleted"}}
    assert (_files(root)[T], _files(root)[J]) == (before[T], before[J])


@pytest.mark.asyncio
async def test_a_damaged_copy_does_not_cost_a_deleted_rerun_what_it_transcribed(
    authed_app, client, redis, tmp_path,
):
    """Its results are kept in a version only when the files are its own. They
    are: only the names in them may not be stored."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, _first, run_id = await _rerun(factory, root)
    async with factory() as session:
        await Repo(session).add_asr_segment(
            task_id=run_id, recording_id=rec_id, segment_index=0, start_sec=0.0, end_sec=1.0,
            text="rerun one", raw_json={},
        )
        await session.commit()
    copy = root / f"outputs/.before-naming.{uuid.uuid4()}.json"
    copy.write_text("{")

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    assert resp.json() == {"results": {str(run_id): "deleted"}}
    assert _files(root)[T] == b"Speaker 1: base one\n\nSpeaker 2: base two"
    kept = [
        version for version in _versions(root)
        if json.loads((version / "manifest.json").read_text())["reason"] == f"deleted-{run_id}"
    ]
    assert [b"rerun one" in (version / T).read_bytes() for version in kept] == [True]


# --- a version put back while a save's copy lies there ------------------------


@pytest.mark.parametrize("version", [
    "lost another file", "lost the transcript", "never held it", "lost its manifest and transcript",
])
def test_a_version_that_comes_back_takes_the_copy_of_the_transcript_it_replaces_with_it(
    tmp_path, version,
):
    """A copy that outlives its transcript would be put over the version's by
    the next settle. One whose transcript stays may be all there is."""
    root = tmp_path / "art"
    _voices(root, "of the run")
    _write(root, "summary/final.md", "summary")
    copy = root / f"outputs/.before-naming.{uuid.uuid4()}.json"
    copy.write_text("{}")
    source = root / "versions/001-x"
    held = [T, J, "summary/final.md"]
    if version == "never held it":
        held = ["summary/final.md"]
    for rel in held:
        _write(source, rel, "of the version")
    if version == "lost another file":
        (source / "summary/final.md").unlink()
    elif version.startswith("lost"):
        (source / T).unlink()
    current = [T, J, "summary/final.md"]
    if version == "lost its manifest and transcript":
        # Nobody can say what it held: what is found, over nothing removed.
        (source / J).unlink()
        held, current = ["summary/final.md"], []

    recording_versions._swap_files(root, source, current, {"files": held}, lost_ok=True)

    stays = version not in ("lost another file", "never held it")
    assert copy.exists() == stays
    if version == "lost another file":
        assert (root / T).read_text() == "of the version"
    elif version == "never held it":
        assert not (root / T).exists()
    else:
        assert b"of the run" in (root / T).read_bytes()


@pytest.mark.asyncio
async def test_a_transcript_is_replaced_whole(authed_app, client, tmp_path, monkeypatch):
    """The text file was written in place: a reader, or a full disk, met half
    of it."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _rec, run_id = await _finished(factory, root)
    inode = (root / T).stat().st_ino
    reader = (root / T).open("rb")

    assert (await _name(client, run_id)).status_code == 200

    with reader:
        assert reader.read() == b"Speaker 1: base one\n\nSpeaker 2: base two"
    assert (root / T).stat().st_ino != inode


# --- the search index, computed remotely after the save -----------------------


class _Gateway:
    """The embedding service: each request is held until it is let go, or
    refused."""

    def __init__(self, monkeypatch) -> None:
        self.requests: list[asyncio.Future] = []
        self._sent: list[asyncio.Task] = []
        self._open = False
        self._came = asyncio.Condition()
        gateway = self

        class _Client:
            def __init__(self, **_kwargs) -> None:
                pass

            async def embed(self, texts):
                answer = asyncio.get_running_loop().create_future()
                if gateway._open:
                    answer.set_result(None)
                async with gateway._came:
                    gateway.requests.append(answer)
                    gateway._came.notify_all()
                await answer
                return [[1.0] * 1024 for _ in texts]

        monkeypatch.setattr("vts.services.embeddings.EmbeddingClient", _Client)
        monkeypatch.setattr("vts.services.indexing._embedding_model", lambda settings: "bge-m3")

    async def asked(self, times: int) -> None:
        async with self._came:
            await asyncio.wait_for(
                self._came.wait_for(lambda: len(self.requests) >= times), timeout=10,
            )


    def send(self, request) -> asyncio.Task:
        self._sent.append(asyncio.ensure_future(request))
        return self._sent[-1]

    async def close(self) -> None:
        """Whatever a failed test left waiting would hold up the next one."""
        self._open = True
        for answer in self.requests:
            if not answer.done():
                answer.set_result(None)
        await asyncio.gather(*self._sent, return_exceptions=True)


@pytest.fixture
async def gateway(authed_app, _no_embeddings, monkeypatch):
    gateway = _Gateway(monkeypatch)
    yield gateway
    await gateway.close()


async def _indexed(factory, rec_id) -> str:
    """What a search of the recording finds."""
    async with factory() as session:
        return " ".join(await session.scalars(
            select(TranscriptChunk.text).where(TranscriptChunk.recording_id == rec_id)
            .order_by(TranscriptChunk.chunk_index)
        ))


async def _mark_noise(client, run_id, label: str):
    return await client.post(f"/api/tasks/{run_id}/speakers", json={
        "resolutions": [{
            "speaker_label": label, "action": "leave_anonymous", "outcome": "left_anonymous",
            "is_noise": True,
        }],
        "continue_task": False,
    })


async def _old_index(factory, rec_id) -> None:
    async with factory() as session:
        await session.execute(delete(TranscriptChunk))
        session.add(TranscriptChunk(
            recording_id=rec_id, user_id=USER_ID, chunk_index=0, text="old", start_sec=0.0,
            end_sec=1.0, speakers=[], embedding=[1.0] * 1024, embedding_model="bge-m3",
        ))
        await session.commit()


@pytest.mark.asyncio
async def test_indexing_the_transcript_again_holds_up_nobody(
    authed_app, client, redis, tmp_path, gateway,
):
    """The names were committed after the remote calls, and until then nobody
    else could touch the run or the recording. A run that waited for its names
    goes on at once."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, _first, run_id = await _rerun(factory, root)
    await _old_index(factory, rec_id)

    saving = gateway.send(client.post(f"/api/tasks/{run_id}/speakers", json={
        "resolutions": [{
            "speaker_label": "SPEAKER_00", "action": "bind_new", "new_name": "Zoe",
            "add_fragment": False, "outcome": "manual_match",
        }],
        "continue_task": True,
    }))
    await gateway.asked(1)
    try:
        names = await _names(factory, rec_id)
        status = (await _run(factory, run_id)).status.value
        async with factory() as other:
            idle = await other.scalar(text(
                "select count(*) from pg_stat_activity"
                " where datname = current_database() and state like 'idle in transaction%'"
            ))
            await other.execute(select(Task.id).where(Task.id == run_id).with_for_update(nowait=True))
            await other.execute(
                select(Recording.id).where(Recording.id == rec_id).with_for_update(nowait=True)
            )
    finally:
        gateway.requests[0].set_result(None)
        resp = await asyncio.wait_for(saving, timeout=10)

    assert resp.status_code == 200, resp.text
    assert (names, status, idle) == ({"SPEAKER_00": "Zoe"}, "queued", 0)
    assert await _indexed(factory, rec_id) == "rerun one rerun two"


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [(0, 1), (1, 0)], ids=["in order", "the last one first"])
async def test_two_saves_at_once_leave_the_index_of_the_last(
    authed_app, client, redis, tmp_path, gateway, answered,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)
    saves = [gateway.send(_mark_noise(client, run_id, "SPEAKER_01"))]
    await gateway.asked(1)
    saves.append(gateway.send(client.post(f"/api/tasks/{run_id}/speakers", json={
        "resolutions": [
            {"speaker_label": "SPEAKER_00", "action": "leave_anonymous", "is_noise": True,
             "outcome": "left_anonymous"},
            {"speaker_label": "SPEAKER_01", "action": "leave_anonymous",
             "outcome": "left_anonymous"},
        ],
        "continue_task": False,
    })))
    await gateway.asked(2)

    for n in answered:
        gateway.requests[n].set_result(None)
        assert (await asyncio.wait_for(saves[n], timeout=10)).status_code == 200

    assert b"base two" in _files(root)[T] and b"base one" not in _files(root)[T]
    assert await _indexed(factory, rec_id) == "base two"


@pytest.mark.asyncio
async def test_a_save_stands_when_its_transcript_cannot_be_indexed(
    authed_app, client, redis, tmp_path, gateway, caplog,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)
    await _old_index(factory, rec_id)

    saving = gateway.send(_name(client, run_id))
    await gateway.asked(1)
    gateway.requests[0].set_exception(ConnectionError("the gateway is down"))
    resp = await asyncio.wait_for(saving, timeout=10)

    assert resp.status_code == 200, resp.text
    assert await _names(factory, rec_id) == {"SPEAKER_00": "Zoe"}
    assert await _indexed(factory, rec_id) == "old"
    assert "failed to index recording" in caplog.text


@pytest.mark.asyncio
async def test_a_save_does_not_wait_long_for_the_recording_to_store_its_index(
    authed_app, client, redis, tmp_path, gateway, monkeypatch, caplog,
):
    """Whoever holds it may be computing an index itself."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)
    await _old_index(factory, rec_id)
    monkeypatch.setattr("vts.services.indexing._STORE_LOCK_TIMEOUT", "50ms")

    saving = gateway.send(_name(client, run_id))
    await gateway.asked(1)
    async with factory() as other:
        await Repo(other).lock_recording(rec_id)
        gateway.requests[0].set_result(None)
        resp = await asyncio.wait_for(saving, timeout=10)

    assert resp.status_code == 200, resp.text
    assert await _indexed(factory, rec_id) == "old"
    assert "its search index is stale" in caplog.text


@pytest.mark.asyncio
async def test_a_new_run_that_began_meanwhile_does_not_get_the_old_index_back(
    authed_app, client, redis, tmp_path, gateway,
):
    """The start took the text away and its passages out of the search."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)

    saving = gateway.send(_name(client, run_id))
    await gateway.asked(1)
    await asyncio.wait_for(_start(
        factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"),
    ), timeout=5)
    gateway.requests[0].set_result(None)

    assert (await asyncio.wait_for(saving, timeout=10)).status_code == 200
    assert await _indexed(factory, rec_id) == ""


@pytest.mark.asyncio
async def test_the_index_is_stored_although_another_save_has_just_failed(
    authed_app, client, redis, tmp_path, gateway, monkeypatch,
):
    """Its text lies there until somebody settles it. Taken for the current
    one, it left the recording with the index from before both."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)
    await _old_index(factory, rec_id)
    saving = gateway.send(_name(client, run_id))
    await gateway.asked(1)
    failing, go = await _failed_save(factory, redis, monkeypatch, run_id, "lost", noise=True)
    assert b"base one" not in _files(root)[T]

    gateway.requests[0].set_result(None)
    assert (await asyncio.wait_for(saving, timeout=10)).status_code == 200
    go.set()

    with pytest.raises(ConnectionError):
        await asyncio.wait_for(failing, timeout=10)
    assert b"Zoe: base one" in _files(root)[T]
    assert await _indexed(factory, rec_id) == "base one base two"


@pytest.mark.asyncio
async def test_the_index_of_a_save_waits_for_the_next_save_under_way(
    authed_app, client, redis, tmp_path, gateway, monkeypatch,
):
    """Its transcript is written and not committed: settled now, the names
    would be stored and not shown."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _finished(factory, root)
    saving = gateway.send(_name(client, run_id))
    await gateway.asked(1)

    written, commit = asyncio.Event(), asyncio.Event()
    real = speaker_resolution.rerender_transcript

    async def _rerender(*args, **kwargs):
        await real(*args, **kwargs)
        written.set()
        await commit.wait()

    monkeypatch.setattr(speaker_resolution, "rerender_transcript", _rerender)
    other = gateway.send(_name(client, run_id, name="Ben"))
    await asyncio.wait_for(written.wait(), timeout=10)
    gateway.requests[0].set_result(None)
    try:
        await _wait_until_blocked(factory)
    finally:
        commit.set()
    assert (await asyncio.wait_for(saving, timeout=10)).status_code == 200
    await gateway.asked(2)
    gateway.requests[1].set_result(None)

    assert (await asyncio.wait_for(other, timeout=10)).status_code == 200
    assert await _names(factory, rec_id) == {"SPEAKER_00": "Ben"}
    assert b"Ben: base one" in _files(root)[T]
    assert await _indexed(factory, rec_id) == "base one base two"


@pytest.mark.asyncio
async def test_a_run_that_cannot_go_on_does_not_keep_the_names_from_the_index(
    authed_app, client, redis, tmp_path, gateway, monkeypatch,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, _first, run_id = await _rerun(factory, root)

    async def _refused(*_args, **_kwargs):
        raise reprocess.RunInProgress()

    monkeypatch.setattr(speaker_resolution, "_continue_waiting_run", _refused)
    saving = gateway.send(client.post(
        f"/api/tasks/{run_id}/speakers", json={"resolutions": [], "continue_task": True},
    ))
    await gateway.asked(1)
    gateway.requests[0].set_result(None)

    assert (await asyncio.wait_for(saving, timeout=10)).status_code == 409
    assert await _indexed(factory, rec_id) == "rerun one"


# --- the voices as the MCP view lists them ------------------------------------


async def _retry_that_died(factory, root: Path) -> tuple:
    """A parked rerun, with a voice of its own, whose Retry died over the
    files. Returns (rec_id, run_id)."""
    rec_id, _first, run_id = await _rerun(factory, root)
    _write(root, "outputs/speaker_matches.json", '{"SPEAKER_07": {"outcome": "miss"}}')
    await _park(factory, run_id)
    async with factory() as session:
        await reprocess.on_rerun_retry(session, await session.get(Task, run_id))
        await session.rollback()
    assert b"SPEAKER_07" in _files(root)["outputs/speaker_matches.json"]
    return rec_id, run_id


@pytest.mark.asyncio
async def test_the_mcp_view_lists_the_voices_of_the_version_shown(
    mcp_for, redis, tmp_path, monkeypatch,
):
    """It listed the failed run's, and offered to name those. When they cannot
    be told, it says so."""
    mcp, factory = mcp_for
    rec_id, _run_id = await _retry_that_died(factory, tmp_path / "art")
    args = {"recording_id": str(rec_id)}

    def _full(*_args, **_kwargs):
        raise OSError("disk full")

    async with mcp:
        with monkeypatch.context() as full:
            full.setattr(reprocess, "restore_version_files", _full)
            refused = [
                await mcp.call_tool("show_speakers", args, raise_on_error=False),
                await mcp.call_tool("app_resolve_speakers", {
                    **args, "voices": {"SPEAKER_00": {"kind": "anonymous"}},
                }, raise_on_error=False),
            ]
        assert [("put back in order" in one.content[0].text) for one in refused] == [True, True]
        # A save does not need the view to have put them in order.
        saved = await mcp.call_tool("app_resolve_speakers", {
            **args, "voices": {"SPEAKER_01": {"kind": "anonymous"}},
        })
        assert saved.structured_content["results"] == {"SPEAKER_01": "resolved"}
        shown = (await mcp.call_tool("show_speakers", args)).structured_content["voices"]
    assert [voice["label"] for voice in shown] == ["SPEAKER_00", "SPEAKER_01"]


@pytest.mark.asyncio
async def test_the_mcp_save_says_that_the_voices_have_changed(
    mcp_for, redis, tmp_path, monkeypatch,
):
    mcp, factory = mcp_for
    rec_id, _run_id = await _retry_that_died(factory, tmp_path / "art")

    async def _changed(*_args, **_kwargs):
        raise HTTPException(status_code=409, detail="voices_changed")

    monkeypatch.setattr("vts.services.speaker_resolution.resolve_and_continue", _changed)
    async with mcp:
        refused = await mcp.call_tool("app_resolve_speakers", {
            "recording_id": str(rec_id), "voices": {"SPEAKER_00": {"kind": "anonymous"}},
        }, raise_on_error=False)
    assert "nothing was saved" in refused.content[0].text


@pytest.mark.asyncio
async def test_the_mcp_view_settles_the_files_before_it_lists_the_voices(
    mcp_for, redis, tmp_path,
):
    mcp, factory = mcp_for
    rec_id, _run_id = await _retry_that_died(factory, tmp_path / "art")

    async with mcp:
        shown = (await mcp.call_tool("show_speakers", {"recording_id": str(rec_id)}))
    labels = [voice["label"] for voice in shown.structured_content["voices"]]
    assert labels == ["SPEAKER_00", "SPEAKER_01"]


@pytest.mark.asyncio
async def test_the_apis_start_puts_back_what_a_retry_that_died_replaced(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The API makes a Retry, and only the worker's start looked for one that
    had died: when the API alone went down, pages showed the failed run."""
    _app, factory = authed_app
    root = tmp_path / "art"
    await _retry_that_died(factory, root)
    monkeypatch.setattr("vts.db.session.SessionLocal", factory)

    await _the_apis_start()

    assert b"base one" in _files(root)[T]
