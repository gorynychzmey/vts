"""A second edit of an unfinished run while the first waits (vts-6ybt).

A Start on a running run answers 202 and waits for the step in hand. A dialog
opened again in that time shows the settings the run WILL have, everything is
measured against them, and a second Start adds to the first instead of
replacing it. A dialog whose settings are no longer the run's is refused.
"""
from __future__ import annotations

import uuid

import pytest

from tests.test_edit_apply import (  # noqa: F401 - fixtures
    BASE_OPTIONS,
    WITH_NOTE,
    _dequeue,
    _edit,
    _lock,
    _no_embeddings,
    _pending_edit_is_sql_null,
    _pool,
    _processor,
    _redis_bus,
    _run,
    _seed,
    _set,
    _stage,
    _start,
    _status_events,
    _until,
    _wire_redis,
    redis,
)
from tests.test_worker_holds_run import (
    _rerun,
    _status_is,
    _steps_that_tell_their_settings,
    _working,
)
from vts.db.models import StepStatus, TaskStatus

ENGLISH = {**BASE_OPTIONS, "language": "en"}


async def _start_edit(client, rec_id, held, *, options, start_stage, resend=True):
    return await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": options, "start_stage": start_stage, "resend": resend,
        "lock_token": held["token"], "base": held["base"],
    })


async def _preview(client, rec_id, held, options) -> dict:
    resp = await client.post(f"/api/recordings/{rec_id}/reprocess/preview", json={
        "options": options, "lock_token": held["token"],
    })
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_the_lock_answers_the_runs_settings_and_where_it_stands(
    authed_app, client, redis, tmp_path,
):
    _app, factory = authed_app
    _rec_id, run_id = await _rerun(factory, tmp_path / "art")
    await _set(factory, run_id, steps={
        "detect_language": StepStatus.completed, "transcribe_segments": StepStatus.completed,
        "diarize": StepStatus.completed, "merge_transcript": StepStatus.completed,
        "match_speakers": StepStatus.completed,
    })

    held = await _lock(client, run_id)

    assert held["options"]["language"] is None
    assert held["options"]["prompts"] == BASE_OPTIONS["prompts"]
    # Settings only: no marker of the run's.
    assert "base_version" not in held["options"]
    assert (held["pending_start_stage"], held["resend"]) == (None, None)
    assert held["position"] == "clean_text"
    assert held["base"]


@pytest.mark.asyncio
async def test_a_second_start_adds_to_the_edit_that_waits(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The language first, then one more prompt, both during one step."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _rerun(factory, root)
    seen: dict = {}

    async def _two_starts() -> None:
        first = await _lock(client, run_id)
        resp = await _start_edit(
            client, rec_id, first, options=ENGLISH, start_stage="transcription", resend=False,
        )
        assert resp.status_code == 202, resp.text
        second = await _lock(client, run_id)
        seen["shown"] = {key: second[key] for key in ("pending_start_stage", "resend")}
        seen["language"] = second["options"]["language"]
        # Measured against what the run will have: nothing changed yet, then
        # the prompts only.
        seen["unchanged"] = (await _preview(client, rec_id, second, ENGLISH))["first_changed"]
        both = {**ENGLISH, "prompts": WITH_NOTE}
        preview = await _preview(client, rec_id, second, both)
        seen["changed"] = (preview["first_changed"], preview["error"])
        resp = await _start_edit(
            client, rec_id, second, options=both, start_stage="prompts", resend=True,
        )
        seen["second"] = (resp.status_code, resp.json())
        seen["stored"] = (await _run(factory, run_id)).pending_edit

    finished = _steps_that_tell_their_settings(
        monkeypatch, root, {"transcribe_segments": _two_starts},
    )
    pool = _pool(factory, _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)), redis)
    async with _working(pool):
        await _until(_status_is(factory, run_id, "completed", "failed"), tries=1000)

    stored_edit = seen.pop("stored")
    assert seen == {
        "shown": {"pending_start_stage": "transcription", "resend": False},
        "language": "en", "unchanged": None, "changed": ("prompts", None),
        "second": (202, {"applied": False, "pending": True}),
    }
    # The earlier start of the two, and the later word on sending again.
    assert (stored_edit["start_stage"], stored_edit["resend"]) == ("transcription", True)
    stored = await _run(factory, run_id)
    assert stored.status == TaskStatus.completed
    assert (stored.options["language"], stored.options["prompts"]) == ("en", WITH_NOTE)
    assert (root / "outputs/transcript.txt").read_text() == "in en"
    assert finished[:2] == ["detect_language", "transcribe_segments"]
    assert finished[2:] == ["detect_language", "transcribe_segments", "merge_transcript"]


@pytest.mark.asyncio
async def test_a_start_after_the_first_edit_was_applied_keeps_it(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The dialog opened while the first edit waited; the worker applies it
    before the second Start. The dialog showed the first edit's settings, so
    its Start carries them on."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _rerun(factory, root)
    held: dict = {}

    async def _start_and_reopen() -> None:
        first = await _lock(client, run_id)
        resp = await _start_edit(client, rec_id, first, options=ENGLISH, start_stage="transcription")
        assert resp.status_code == 202
        held.update(await _lock(client, run_id))

    _steps_that_tell_their_settings(monkeypatch, root, {"transcribe_segments": _start_and_reopen})
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run_id)
    # Applied, and held back from the worker by the open dialog.
    assert await _pending_edit_is_sql_null(factory, run_id)
    assert (await _run(factory, run_id)).options["language"] == "en"
    assert await _dequeue(factory) is None

    resp = await _start_edit(
        client, rec_id, held, options={**ENGLISH, "prompts": WITH_NOTE}, start_stage="prompts",
    )

    assert (resp.status_code, resp.json()) == (200, {"applied": True})
    stored = await _run(factory, run_id)
    assert (stored.options["language"], stored.options["prompts"]) == ("en", WITH_NOTE)
    assert stored.status == TaskStatus.queued


@pytest.mark.asyncio
async def test_a_start_on_settings_the_run_no_longer_has_is_refused(
    authed_app, client, redis, tmp_path, monkeypatch,
):
    """The first edit could not be applied while the second dialog was open:
    the run keeps its old settings, which this dialog never showed."""
    from vts.services import reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id, run_id = await _rerun(factory, root)
    held: dict = {}

    async def _start_and_reopen() -> None:
        first = await _lock(client, run_id)
        await _start_edit(client, rec_id, first, options=ENGLISH, start_stage="transcription")
        held.update(await _lock(client, run_id))
        async with factory() as session:
            await reprocess.drop_pending_edit(
                session, _redis_bus(redis), run_id, reason=reprocess.APPLY_FAILED,
            )

    _steps_that_tell_their_settings(monkeypatch, root, {"transcribe_segments": _start_and_reopen})
    await _processor(factory, tmp_path, monkeypatch, _redis_bus(redis)).process_task(run_id)

    resp = await _start_edit(
        client, rec_id, held, options={**ENGLISH, "prompts": WITH_NOTE}, start_stage="transcription",
    )

    assert (resp.status_code, resp.json()["detail"]) == (409, "settings_changed")
    stored = await _run(factory, run_id)
    assert (stored.options["language"], stored.options["prompts"]) == (None, BASE_OPTIONS["prompts"])
    assert await _pending_edit_is_sql_null(factory, run_id)
    # The lock is the dialog's still: closing it lets the run go on.
    assert stored.edit_lock_token == uuid.UUID(held["token"])


@pytest.mark.asyncio
async def test_a_start_later_than_the_change_is_refused_against_the_waiting_edit(
    authed_app, client, redis, tmp_path,
):
    _app, factory = authed_app
    rec_id, run_id = await _rerun(factory, tmp_path / "art")
    await _set(factory, run_id, status="running")
    first = await _lock(client, run_id)
    resp = await _start_edit(client, rec_id, first, options=ENGLISH, start_stage="transcription")
    assert resp.status_code == 202
    second = await _lock(client, run_id)

    # Back to the run's own language: a change against the waiting edit.
    resp = await _start_edit(client, rec_id, second, options=BASE_OPTIONS, start_stage="prompts")

    assert (resp.status_code, resp.json()["detail"]) == (422, "stage_after_change")
    assert (await _run(factory, run_id)).pending_edit["options"]["language"] == "en"


@pytest.mark.asyncio
async def test_a_start_on_a_stopped_run_with_an_edit_waiting_merges_it(
    authed_app, client, redis, tmp_path,
):
    """Resumed with the edit still waiting, the run is queued: the second
    Start is applied at once, with the first one's earlier stage."""
    _app, factory = authed_app
    rec_id, run_id = await _rerun(factory, tmp_path / "art")
    await _set(
        factory, run_id, status="queued",
        steps={"detect_language": StepStatus.completed, "transcribe_segments": StepStatus.completed,
               "merge_transcript": StepStatus.completed},
        pending_edit={"options": ENGLISH, "start_stage": "transcription", "resend": True},
    )
    held = await _lock(client, run_id)

    resp = await _start_edit(
        client, rec_id, held, options={**ENGLISH, "prompts": WITH_NOTE}, start_stage="prompts",
    )

    assert (resp.status_code, resp.json()) == (200, {"applied": True})
    stored = await _run(factory, run_id)
    assert (stored.options["language"], stored.options["prompts"]) == ("en", WITH_NOTE)
    assert await _pending_edit_is_sql_null(factory, run_id)
    from tests.test_edit_apply import _steps

    assert (await _steps(factory, run_id))["transcribe_segments"] == "pending"
