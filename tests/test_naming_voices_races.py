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
from sqlalchemy import select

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
from vts.db.models import MatchDecision, Recording, Speaker, Task
from vts.services import recording_versions, reprocess, speaker_resolution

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
async def test_a_clip_that_changed_while_it_was_embedded_is_not_saved_for_the_person(
    authed_app, client, redis, tmp_path,
):
    """The embedding is of the voice that was there. The run itself is still
    the current one: only its voices are others."""
    app, factory = authed_app
    root = tmp_path / "art"
    rec_id, _first, run_id = await _rerun(factory, root)
    backend = _PausedBackend()
    _override_diarization_backend(app, backend)

    saving = asyncio.create_task(_name(client, run_id, fragment=True))
    await asyncio.wait_for(backend.started.wait(), timeout=10)
    _voices(root, "cut again")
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


async def _name_with_a_commit_that(factory, fake, run_id, outcome: str):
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
                outcome="manual_match", distance=None, is_noise=False,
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
