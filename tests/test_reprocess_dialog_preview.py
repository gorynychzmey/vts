"""What the reprocess dialog's preview answers (vts-6ybt, Stage 3b Task 4).

The dialog sends the form's own options to the preview on every change, and
the server decides what changed. Opened and left untouched, the form can
differ from the stored options without the user changing anything: refs to
deleted prompts and destinations are dropped, the vendor prompt is ticked
under its row's uuid while the order may name it the historical way, and a
recording without an options snapshot shows the new-task defaults. None of
that is a change. The bodies below are what the form sends in those states,
written out (tests/ui/scenarios/reprocess-dialog-start.mjs asserts the same
bodies leave the browser).

The preview also answers every refusal a start would give, as a code the
dialog translates, so the dialog never offers a stage it cannot start.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from tests.test_edit_apply import _no_embeddings, redis  # noqa: F401 - fixtures
from tests.test_reprocess_start import (  # noqa: F401 - _wire_redis is an autouse fixture
    BASE_OPTIONS,
    MEMO,
    USER_ID,
    _seed,
    _steps,
    _versions,
    _wire_redis,
)
from vts.db.models import Prompt, Recording, Task, TaskStatus, utcnow
from vts.db.repo import Repo

VENDOR = "6f1d2c3b-0000-4000-8000-0000000000aa"
GHOST_PROMPT = "6f1d2c3b-0000-4000-8000-0000000000ff"
GHOST_TARGET = "7a1d2c3b-0000-4000-8000-0000000000ff"
ALL_STAGES = [
    "download", "transcription", "diarization", "speaker_matching",
    "clean_text", "prompts", "delivery",
]
EVERY_STAGE = [{"stage": s, "selectable": True} for s in ALL_STAGES]

# What the form sends, untouched, for the seeded recording (BASE_OPTIONS:
# diarized, the summary and Memo): the vendor prompt is ticked under its row.
FORM_SEEDED = {
    "language": "", "audio_only": False, "transcript": True, "diarize": True,
    "speaker_no_manual_stop": False,
    "prompts": [{"source": "user", "id": VENDOR}, {"source": "user", "id": MEMO}],
    "delivery": [],
}
# ...for a recording with no options snapshot: the new-task defaults.
FORM_NO_SNAPSHOT = {
    "language": "", "audio_only": False, "transcript": True, "diarize": False,
    "speaker_no_manual_stop": False,
    "prompts": [{"source": "user", "id": VENDOR}],
    "delivery": [],
}


async def _with_vendor_row(factory) -> None:
    """The user's copy of the vendor prompt, as /api/prompts materialises it."""
    async with factory() as session:
        if await session.get(Prompt, uuid.UUID(VENDOR)) is None:
            session.add(Prompt(
                id=uuid.UUID(VENDOR), user_id=USER_ID, name="Summary",
                system_prompt="Summarise.", is_system=True,
            ))
        await session.commit()


async def _seeded(factory, root: Path, **recording_cols) -> uuid.UUID:
    _first, rec_id = await _seed(factory, root)
    await _with_vendor_row(factory)
    if recording_cols:
        async with factory() as session:
            recording = await session.get(Recording, rec_id)
            for key, value in recording_cols.items():
                setattr(recording, key, value)
            await session.commit()
    return rec_id


async def _preview(client, rec_id, options, **extra) -> dict:
    resp = await client.post(
        f"/api/recordings/{rec_id}/reprocess/preview", json={"options": options, **extra},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


UNTOUCHED = {
    "first_changed": None, "stages": EVERY_STAGE, "media_gone": False,
    "error": None, "error_code": None,
}


# --- an untouched dialog changes nothing ------------------------------------


@pytest.mark.asyncio
async def test_untouched_form_over_the_historical_summary_ref_changes_nothing(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art")

    assert await _preview(client, rec_id, FORM_SEEDED) == UNTOUCHED


@pytest.mark.asyncio
async def test_untouched_form_over_dangling_refs_changes_nothing(authed_app, client, tmp_path):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art", options={
        **BASE_OPTIONS,
        "prompts": [
            {"source": "system", "id": "summary"},
            {"source": "user", "id": MEMO},
            {"source": "user", "id": GHOST_PROMPT},
        ],
        "delivery": [{"deliver_to": GHOST_TARGET}],
    })

    assert await _preview(client, rec_id, FORM_SEEDED) == UNTOUCHED


@pytest.mark.asyncio
async def test_untouched_form_without_an_options_snapshot_changes_nothing(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art", options=None)

    assert await _preview(client, rec_id, FORM_NO_SNAPSHOT) == UNTOUCHED


@pytest.mark.asyncio
async def test_an_order_naming_the_vendor_row_matches_the_historical_ref(
    authed_app, client, tmp_path,
):
    """The other spelling round: the order names the row, the form sends the
    historical ref (an older payload)."""
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art", options={
        **BASE_OPTIONS,
        "prompts": [{"source": "user", "id": VENDOR}, {"source": "user", "id": MEMO}],
    })

    assert await _preview(client, rec_id, BASE_OPTIONS) == UNTOUCHED


@pytest.mark.asyncio
async def test_a_real_change_still_counts(authed_app, client, tmp_path):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art")

    body = await _preview(client, rec_id, {**FORM_SEEDED, "diarize": False})
    assert body["first_changed"] == "diarization"
    assert [s["selectable"] for s in body["stages"]] == [True, True, True, False, False, False, False]
    dropped_memo = await _preview(client, rec_id, {
        **FORM_SEEDED, "prompts": [{"source": "user", "id": VENDOR}],
    })
    assert dropped_memo["first_changed"] == "prompts"


@pytest.mark.asyncio
async def test_an_order_naming_both_summary_spellings_matches_the_form(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art", options={
        **BASE_OPTIONS,
        "prompts": [
            {"source": "system", "id": "summary"},
            {"source": "user", "id": VENDOR},
            {"source": "user", "id": MEMO},
        ],
    })

    assert await _preview(client, rec_id, FORM_SEEDED) == UNTOUCHED


@pytest.mark.asyncio
async def test_a_legacy_order_without_a_transcript_has_no_prompts(authed_app, client, tmp_path):
    """No `prompts` key reads as the summary fallback; without a transcript
    no prompt runs, and the form sends none."""
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art", options={
        "language": None, "audio_only": False, "transcript": False, "diarize": False,
    })

    body = await _preview(client, rec_id, {
        "language": "", "audio_only": False, "transcript": False, "diarize": False,
        "speaker_no_manual_stop": False, "prompts": [], "delivery": [],
    })
    assert body == UNTOUCHED


@pytest.mark.asyncio
@pytest.mark.parametrize("start_stage", ["prompts", "delivery"])
async def test_an_untouched_start_stores_the_summary_under_the_orders_ref(
    authed_app, client, tmp_path, start_stage,
):
    """Start agrees with the preview: the form's spelling of the vendor prompt
    is stored as the order spells it, so the run keeps (or recomputes) the
    summary under its own step and result, not as a new prompt next to it."""
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id = await _seeded(factory, root)

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": FORM_SEEDED, "start_stage": start_stage,
    })
    assert resp.status_code == 201, resp.text
    run_id = uuid.UUID(resp.json()["id"])
    async with factory() as session:
        run = await session.get(Task, run_id)
        assert run.options["prompts"] == [
            {"source": "system", "id": "summary"}, {"source": "user", "id": MEMO},
        ]
        recording = await session.get(Recording, rec_id)
        entries = [(e["source"], e["id"]) for e in recording.prompt_results]
    assert "finalize:user:" + VENDOR not in await _steps(factory, run_id)
    if start_stage == "delivery":
        assert entries == [("system", "summary"), ("user", MEMO)]
        assert (root / "summary/final.md").read_text(encoding="utf-8") == "# summary"
    else:
        # Recomputed: no entry is left over under the row's own ref.
        assert ("user", VENDOR) not in entries


# --- the preview answers what a start would refuse ---------------------------


@pytest.mark.asyncio
async def test_preview_of_an_archived_recording_says_archived(authed_app, client, tmp_path):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art", archived_at=utcnow())

    assert (await _preview(client, rec_id, FORM_SEEDED))["error"] == "archived"


@pytest.mark.asyncio
async def test_preview_without_media_offers_the_stages_that_work_from_the_text(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id = await _seeded(factory, root)
    for name in ("video.mkv", "audio.original.m4a"):
        (root / "media" / name).unlink()

    async def shown(options):
        got = await _preview(client, rec_id, options)
        stages = [stage["stage"] for stage in got["stages"] if stage["selectable"]]
        return got["error"], got["media_gone"], stages

    assert await shown(FORM_SEEDED) == (
        None, True, ["speaker_matching", "clean_text", "prompts", "delivery"],
    )
    assert await shown({**FORM_SEEDED, "prompts": []}) == (
        None, True, ["speaker_matching", "clean_text", "prompts"],
    )
    assert await shown({**FORM_SEEDED, "language": "de"}) == ("needs_media", True, [])

    (root / "outputs/transcript.json").unlink()
    assert await shown(FORM_SEEDED) == ("no_media", True, [])


@pytest.mark.asyncio
async def test_unknown_prompt_is_a_code_in_the_preview_and_the_start(authed_app, client, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id = await _seeded(factory, root)
    options = {**FORM_SEEDED, "prompts": [
        {"source": "user", "id": VENDOR}, {"source": "user", "id": GHOST_PROMPT},
    ]}

    assert (await _preview(client, rec_id, options))["error"] == "unknown_prompt"
    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": options, "start_stage": "prompts",
    })
    assert resp.status_code == 422
    assert resp.json() == {"detail": "unknown_prompt"}
    assert _versions(root) == []


@pytest.mark.asyncio
async def test_a_destination_the_start_refuses_is_refused_by_the_preview(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id = await _seeded(factory, root)
    options = {**FORM_SEEDED, "delivery": [{"deliver_to": GHOST_TARGET}]}

    await _refused_with_a_code(
        client, rec_id, options, "delivery",
        text=f"Unknown delivery target: {GHOST_TARGET}", code="unknown_destination",
    )
    assert _versions(root) == []


async def _refused_with_a_code(client, rec_id, options, stage, *, text, code) -> None:
    """The start and the preview refuse with the same English sentence and the
    code the dialog translates (vts-i9ao)."""
    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": options, "start_stage": stage,
    })
    assert resp.status_code == 422
    assert resp.json() == {"detail": text, "code": code}
    preview = await _preview(client, rec_id, options)
    assert (preview["error"], preview["error_code"]) == (text, code)


@pytest.mark.asyncio
async def test_a_destination_whose_adapter_is_not_loaded_is_refused_with_a_code(
    authed_app, client, monkeypatch, tmp_path,
):
    import vts.delivery.registry as registry

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id = await _seeded(factory, root)
    target = await _destination(factory, monkeypatch)

    def _gone(name):
        raise registry.UnknownAdapter(name)

    monkeypatch.setattr(registry, "get_adapter", _gone)
    await _refused_with_a_code(
        client, rec_id, {**FORM_SEEDED, "delivery": [{"deliver_to": target}]}, "delivery",
        text="Delivery target 'out' uses adapter 'rec', which is not available right now",
        code="destination_unavailable",
    )
    assert _versions(root) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change,text,code", [
    ({"transcript": False}, "prompts require transcript", "prompts_need_transcript"),
    ({"transcript": False, "prompts": []}, "diarize requires transcript", "speakers_need_transcript"),
    ({"diarize": False, "speaker_no_manual_stop": True},
     "speaker_no_manual_stop requires diarize", "no_stop_needs_speakers"),
])
async def test_a_broken_setting_dependency_is_refused_with_a_code(
    authed_app, client, tmp_path, change, text, code,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id = await _seeded(factory, root)
    await _refused_with_a_code(
        client, rec_id, {**FORM_SEEDED, **change}, "download", text=text, code=code)
    assert _versions(root) == []


@pytest.mark.asyncio
async def test_a_delivery_of_an_unselected_prompt_is_refused_with_a_code(
    authed_app, client, monkeypatch, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id = await _seeded(factory, root)
    target = await _destination(factory, monkeypatch)
    for prompts, variant, text in (
        ([], "summary", "delivery variant 'summary' requires prompts"),
        (FORM_SEEDED["prompts"], f"user:{GHOST_PROMPT}",
         f"delivery variant 'user:{GHOST_PROMPT}' needs that prompt selected"),
    ):
        await _refused_with_a_code(client, rec_id, {
            **FORM_SEEDED, "prompts": prompts,
            "delivery": [{"deliver_to": target, "variant": variant}],
        }, "download", text=text, code="delivery_needs_prompt")
    assert _versions(root) == []


@pytest.mark.asyncio
async def test_preview_with_a_lock_token_and_no_unfinished_run_says_not_editable(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art")

    body = await _preview(client, rec_id, FORM_SEEDED, lock_token=str(uuid.uuid4()))
    assert body["error"] == "not_editable"


async def _queued_rerun(factory, rec_id) -> uuid.UUID:
    """An unfinished run of the seeded recording, queued, with the recording's
    order as its own options."""
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        run = await Repo(session).create_task_for_recording(
            recording, {**(recording.options or {}), "start_stage": "prompts"}, user_id=USER_ID,
        )
        run.status = TaskStatus.queued
        await session.commit()
        return run.id


@pytest.mark.asyncio
async def test_preview_of_an_unfinished_run_without_its_lock_says_lock_required(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art")
    await _queued_rerun(factory, rec_id)

    body = await _preview(client, rec_id, FORM_SEEDED)
    assert body == {**UNTOUCHED, "error": "lock_required"}


@pytest.mark.asyncio
async def test_preview_of_an_unfinished_run_with_a_stale_token_says_lock_lost(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art")
    run_id = await _queued_rerun(factory, rec_id)
    held = (await client.post(f"/api/tasks/{run_id}/edit-lock")).json()

    stale = await _preview(client, rec_id, FORM_SEEDED, lock_token=str(uuid.uuid4()))
    assert stale["error"] == "lock_lost"
    mine = await _preview(client, rec_id, FORM_SEEDED, lock_token=held["token"])
    assert mine == UNTOUCHED


@pytest.mark.asyncio
async def test_preview_of_a_run_being_deleted_says_being_deleted(authed_app, client, tmp_path):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art")
    run_id = await _queued_rerun(factory, rec_id)
    held = (await client.post(f"/api/tasks/{run_id}/edit-lock")).json()
    async with factory() as session:
        run = (await session.scalars(select(Task).where(Task.id == run_id))).one()
        run.options = {**run.options, "delete_requested": True}
        await session.commit()

    body = await _preview(client, rec_id, FORM_SEEDED, lock_token=held["token"])
    assert body["error"] == "being_deleted"


# --- Ruling Q: a prompt deleted from the library keeps its result ------------

GHOST_RESULT = f"summary/results/user__{GHOST_PROMPT}.md"


async def _with_a_deleted_prompts_result(factory, root: Path) -> uuid.UUID:
    """The seeded recording, whose order and results also name a prompt the
    user has deleted since (its row is gone, its result is not)."""
    rec_id = await _seeded(factory, root)
    (root / GHOST_RESULT).write_text("ghost result", encoding="utf-8")
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.options = {
            **BASE_OPTIONS,
            "prompts": [*BASE_OPTIONS["prompts"], {"source": "user", "id": GHOST_PROMPT}],
        }
        recording.prompt_results = [
            *recording.prompt_results,
            {"source": "user", "id": GHOST_PROMPT, "name": "Ghost",
             "path": str(root / GHOST_RESULT), "status": "completed"},
        ]
        await session.commit()
    return rec_id


async def _assert_ghost_kept(factory, root: Path, rec_id) -> None:
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        entries = [(e["source"], e["id"], e.get("path")) for e in recording.prompt_results]
    assert ("user", GHOST_PROMPT, str(root / GHOST_RESULT)) in entries
    assert (root / GHOST_RESULT).read_text(encoding="utf-8") == "ghost result"
    # Not moved into a version: every version that lists files moved in
    # leaves it out (a version may still hold a copy, which a restore needs).
    for version in _versions(root):
        manifest = json.loads((version / "manifest.json").read_text(encoding="utf-8"))
        assert GHOST_RESULT not in (manifest.get("moved_in") or []), version.name


@pytest.mark.asyncio
@pytest.mark.parametrize("start_stage", ["delivery", "prompts", "transcription"])
async def test_a_deleted_prompts_result_outlives_a_new_run(
    authed_app, client, tmp_path, start_stage,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id = await _with_a_deleted_prompts_result(factory, root)

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": FORM_SEEDED, "start_stage": start_stage,
    })
    assert resp.status_code == 201, resp.text
    await _assert_ghost_kept(factory, root, rec_id)
    if start_stage == "transcription":
        # The other results did go: the run computes them again.
        assert not (root / f"summary/results/user__{MEMO}.md").exists()


@pytest.mark.asyncio
async def test_a_deleted_prompts_result_outlives_an_edit_in_place(
    authed_app, client, redis, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id = await _with_a_deleted_prompts_result(factory, root)
    started = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": FORM_SEEDED, "start_stage": "prompts",
    })
    assert started.status_code == 201, started.text
    run_id = started.json()["id"]
    held = (await client.post(f"/api/tasks/{run_id}/edit-lock")).json()

    edited = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": FORM_SEEDED, "start_stage": "transcription", "lock_token": held["token"],
    })
    assert edited.status_code == 200, edited.text
    await _assert_ghost_kept(factory, root, rec_id)
    assert not (root / f"summary/results/user__{MEMO}.md").exists()


@pytest.mark.asyncio
async def test_a_deleted_prompts_result_outlives_a_failed_rerun_and_its_retry(
    authed_app, client, redis, tmp_path,
):
    """The run fails (its partial results are parked, the base comes back)
    and is retried (the partial results come back): the deleted prompt's
    result is in the parked version as a copy, and on the recording through
    both restores."""
    from vts.services.reprocess import on_rerun_failed

    _app, factory = authed_app
    root = tmp_path / "art"
    rec_id = await _with_a_deleted_prompts_result(factory, root)
    started = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": FORM_SEEDED, "start_stage": "transcription",
    })
    assert started.status_code == 201, started.text
    run_id = uuid.UUID(started.json()["id"])

    async with factory() as session:
        run = await session.get(Task, run_id)
        run.status = TaskStatus.failed
        await session.commit()
    async with factory() as session:
        await on_rerun_failed(session, await session.get(Task, run_id))
    async with factory() as session:
        partial = (await session.get(Task, run_id)).options["partial_version"]
    manifest = json.loads((root / "versions" / partial / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["reason"] == f"partial-{run_id}"
    assert GHOST_RESULT in manifest["files"]
    assert (root / "versions" / partial / GHOST_RESULT).read_text(encoding="utf-8") == "ghost result"
    await _assert_ghost_kept(factory, root, rec_id)

    resumed = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["results"] == {str(run_id): "queued"}
    async with factory() as session:
        run = await session.get(Task, run_id)
        assert run.status == TaskStatus.queued
        assert "partial_version" not in run.options
    await _assert_ghost_kept(factory, root, rec_id)


# --- MCP judges and stores the settings as the web app does (vts-jfc6) -----------

VENDOR_ORDER = {
    **BASE_OPTIONS,
    "prompts": [{"source": "user", "id": VENDOR}, {"source": "user", "id": MEMO}],
}


@pytest.fixture
def mcp(authed_app, monkeypatch):
    """Calls an MCP tool against the same database the web client uses."""
    from types import SimpleNamespace

    from fastmcp import Client

    import vts.mcp.tools_registry.apps as apps_mod
    import vts.mcp.tools_registry.recordings as rec_mod
    import vts.services.redis_client as redis_client
    from tests.mcp.test_reprocess_recording import _FakeRedis
    from vts.core.config import Settings
    from vts.mcp.server import build_mcp_server

    _app, factory = authed_app

    async def _auth(_session):
        return SimpleNamespace(id=str(USER_ID), username="owner"), Settings()

    for mod in (apps_mod, rec_mod):
        monkeypatch.setattr(mod, "mcp_authenticate", _auth)
        monkeypatch.setattr(mod, "get_db_session_factory", lambda: factory)
    monkeypatch.setattr(redis_client, "make_redis", lambda _url: _FakeRedis())
    server = Client(build_mcp_server())

    async def call(tool: str, **args) -> dict:
        async with server:
            return (await server.call_tool(tool, args)).structured_content

    return call


async def _destination(factory, monkeypatch) -> str:
    import vts.delivery.registry as registry

    monkeypatch.setattr(registry, "get_adapter", lambda name: object())
    async with factory() as session:
        repo = Repo(session)
        cred = await repo.create_delivery_credential(
            USER_ID, name="conn", adapter="rec", config={}, secrets_enc=b"",
        )
        target = await repo.create_delivery_target(
            USER_ID, name="out", adapter="rec", credential_id=cred.id, config={},
        )
        await session.commit()
        return str(target.id)


@pytest.mark.asyncio
async def test_mcp_summary_ref_over_a_vendor_row_order_is_no_change(
    authed_app, mcp, tmp_path,
):
    """The web form stored the summary under its row; list_prompts offers it
    as system:summary. Naming it so changes nothing, and the run keeps the
    order's spelling, which its result is stored under."""
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art", options=VENDOR_ORDER)
    refs = {"prompts": ["system:summary", f"user:{MEMO}"]}

    dry = await mcp("reprocess_recording", recording_id=str(rec_id), options=refs, dry_run=True)
    assert dry["first_changed"] is None
    assert dry["error"] == "nothing_changed: pass start_stage to recompute unchanged settings"

    started = await mcp(
        "reprocess_recording", recording_id=str(rec_id), options=refs, start_stage="prompts",
    )
    async with factory() as session:
        run = await session.get(Task, uuid.UUID(started["task_id"]))
    assert run.options["prompts"] == [
        {"source": "user", "id": VENDOR}, {"source": "user", "id": MEMO},
    ]


@pytest.mark.asyncio
async def test_the_summary_view_preselects_a_summary_stored_under_its_row(
    authed_app, mcp, tmp_path,
):
    """Its boxes carry list_prompts' refs, where the summary is system:summary."""
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art", options=VENDOR_ORDER)

    shown = await mcp("show_summary", recording_id=str(rec_id))

    assert shown["regenerate"]["current"] == ["system:summary", f"user:{MEMO}"]


@pytest.mark.asyncio
async def test_mcp_delivery_without_a_variant_keeps_the_orders(
    authed_app, mcp, tmp_path, monkeypatch,
):
    _app, factory = authed_app
    target = await _destination(factory, monkeypatch)
    rec_id = await _seeded(factory, tmp_path / "art", options={
        **BASE_OPTIONS, "delivery": [{"deliver_to": target, "variant": "redacted"}],
    })
    given = {"delivery": [{"deliver_to": target}]}

    dry = await mcp("reprocess_recording", recording_id=str(rec_id), options=given, dry_run=True)
    assert dry["first_changed"] is None

    started = await mcp(
        "reprocess_recording", recording_id=str(rec_id), options=given, start_stage="delivery",
    )
    async with factory() as session:
        run = await session.get(Task, uuid.UUID(started["task_id"]))
    assert run.options["delivery"] == [{"deliver_to": target, "variant": "redacted"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(("mcp_options", "web_options", "first"), [
    ({}, VENDOR_ORDER, None),
    ({"prompts": ["system:summary"]},
     {**VENDOR_ORDER, "prompts": [{"source": "system", "id": "summary"}]}, "prompts"),
    ({"diarize": False}, {**VENDOR_ORDER, "diarize": False}, "diarization"),
    ({"delivery": [{"deliver_to": GHOST_TARGET}]},
     {**VENDOR_ORDER, "delivery": [{"deliver_to": GHOST_TARGET}]}, None),
])
async def test_mcp_dry_run_shows_what_the_web_preview_shows(
    authed_app, client, mcp, tmp_path, mcp_options, web_options, first,
):
    _app, factory = authed_app
    rec_id = await _seeded(factory, tmp_path / "art", options=VENDOR_ORDER)

    web = await _preview(client, rec_id, web_options)
    dry = await mcp(
        "reprocess_recording", recording_id=str(rec_id), options=mcp_options,
        start_stage="download", dry_run=True,
    )

    assert dry["first_changed"] == web["first_changed"] == first
    assert dry["stages"] == web["stages"]
    assert dry["error"] == web["error"]
