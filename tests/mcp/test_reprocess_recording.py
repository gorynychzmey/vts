"""reprocess_recording: a new run of a finished recording over MCP (vts-6ybt).

Against the real database and the real start: the tool's work is the state
change (a run, a version, cleared files), so a fake would test the fake. The
seeded recording is the one tests/test_reprocess_start.py uses.
"""
from __future__ import annotations

import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import pytest
from fastmcp import Client
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests._db import ensure_pgvector, make_test_engine
from tests.test_reprocess_start import BASE_OPTIONS, MEMO, NOTE, OTHER_USER_ID, USER_ID, _seed
from vts.core.config import Settings
from vts.db.base import Base
from vts.db.models import Recording, Step, Task, TaskStatus


@dataclass
class _User:
    id: str = str(USER_ID)
    username: str = "owner"


class _FakeRedis:
    async def publish(self, *_a, **_k):
        return 0

    async def aclose(self):
        pass


@pytest.fixture
async def factory():
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
def client(factory, monkeypatch):
    import vts.mcp.tools_registry.apps as apps_mod
    import vts.mcp.tools_registry.recordings as rec_mod
    import vts.services.redis_client as redis_client
    from vts.mcp.server import build_mcp_server

    async def _auth(_session):
        return _User(), Settings()

    for mod in (apps_mod, rec_mod):
        monkeypatch.setattr(mod, "mcp_authenticate", _auth)
        monkeypatch.setattr(mod, "get_db_session_factory", lambda: factory)
    monkeypatch.setattr(redis_client, "make_redis", lambda _url: _FakeRedis())
    return Client(build_mcp_server())


async def _runs(factory, recording_id) -> list[Task]:
    async with factory() as s:
        return list((await s.scalars(
            select(Task).where(Task.recording_id == recording_id).order_by(Task.created_at)
        )).all())


async def _call(client, args, *, raise_on_error=True):
    async with client:
        return await client.call_tool("reprocess_recording", args, raise_on_error=raise_on_error)


# --- the tool list -----------------------------------------------------------


async def test_regenerate_summary_is_gone():
    from vts.mcp.server import build_mcp_server

    async with Client(build_mcp_server()) as client:
        names = {t.name for t in await client.list_tools()}
    assert "regenerate_summary" not in names
    assert "reprocess_recording" in names


async def test_reprocess_recording_is_annotated_as_a_non_destructive_open_world_write():
    from vts.mcp.server import build_mcp_server

    async with Client(build_mcp_server()) as client:
        tool = {t.name: t for t in await client.list_tools()}["reprocess_recording"]
    ann = tool.annotations
    assert (ann.readOnlyHint, ann.destructiveHint, ann.idempotentHint, ann.openWorldHint) == (
        False, False, False, True,
    )


# --- starting ----------------------------------------------------------------


async def test_reprocess_tool_defaults_start_to_first_change(factory, client, tmp_path):
    _first, rec_id = await _seed(factory, tmp_path / "art")

    result = await _call(client, {"recording_id": str(rec_id), "options": {"diarize": False}})

    data = result.structured_content
    assert set(data) == {"task_id", "start_stage", "status", "dropped_delivery"}
    assert data["dropped_delivery"] == []
    assert data["start_stage"] == "diarization"
    assert data["status"] == "queued"
    runs = await _runs(factory, rec_id)
    assert len(runs) == 2
    new = runs[-1]
    assert str(new.id) == data["task_id"]
    assert new.options["start_stage"] == "diarization"
    assert new.options["diarize"] is False
    # Everything else is the recording's own order.
    assert new.options["prompts"] == [
        {"source": "system", "id": "summary"}, {"source": "user", "id": MEMO},
    ]
    assert new.options["resend"] is True
    async with factory() as s:
        assert (await s.get(Recording, rec_id)).source_task_id == new.id


async def test_reprocess_tool_nothing_changed_needs_start_stage(factory, client, tmp_path):
    _first, rec_id = await _seed(factory, tmp_path / "art")

    result = await _call(client, {"recording_id": str(rec_id)}, raise_on_error=False)

    assert result.is_error
    assert result.content[0].text.endswith(
        "nothing_changed: pass start_stage to recompute unchanged settings"
    )
    assert len(await _runs(factory, rec_id)) == 1

    # With a start_stage the unchanged settings are recomputed from there.
    result = await _call(client, {"recording_id": str(rec_id), "start_stage": "prompts"})
    assert result.structured_content["start_stage"] == "prompts"


async def test_reprocess_tool_takes_prompt_refs_as_strings(factory, client, tmp_path):
    """The summary view's call: start at prompts, with the chosen set."""
    _first, rec_id = await _seed(factory, tmp_path / "art")

    result = await _call(client, {
        "recording_id": str(rec_id), "start_stage": "prompts",
        "options": {"prompts": ["system:summary", f"user:{NOTE}"]},
    })

    new = (await _runs(factory, rec_id))[-1]
    assert str(new.id) == result.structured_content["task_id"]
    assert new.options["prompts"] == [
        {"source": "system", "id": "summary"}, {"source": "user", "id": NOTE},
    ]
    assert new.options["start_stage"] == "prompts"


async def test_reprocess_tool_dry_run_creates_nothing(factory, client, tmp_path):
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    async with factory() as s:
        steps_before = await s.scalar(select(func.count()).select_from(Step))
    transcript = (root / "outputs/transcript.json").read_bytes()

    result = await _call(client, {
        "recording_id": str(rec_id), "options": {"diarize": False}, "dry_run": True,
    })

    assert result.structured_content == {
        "first_changed": "diarization",
        "stages": [
            {"stage": "download", "selectable": True},
            {"stage": "transcription", "selectable": True},
            {"stage": "diarization", "selectable": True},
            {"stage": "speaker_matching", "selectable": False},
            {"stage": "clean_text", "selectable": False},
            {"stage": "prompts", "selectable": False},
            {"stage": "delivery", "selectable": False},
        ],
        "error": None,
        "would_start": "diarization",
        "dropped_delivery": [],
    }
    assert len(await _runs(factory, rec_id)) == 1
    async with factory() as s:
        assert await s.scalar(select(func.count()).select_from(Step)) == steps_before
        assert (await s.get(Recording, rec_id)).source_task_id == _first
    assert not (root / "versions").exists()
    assert (root / "outputs/transcript.json").read_bytes() == transcript


async def test_reprocess_tool_dry_run_refuses_what_a_start_refuses(factory, client, tmp_path):
    _first, rec_id = await _seed(factory, tmp_path / "art")
    changed = {"recording_id": str(rec_id), "options": {"diarize": False}, "start_stage": "prompts"}

    dry = (await _call(client, {**changed, "dry_run": True})).structured_content
    assert dry["would_start"] is None
    assert dry["error"].startswith("stage_after_change")
    assert dry["first_changed"] == "diarization"

    real = await _call(client, changed, raise_on_error=False)
    assert real.is_error and "stage_after_change" in real.content[0].text

    unknown = await _call(client, {
        "recording_id": str(rec_id), "start_stage": "prompts", "dry_run": True,
        "options": {"prompts": ["user:6f1d2c3b-0000-4000-8000-0000000000ff"]},
    })
    assert unknown.structured_content["would_start"] is None
    assert unknown.structured_content["error"]
    assert len(await _runs(factory, rec_id)) == 1


async def test_reprocess_tool_works_without_a_source_task(factory, client, tmp_path):
    first, rec_id = await _seed(factory, tmp_path / "art")
    async with factory() as s:
        recording = await s.get(Recording, rec_id)
        recording.source_task_id = None
        await s.flush()
        await s.delete(await s.get(Task, first))
        await s.commit()
    assert await _runs(factory, rec_id) == []

    result = await _call(client, {
        "recording_id": str(rec_id), "options": {"prompts": ["system:summary"]},
    })

    assert result.structured_content["start_stage"] == "prompts"
    assert len(await _runs(factory, rec_id)) == 1


# --- refusals ----------------------------------------------------------------


async def test_reprocess_tool_refuses_run_in_progress_naming_the_run(factory, client, tmp_path):
    _first, rec_id = await _seed(factory, tmp_path / "art")
    started = await _call(client, {"recording_id": str(rec_id), "start_stage": "prompts"})
    run_id = started.structured_content["task_id"]

    again = await _call(
        client, {"recording_id": str(rec_id), "start_stage": "prompts"}, raise_on_error=False,
    )

    assert again.is_error
    text = again.content[0].text
    assert "run_in_progress" in text and run_id in text and "wait_for_task" in text
    assert len(await _runs(factory, rec_id)) == 2


@pytest.mark.parametrize(("status", "says"), [
    ("failed", "retry it or cancel it in the VTS web app, then try again."),
    ("paused", "resume it or cancel it in the VTS web app, then try again."),
    ("awaiting_input", "name its voices, resume it or cancel it in the VTS web app, then try again."),
])
async def test_a_stopped_run_is_not_worth_waiting_for(factory, client, tmp_path, status, says):
    """wait_for_task answers at once (failed) or never (paused): the refusal
    must send the user to the web app, not the agent into a loop."""
    _first, rec_id = await _seed(factory, tmp_path / "art")
    started = await _call(client, {"recording_id": str(rec_id), "start_stage": "prompts"})
    run_id = started.structured_content["task_id"]
    async with factory() as s:
        (await s.get(Task, uuid.UUID(run_id))).status = TaskStatus(status)
        await s.commit()
    want = (
        f"run_in_progress: run {run_id} of this recording is {status} and does not "
        f"continue by itself; {says}"
    )

    args = {"recording_id": str(rec_id), "start_stage": "prompts"}
    real = await _call(client, args, raise_on_error=False)
    assert real.is_error and real.content[0].text.endswith(want)
    assert "wait_for_task" not in real.content[0].text
    dry = (await _call(client, {**args, "dry_run": True})).structured_content
    assert dry["error"] == want
    assert (await _regenerate(client, rec_id))["reason"] == f"run_{status}"


@pytest.mark.parametrize("what", ["archived", "no_media"])
async def test_reprocess_tool_refuses_archived_and_mediumless(factory, client, tmp_path, what):
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    if what == "archived":
        async with factory() as s:
            (await s.get(Recording, rec_id)).archived_at = datetime.now(timezone.utc)
            await s.commit()
    else:
        shutil.rmtree(root / "media")
        (root / "outputs/transcript.json").unlink()

    for dry_run in (False, True):
        result = await _call(client, {
            "recording_id": str(rec_id), "start_stage": "prompts", "dry_run": dry_run,
        }, raise_on_error=False)
        if dry_run:
            assert not result.is_error
            assert result.structured_content["would_start"] is None
            assert result.structured_content["error"].startswith(what)
        else:
            assert result.is_error and what in result.content[0].text
    assert len(await _runs(factory, rec_id)) == 1


async def test_without_media_the_tool_starts_from_the_text_only(factory, client, tmp_path):
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    shutil.rmtree(root / "media")

    for args in ({"start_stage": "transcription"}, {"options": {"language": "de"}}):
        dry = (await _call(client, {
            "recording_id": str(rec_id), "dry_run": True, **args,
        })).structured_content
        assert dry["would_start"] is None and dry["error"].startswith("needs_media: ")
        real = await _call(client, {"recording_id": str(rec_id), **args}, raise_on_error=False)
        assert real.is_error and "needs_media: " in real.content[0].text
    started = await _call(client, {"recording_id": str(rec_id), "start_stage": "prompts"})
    assert started.structured_content["start_stage"] == "prompts"


async def test_reprocess_tool_refuses_a_foreign_recording(factory, client, tmp_path):
    _theirs, their_rec = await _seed(factory, tmp_path / "theirs", user_id=OTHER_USER_ID)

    for target in (their_rec, uuid.uuid4()):
        for dry_run in (False, True):
            result = await _call(client, {
                "recording_id": str(target), "start_stage": "prompts", "dry_run": dry_run,
            }, raise_on_error=False)
            assert result.is_error
            assert result.content[0].text.endswith("Recording not found"), result.content[0].text
    assert await _runs(factory, their_rec) != []
    assert len(await _runs(factory, their_rec)) == 1


@pytest.mark.parametrize("what", ["archived", "no_media"])
async def test_the_recordings_state_is_judged_before_nothing_changed(factory, client, tmp_path, what):
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    if what == "archived":
        async with factory() as s:
            (await s.get(Recording, rec_id)).archived_at = datetime.now(timezone.utc)
            await s.commit()
    else:
        shutil.rmtree(root / "media")
        (root / "outputs/transcript.json").unlink()

    real = await _call(client, {"recording_id": str(rec_id)}, raise_on_error=False)
    assert real.is_error and what in real.content[0].text
    assert "nothing_changed" not in real.content[0].text
    dry = (await _call(client, {"recording_id": str(rec_id), "dry_run": True})).structured_content
    assert dry["would_start"] is None and dry["error"].startswith(what)


async def test_a_lost_race_names_the_run_that_won(factory, client, tmp_path, monkeypatch):
    """The pre-check sees no unfinished run, then the index refuses the insert."""
    _first, rec_id = await _seed(factory, tmp_path / "art")
    started = await _call(client, {"recording_id": str(rec_id), "start_stage": "prompts"})
    winner = started.structured_content["task_id"]

    from vts.db.repo import Repo

    real = Repo.unfinished_run_for_recording
    calls = []

    async def blind_once(self, user_id, recording_id):
        calls.append(1)
        return None if len(calls) == 1 else await real(self, user_id, recording_id)

    monkeypatch.setattr(Repo, "unfinished_run_for_recording", blind_once)
    result = await _call(client, {"recording_id": str(rec_id), "start_stage": "prompts"},
                         raise_on_error=False)

    assert result.is_error and len(calls) == 2
    assert result.content[0].text.endswith(
        f"run_in_progress: run {winner} of this recording is still unfinished; call wait_for_task "
        f"with task_id={winner} and retry once it has finished."
    )
    assert len(await _runs(factory, rec_id)) == 2


async def test_language_null_clears_the_language(factory, client, tmp_path):
    _first, rec_id = await _seed(factory, tmp_path / "art")
    async with factory() as s:
        (await s.get(Recording, rec_id)).options = {**BASE_OPTIONS, "language": "en"}
        await s.commit()

    # Not given: the recording's own language stays, nothing changed.
    kept = await _call(client, {"recording_id": str(rec_id), "dry_run": True})
    assert kept.structured_content["first_changed"] is None

    result = await _call(client, {"recording_id": str(rec_id), "options": {"language": None}})

    assert result.structured_content["start_stage"] == "transcription"
    new = (await _runs(factory, rec_id))[-1]
    assert new.options["language"] is None


async def test_resend_false_reaches_the_run(factory, client, tmp_path):
    _first, rec_id = await _seed(factory, tmp_path / "art")
    await _call(client, {"recording_id": str(rec_id), "start_stage": "prompts", "resend": False})
    assert (await _runs(factory, rec_id))[-1].options["resend"] is False


async def test_unknown_prompt_is_refused_with_its_name(factory, client, tmp_path):
    _first, rec_id = await _seed(factory, tmp_path / "art")
    ghost = "6f1d2c3b-0000-4000-8000-0000000000ff"
    args = {"recording_id": str(rec_id), "start_stage": "prompts",
            "options": {"prompts": [f"user:{ghost}"]}}

    dry = (await _call(client, {**args, "dry_run": True})).structured_content
    assert dry["would_start"] is None
    assert dry["error"] == f"unknown prompt: user:{ghost}"

    real = await _call(client, args, raise_on_error=False)
    assert real.is_error and real.content[0].text.endswith(f"unknown prompt: user:{ghost}")
    assert len(await _runs(factory, rec_id)) == 1


# --- delivery ----------------------------------------------------------------


@pytest.fixture
def adapters(monkeypatch):
    import vts.delivery.registry as registry

    monkeypatch.setattr(registry, "get_adapter", lambda name: object())


async def _target(factory) -> uuid.UUID:
    from vts.db.repo import Repo

    async with factory() as s:
        repo = Repo(s)
        cred = await repo.create_delivery_credential(
            USER_ID, name=f"conn-{uuid.uuid4().hex[:6]}", adapter="rec", config={}, secrets_enc=b"",
        )
        t = await repo.create_delivery_target(
            USER_ID, name=f"out-{uuid.uuid4().hex[:6]}", adapter="rec", credential_id=cred.id, config={},
        )
        await s.commit()
        return t.id


async def test_delivery_overlay_is_validated_and_stored_without_empty_keys(
    factory, client, tmp_path, adapters,
):
    _first, rec_id = await _seed(factory, tmp_path / "art")
    target = await _target(factory)

    result = await _call(client, {
        "recording_id": str(rec_id),
        "options": {"delivery": [{"deliver_to": str(target)}]},
    })

    assert result.structured_content["start_stage"] == "delivery"
    new = (await _runs(factory, rec_id))[-1]
    assert new.options["delivery"] == [{"deliver_to": str(target)}]


async def test_delivery_to_an_unknown_target_is_refused(factory, client, tmp_path, adapters):
    _first, rec_id = await _seed(factory, tmp_path / "art")
    ghost = uuid.uuid4()
    args = {"recording_id": str(rec_id), "options": {"delivery": [{"deliver_to": str(ghost)}]}}

    real = await _call(client, args, raise_on_error=False)
    assert real.is_error and real.content[0].text.endswith(f"Unknown delivery target: {ghost}")
    dry = (await _call(client, {**args, "dry_run": True})).structured_content
    assert dry["would_start"] is None and dry["error"] == f"Unknown delivery target: {ghost}"
    assert len(await _runs(factory, rec_id)) == 1


async def _delete_target(factory, target) -> None:
    from vts.db.repo import Repo

    async with factory() as s:
        await Repo(s).delete_delivery_target(USER_ID, target)
        await s.commit()


async def _inherit(factory, rec_id, *targets) -> None:
    async with factory() as s:
        (await s.get(Recording, rec_id)).options = {
            **BASE_OPTIONS, "delivery": [{"deliver_to": str(t), "variant": None} for t in targets],
        }
        await s.commit()


async def test_an_inherited_dead_target_is_dropped_and_named(factory, client, tmp_path, adapters):
    _first, rec_id = await _seed(factory, tmp_path / "art")
    alive, dead = await _target(factory), await _target(factory)
    await _inherit(factory, rec_id, alive, dead)
    await _delete_target(factory, dead)

    # The view's call: from prompts, nothing else given. Dropping is no change.
    dry = (await _call(client, {
        "recording_id": str(rec_id), "start_stage": "prompts", "dry_run": True,
    })).structured_content
    assert dry["would_start"] == "prompts" and dry["error"] is None
    assert dry["first_changed"] is None
    assert dry["dropped_delivery"] == [str(dead)]

    result = await _call(client, {"recording_id": str(rec_id), "start_stage": "prompts"})

    assert result.structured_content["dropped_delivery"] == [str(dead)]
    new = (await _runs(factory, rec_id))[-1]
    assert new.options["delivery"] == [{"deliver_to": str(alive)}]
    assert new.options["start_stage"] == "prompts"
    # Nothing else changed, so without a stage there is still nothing to do.
    async with factory() as s:
        for run in await _runs(factory, rec_id):
            (await s.get(Task, run.id)).status = TaskStatus.completed
        await s.commit()
    again = await _call(client, {"recording_id": str(rec_id)}, raise_on_error=False)
    assert again.is_error and "nothing_changed" in again.content[0].text


async def test_an_inherited_target_with_an_unloaded_adapter_is_kept(factory, client, tmp_path):
    """No adapters fixture: the adapter is not loaded. That is temporary, so the
    target stays in the order and its delivery parks in waiting_adapter."""
    _first, rec_id = await _seed(factory, tmp_path / "art")
    parked, dead = await _target(factory), await _target(factory)
    await _inherit(factory, rec_id, parked, dead)
    await _delete_target(factory, dead)

    result = await _call(client, {"recording_id": str(rec_id), "start_stage": "prompts"})

    assert result.structured_content["dropped_delivery"] == [str(dead)]
    assert (await _runs(factory, rec_id))[-1].options["delivery"] == [{"deliver_to": str(parked)}]


async def test_a_given_dead_target_is_refused_even_when_others_are_inherited(
    factory, client, tmp_path, adapters,
):
    _first, rec_id = await _seed(factory, tmp_path / "art")
    alive, dead = await _target(factory), await _target(factory)
    await _inherit(factory, rec_id, alive)
    await _delete_target(factory, dead)

    result = await _call(client, {
        "recording_id": str(rec_id), "start_stage": "prompts",
        "options": {"delivery": [{"deliver_to": str(dead)}]},
    }, raise_on_error=False)

    assert result.is_error and result.content[0].text.endswith(f"Unknown delivery target: {dead}")
    assert len(await _runs(factory, rec_id)) == 1


# --- the summary view's regenerate block ------------------------------------


async def _regenerate(client, rec_id) -> dict:
    async with client:
        result = await client.call_tool("show_summary", {"recording_id": str(rec_id)})
    return result.structured_content["regenerate"]


async def test_summary_view_regenerate_state_from_recording(factory, client, tmp_path):
    root = tmp_path / "art"
    first, rec_id = await _seed(factory, root)

    # Finished, with media: offered, the recording's own prompts preselected.
    state = await _regenerate(client, rec_id)
    assert state == {
        "available": True, "reason": None,
        "current": ["system:summary", f"user:{MEMO}"], "poll_sec": 5,
    }

    # Its first run gone: still offered, the view never needed that run.
    async with factory() as s:
        recording = await s.get(Recording, rec_id)
        recording.source_task_id = None
        await s.flush()
        await s.delete(await s.get(Task, first))
        await s.commit()
    assert (await _regenerate(client, rec_id))["available"] is True

    # An old order naming a deleted delivery target does not block it either.
    await _inherit(factory, rec_id, uuid.uuid4())
    assert (await _regenerate(client, rec_id))["available"] is True

    # An unfinished run.
    await _call(client, {"recording_id": str(rec_id), "start_stage": "prompts"})
    state = await _regenerate(client, rec_id)
    assert (state["available"], state["reason"]) == (False, "run_in_progress")

    # The run finished, then the media went away.
    async with factory() as s:
        for run in await _runs(factory, rec_id):
            (await s.get(Task, run.id)).status = TaskStatus.completed
        await s.commit()
    shutil.rmtree(root / "media")
    # The saved text is enough for the prompts.
    assert (await _regenerate(client, rec_id))["available"] is True
    (root / "outputs/transcript.json").unlink()
    state = await _regenerate(client, rec_id)
    assert (state["available"], state["reason"]) == (False, "no_media")

    # Archived wins over the rest.
    async with factory() as s:
        (await s.get(Recording, rec_id)).archived_at = datetime.now(timezone.utc)
        await s.commit()
    state = await _regenerate(client, rec_id)
    assert (state["available"], state["reason"]) == (False, "archived")


def test_options_mirror_the_web_api_settings():
    from vts.api.schemas import TaskOptionsIn
    from vts.mcp.schemas import ReprocessOptionsIn

    assert set(ReprocessOptionsIn.model_fields) == set(TaskOptionsIn.model_fields)


async def test_an_inherited_prompt_that_is_gone_is_named_not_a_stage_after_change(
    factory, client, tmp_path,
):
    """The recording's order names a prompt that was deleted since. The tool
    inherits it, and a start after Prompts is refused for that prompt, not
    because the order seems changed (vts-6ybt: both sides are judged
    without the gone ref)."""
    _first, rec_id = await _seed(factory, tmp_path / "art")
    ghost = "6f1d2c3b-0000-4000-8000-0000000000ff"
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.options = {
            **BASE_OPTIONS, "prompts": [*BASE_OPTIONS["prompts"], {"source": "user", "id": ghost}],
        }
        await session.commit()

    dry = (await _call(client, {
        "recording_id": str(rec_id), "start_stage": "delivery", "dry_run": True,
    })).structured_content
    assert dry["error"] == f"unknown prompt: user:{ghost}"
