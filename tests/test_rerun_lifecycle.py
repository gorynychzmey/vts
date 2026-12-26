"""A reprocessing run's end: completion, failure, Retry, cancel (vts-6ybt).

A rerun replaces the recording's results as it goes. Whatever way it ends, the
recording must be whole:

- completed: the new results stay, and the recording is New again;
- failed: the previous version is shown again in full, the run's partial
  results are kept in a version of their own, and Retry continues from them
  without recomputing what was done;
- cancelled (its run deleted): the previous version is shown again in full;
- delivery after a rerun honours "Send again".
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import func, select

from tests.test_process_task_deleted_midflight import _make_processor
from tests.test_reprocess_start import (  # noqa: F401 - _wire_redis is an autouse fixture
    BASE_OPTIONS,
    MEMO,
    NOTE,
    USER_ID,
    _FakeRedis,
    _seed,
    _stage,
    _start,
    _versions,
    _wire_redis,
    _write,
)
from vts.db.models import (
    AsrSegment,
    DeliveryAttempt,
    MatchDecision,
    Recording,
    RecordingState,
    Task,
    TaskStatus,
    utcnow,
)
from vts.db.repo import Repo
from vts.pipeline.processor import TaskProcessor
from vts.pipeline.steps.registry import STEP_REGISTRY, resolve_step

SEEN = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
LISTED = datetime(2026, 4, 30, 9, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_embeddings(monkeypatch):
    """Restoring a version re-indexes; no embedding service in tests."""
    monkeypatch.setattr("vts.services.indexing._embedding_model", lambda settings: "")


class _RecordingRedis(_FakeRedis):
    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []
        self.deleted: list[str] = []
        self.written: list[str] = []

    async def delete(self, *keys) -> None:
        self.deleted.extend(str(k) for k in keys)

    async def set(self, key, value, ex=None) -> None:
        self.written.append(str(key))

    async def publish(self, channel, message, *args, **kwargs) -> None:
        try:
            self.published.append((channel, json.loads(message)))
        except (TypeError, ValueError):
            self.published.append((channel, {"raw": message}))


class _ProcBus:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def publish_event(self, **kwargs) -> None:
        self.events.append(kwargs)

    async def clear_pause_request(self, task_id) -> None:
        return None

    async def is_pause_requested(self, task_id) -> bool:
        return False


def _processor(factory, tmp_path, monkeypatch) -> TaskProcessor:
    bus = _ProcBus()
    proc = _make_processor(factory, bus, tmp_path)
    proc.settings.delivery_max_attempts = 3
    proc.settings.redis_prefix = "test:"
    proc.lanes = SimpleNamespace(slot=lambda *a, **k: contextlib.nullcontext())

    async def _no_push(session, user_id, payload) -> None:
        return None

    monkeypatch.setattr(proc._ctx, "send_push_safe", _no_push)
    return proc


async def _mark_seen_and_listed(factory, rec_id) -> None:
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.seen_at = SEEN
        recording.listed_at = LISTED
        await session.commit()


def _files(root: Path) -> dict[str, bytes]:
    """Every file in the directory except the versions themselves."""
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.relative_to(root).parts[0] != "versions"
    }


async def _recording_state(factory, rec_id) -> dict:
    async with factory() as session:
        r = await session.get(Recording, rec_id)
        return {
            "source_task_id": r.source_task_id, "state": r.state, "seen_at": r.seen_at,
            "listed_at": r.listed_at, "options": r.options, "language": r.language,
            "duration_sec": r.duration_sec, "transcript_path": r.transcript_path,
            "summary_path": r.summary_path, "redacted_path": r.redacted_path,
            "prompt_results": r.prompt_results, "title": r.title,
        }


async def _rows(factory, rec_id) -> tuple[list, list]:
    async with factory() as session:
        asr = (await session.scalars(
            select(AsrSegment).where(AsrSegment.recording_id == rec_id)
            .order_by(AsrSegment.segment_index)
        )).all()
        decisions = (await session.scalars(
            select(MatchDecision).where(MatchDecision.recording_id == rec_id)
        )).all()
        return (
            [(a.segment_index, a.text, a.payload, a.task_id) for a in asr],
            [(d.id, d.speaker_label, d.speaker_id, d.outcome) for d in decisions],
        )


async def _run(factory, run_id) -> Task:
    async with factory() as session:
        return await session.get(Task, run_id)


# --- fake steps --------------------------------------------------------------


class _Calls:
    def __init__(self) -> None:
        self.transcribe = 0
        self.merge = 0
        self.final = 0
        self.final_fails = True


def _install_steps(
    monkeypatch, factory, root: Path, rec_id, calls: _Calls, steps: list[str],
    failing: str = "summarize_final",
):
    """The processor walks `steps`. transcribe_segments and merge_transcript are
    the real steps with their real `already_done`; only `run` is replaced, so a
    skip is the processor's own decision. summarize_final fails while
    `calls.final_fails`."""
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: list(steps))

    transcribe = STEP_REGISTRY["transcribe_segments"]
    merge = STEP_REGISTRY["merge_transcript"]

    async def _transcribe_run(self, ctx, st):
        calls.transcribe += 1
        async with factory() as session:
            repo = Repo(session)
            for index, word in enumerate(("new0", "new1")):
                await repo.add_asr_segment(
                    recording_id=rec_id, task_id=st.task_id, segment_index=index,
                    start_sec=index * 10.0, end_sec=index * 10.0 + 10.0, text=word,
                    raw_json={"text": word, "segments": [{"start": 0.0, "end": 1.0, "text": word}]},
                )
            await session.commit()
        return True

    async def _merge_run(self, ctx, st):
        calls.merge += 1
        _write(root, "outputs/transcript.json", json.dumps({"entries": [
            {"start": 0.0, "end": 10.0, "text": "new0"},
            {"start": 10.0, "end": 20.0, "text": "new1"},
        ]}))
        _write(root, "outputs/transcript.txt", "new words")
        async with factory() as session:
            recording = await session.get(Recording, rec_id)
            recording.transcript_path = str(root / "outputs/transcript.txt")
            await session.commit()
        return True

    monkeypatch.setattr(type(transcribe), "run", _transcribe_run)
    monkeypatch.setattr(type(merge), "run", _merge_run)

    class _Final:
        lane = None

        async def already_done(self, ctx, st):
            return False

        async def run(self, ctx, st):
            calls.final += 1
            if calls.final_fails:
                raise RuntimeError("llm unavailable")
            _write(root, "summary/final.md", "# new summary")
            async with factory() as session:
                recording = await session.get(Recording, rec_id)
                recording.summary_path = str(root / "summary/final.md")
                await session.commit()
            return True

    def _resolve(name):
        return _Final() if name == failing else resolve_step(name)

    monkeypatch.setattr("vts.pipeline.processor.resolve_step", _resolve)


# --- completion ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_completed_rerun_marks_new_and_keeps_version(authed_app, tmp_path, monkeypatch):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    await _mark_seen_and_listed(factory, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: [])

    await _processor(factory, tmp_path, monkeypatch).process_task(run.id)

    after = await _recording_state(factory, rec_id)
    assert (await _run(factory, run.id)).status == TaskStatus.completed
    assert after["seen_at"] is None
    assert after["state"] == RecordingState.complete
    assert after["listed_at"] == LISTED
    assert after["source_task_id"] == run.id
    [version] = _versions(root)
    assert version.name == run.options["base_version"]


# --- failure -------------------------------------------------------------------


async def _fail_a_rerun_from_transcription(
    authed_app, tmp_path, monkeypatch, *, failing="summarize_final",
):
    """Seed, rerun from Transcription, transcribe new words, fail at the summary.
    Returns (factory, root, rec_id, run_id, before, calls, proc)."""
    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    await _mark_seen_and_listed(factory, rec_id)
    before = {
        "files": _files(root),
        "recording": await _recording_state(factory, rec_id),
        "rows": await _rows(factory, rec_id),
        "first_id": first_id,
    }
    run = await _start(
        factory, rec_id, options={**BASE_OPTIONS, "language": "de"},
        start_stage=_stage("transcription"),
    )
    calls = _Calls()
    _install_steps(
        monkeypatch, factory, root, rec_id, calls,
        ["transcribe_segments", "merge_transcript", failing], failing=failing,
    )
    proc = _processor(factory, tmp_path, monkeypatch)
    await proc.process_task(run.id)
    return factory, root, rec_id, run.id, before, calls, proc


@pytest.mark.asyncio
async def test_failed_rerun_restores_previous_version_and_state(
    authed_app, client, tmp_path, monkeypatch,
):
    factory, root, rec_id, run_id, before, calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    assert calls.transcribe == 1 and calls.final == 1

    run = await _run(factory, run_id)
    assert run.status == TaskStatus.failed
    assert await _recording_state(factory, rec_id) == before["recording"]
    assert await _rows(factory, rec_id) == before["rows"]
    base = root / "versions" / run.options["base_version"]
    base_files = json.loads((base / "manifest.json").read_text(encoding="utf-8"))["files"]
    files = _files(root)
    assert {rel: files.get(rel) for rel in base_files} == {
        rel: before["files"][rel] for rel in base_files
    }
    # The run's partial results are kept for Retry, in a version of their own.
    partial = root / "versions" / run.options["partial_version"]
    assert (partial / "outputs/transcript.txt").read_text(encoding="utf-8") == "new words"
    manifest = json.loads((partial / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["reason"] == f"partial-{run_id}"
    asr =json.loads((partial / "asr.json").read_text(encoding="utf-8"))
    text_at = asr["fields"].index("text")
    assert [row[text_at] for row in asr["rows"]] == ["new0", "new1"]

    # The page reads the previous content; the run is still in Processing.
    page = (await client.get(f"/api/recordings/{rec_id}")).json()
    assert page["state"] == "complete"
    transcript = (await client.get(f"/api/recordings/{rec_id}/transcript")).json()
    assert transcript["content"] == "original words"
    assert (await client.get(f"/api/recordings/{rec_id}/results/user/{MEMO}")).text == "memo"
    processing = (await client.get("/api/tasks?view=processing")).json()
    assert [(t["id"], t["status"]) for t in processing] == [(str(run_id), "failed")]
    runs = (await client.get(f"/api/recordings/{rec_id}/runs")).json()
    assert [(r["id"], r["status"]) for r in runs] == [
        (str(run_id), "failed"), (str(before["first_id"]), "completed"),
    ]


@pytest.mark.asyncio
async def test_a_failed_rerun_is_restored_and_told_while_redis_is_away(
    authed_app, tmp_path, monkeypatch,
):
    """Redis goes as the step fails. The recording shows its previous version
    all the same, not only after the worker's next start, and the user gets
    the push message (vts-hirx)."""
    pushed: list[dict] = []
    real_processor = _processor

    def _with_redis_away(factory, tmp_path, monkeypatch):
        proc = real_processor(factory, tmp_path, monkeypatch)
        publish = proc.bus.publish_event

        async def _away(task_id) -> None:
            raise ConnectionError("redis is away")

        async def _publish(**kwargs) -> None:
            if kwargs["data"].get("status") == "failed":
                raise ConnectionError("redis is away")
            await publish(**kwargs)

        async def _push(session, user_id, payload) -> None:
            pushed.append(payload)

        monkeypatch.setattr(proc.bus, "clear_pause_request", _away)
        monkeypatch.setattr(proc.bus, "publish_event", _publish)
        monkeypatch.setattr(proc._ctx, "send_push_safe", _push)
        return proc

    monkeypatch.setitem(globals(), "_processor", _with_redis_away)
    factory, _root, rec_id, run_id, before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )

    run = await _run(factory, run_id)
    assert run.status == TaskStatus.failed
    assert run.options["base_restored"] is True
    assert await _recording_state(factory, rec_id) == before["recording"]
    assert await _rows(factory, rec_id) == before["rows"]
    assert [(p["task_id"], p["status"]) for p in pushed] == [(str(run_id), "failed")]


@pytest.mark.asyncio
async def test_seen_gate_after_failed_rerun(authed_app, client, tmp_path, monkeypatch):
    factory, _root, rec_id, _run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    resp = await client.post(f"/api/recordings/{rec_id}/seen")
    assert resp.status_code == 200
    assert (await _recording_state(factory, rec_id))["seen_at"] == SEEN


@pytest.mark.asyncio
async def test_failure_hook_runs_once(authed_app, tmp_path, monkeypatch):
    """Running the failure hook again (a sweep after a restart) neither
    snapshots again nor restores again."""
    from vts.services.reprocess import on_rerun_failed

    factory, root, rec_id, run_id, before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    versions = [p.name for p in _versions(root)]
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.title = "Renamed while failed"
        recording.title_is_custom = True
        await session.commit()
    async with factory() as session:
        await on_rerun_failed(session, await session.get(Task, run_id))
    assert [p.name for p in _versions(root)] == versions
    assert (await _recording_state(factory, rec_id))["title"] == "Renamed while failed"


@pytest.mark.asyncio
async def test_crash_after_the_failed_status_is_finished_by_the_sweep(authed_app, tmp_path):
    """The worker died after writing `failed` and before the restore: the
    startup sweep snapshots the partial results and restores the base."""
    from vts.services.reprocess import recover_failed_reruns

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    before = await _recording_state(factory, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        await Repo(session).set_task_status(await session.get(Task, run.id), TaskStatus.failed)
        await session.commit()
    assert len(_versions(root)) == 1
    assert (await _recording_state(factory, rec_id))["state"] == RecordingState.processing

    async with factory() as session:
        assert await recover_failed_reruns(session) == [run.id]
    async with factory() as session:
        assert await recover_failed_reruns(session) == []

    assert await _recording_state(factory, rec_id) == before
    stored = await _run(factory, run.id)
    assert stored.options["base_restored"] is True
    assert [p.name for p in _versions(root)] == sorted(
        [stored.options["base_version"], stored.options["partial_version"]]
    )


# --- Retry ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retry_after_failure_continues_without_recomputing(
    authed_app, client, tmp_path, monkeypatch,
):
    factory, root, rec_id, run_id, _before, calls, proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    assert (await client.get(f"/api/recordings/{rec_id}/transcript")).json()["content"] == (
        "original words"
    )

    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "queued"}
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        assert recording.source_task_id == run_id
        assert recording.state == RecordingState.processing
    calls.final_fails = False
    await proc.process_task(run_id)

    assert calls.transcribe == 1
    assert calls.merge == 1
    assert calls.final == 2
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.completed
    assert "partial_version" not in run.options
    assert "base_restored" not in run.options
    transcript = (await client.get(f"/api/recordings/{rec_id}/transcript")).json()
    assert transcript["content"] == "new words"
    asr, _decisions = await _rows(factory, rec_id)
    assert [(index, text) for index, text, _payload, _task in asr] == [(0, "new0"), (1, "new1")]
    after = await _recording_state(factory, rec_id)
    assert after["state"] == RecordingState.complete
    assert after["source_task_id"] == run_id
    assert after["seen_at"] is None


@pytest.mark.asyncio
async def test_second_failure_after_retry_keeps_the_newer_partial(
    authed_app, client, tmp_path, monkeypatch,
):
    """Retry consumes the partial version: a second failure snapshots what the
    retried run has by then rather than keeping the first snapshot."""
    factory, root, rec_id, run_id, _before, calls, proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    first_partial = (await _run(factory, run_id)).options["partial_version"]
    await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    await proc.process_task(run_id)

    run = await _run(factory, run_id)
    assert run.status == TaskStatus.failed
    assert run.options["partial_version"] != first_partial
    assert run.options["base_restored"] is True
    assert (await client.get(f"/api/recordings/{rec_id}/transcript")).json()["content"] == (
        "original words"
    )


# --- the recording's pointer after a restore ----------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("first_deleted", [False, True])
async def test_reindex_of_a_restored_failed_rerun_changes_nothing(
    authed_app, client, tmp_path, monkeypatch, first_deleted,
):
    factory, root, rec_id, run_id, before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    if first_deleted:
        resp = await client.request(
            "DELETE", "/api/tasks", json={"task_ids": [str(before["first_id"])]},
        )
        assert resp.status_code == 200
    expected = await _recording_state(factory, rec_id)
    assert expected["source_task_id"] == (None if first_deleted else before["first_id"])
    async with factory() as session:
        run = await session.get(Task, run_id)
        run.source_title = "Failed run title"
        await session.commit()

    async with factory() as session:
        await Repo(session).upsert_recording_for_task(await session.get(Task, run_id))
        await session.commit()

    assert await _recording_state(factory, rec_id) == expected


@pytest.mark.asyncio
async def test_a_retried_rerun_writes_the_recording_again(
    authed_app, client, tmp_path, monkeypatch,
):
    factory, _root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    async with factory() as session:
        run = await session.get(Task, run_id)
        run.source_title = "Retried run title"
        await session.commit()

    async with factory() as session:
        await Repo(session).upsert_recording_for_task(await session.get(Task, run_id))
        await session.commit()

    after = await _recording_state(factory, rec_id)
    assert after["source_task_id"] == run_id
    assert after["title"] == "Retried run title"
    assert after["options"]["language"] == "de"


# --- cancel / delete -----------------------------------------------------------


@pytest.mark.asyncio
async def test_cancel_queued_rerun_restores_exactly(authed_app, client, tmp_path):
    app, factory = authed_app
    redis = _RecordingRedis()
    app.state.redis = redis
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    await _mark_seen_and_listed(factory, rec_id)
    files_before = _files(root)
    recording_before = await _recording_state(factory, rec_id)
    rows_before = await _rows(factory, rec_id)

    run = await _start(
        factory, rec_id,
        options={**BASE_OPTIONS, "prompts": [
            {"source": "system", "id": "summary"}, {"source": "user", "id": NOTE},
        ]},
        start_stage=_stage("prompts"),
    )
    assert _files(root) != files_before

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})
    assert resp.json()["results"] == {str(run.id): "deleted"}

    assert _files(root) == files_before
    assert await _recording_state(factory, rec_id) == recording_before
    assert await _rows(factory, rec_id) == rows_before
    assert await _run(factory, run.id) is None
    page = (await client.get(f"/api/recordings/{rec_id}")).json()
    assert page["state"] == "complete"
    announced = [
        message for _channel, message in redis.published
        if message.get("task_id") == str(run.id)
    ]
    assert [m.get("data", {}).get("status") for m in announced] == ["deleted"]


@pytest.mark.asyncio
async def test_cancel_queued_rerun_from_transcription_restores_its_results(
    authed_app, client, tmp_path,
):
    """From Transcription the ASR rows and bindings were cleared too: they come
    back with every file the version holds."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    await _mark_seen_and_listed(factory, rec_id)
    files_before = _files(root)
    recording_before = await _recording_state(factory, rec_id)
    rows_before = await _rows(factory, rec_id)
    run = await _start(
        factory, rec_id, options={**BASE_OPTIONS, "language": "de"},
        start_stage=_stage("transcription"),
    )

    await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})

    [version] = _versions(root)
    held = json.loads((version / "manifest.json").read_text(encoding="utf-8"))["files"]
    files = _files(root)
    assert {rel: files.get(rel) for rel in held} == {rel: files_before[rel] for rel in held}
    assert await _recording_state(factory, rec_id) == recording_before
    assert await _rows(factory, rec_id) == rows_before


@pytest.mark.asyncio
async def test_deleting_a_failed_rerun_keeps_the_restored_recording(
    authed_app, client, tmp_path, monkeypatch,
):
    factory, root, rec_id, run_id, before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.title = "Renamed while failed"
        recording.title_is_custom = True
        await session.commit()
    expected = await _recording_state(factory, rec_id)

    await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    assert await _run(factory, run_id) is None
    assert await _recording_state(factory, rec_id) == expected
    assert await _rows(factory, rec_id) == before["rows"]


@pytest.mark.asyncio
async def test_deleting_a_completed_rerun_keeps_its_results(authed_app, client, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    await _mark_seen_and_listed(factory, rec_id)
    run = await _start(
        factory, rec_id,
        options={**BASE_OPTIONS, "prompts": [
            {"source": "system", "id": "summary"}, {"source": "user", "id": NOTE},
        ]},
        start_stage=_stage("prompts"),
    )
    note = _write(root, f"summary/results/user__{NOTE}.md", "note")
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.prompt_results = [*recording.prompt_results, {
            "source": "user", "id": NOTE, "name": "Note", "path": str(note),
            "status": "completed",
        }]
        await Repo(session).set_task_status(await session.get(Task, run.id), TaskStatus.completed)
        await session.commit()
    files_before = _files(root)
    results_before = (await _recording_state(factory, rec_id))["prompt_results"]

    await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})

    assert _files(root) == files_before
    after = await _recording_state(factory, rec_id)
    assert after["prompt_results"] == results_before
    assert after["state"] == RecordingState.complete
    assert not (root / f"summary/results/user__{MEMO}.md").exists()


# --- "Send again" --------------------------------------------------------------


async def _targets(factory, names: list[str]) -> dict[str, uuid.UUID]:
    async with factory() as session:
        repo = Repo(session)
        credential = await repo.create_delivery_credential(
            USER_ID, name="cred", adapter="webhook", config={}, secrets_enc=None,
        )
        ids = {}
        for name in names:
            target = await repo.create_delivery_target(
                USER_ID, name=name, adapter="webhook", credential_id=credential.id,
                config={"default_variant": "summary"},
            )
            ids[name] = target.id
        await session.commit()
        return ids


async def _delivered_after_rerun(authed_app, tmp_path, *, resend: bool) -> tuple[list, dict]:
    from vts.delivery.queue import enqueue_deliveries

    _app, factory = authed_app
    root = tmp_path / "art"
    targets = await _targets(factory, ["a", "b", "c"])
    first_delivery = [{"deliver_to": str(targets["a"])}, {"deliver_to": str(targets["b"])}]
    _first, rec_id = await _seed(factory, root, run_options={"delivery": first_delivery})
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.options = {**BASE_OPTIONS, "delivery": first_delivery}
        await session.commit()
    run = await _start(
        factory, rec_id,
        options={**BASE_OPTIONS, "delivery": [
            {"deliver_to": str(targets["b"])}, {"deliver_to": str(targets["c"])},
        ]},
        start_stage=_stage("delivery"), resend=resend,
    )
    async with factory() as session:
        repo = Repo(session)
        await enqueue_deliveries(
            repo, await session.get(Task, run.id), max_attempts=3, now=utcnow(),
        )
        await session.commit()
        rows = (await session.scalars(
            select(DeliveryAttempt).where(DeliveryAttempt.task_id == run.id)
        )).all()
    return sorted(row.target_id for row in rows), targets


@pytest.mark.asyncio
async def test_resend_false_delivers_only_new_targets(authed_app, tmp_path):
    delivered, targets = await _delivered_after_rerun(authed_app, tmp_path, resend=False)
    assert delivered == [targets["c"]]


@pytest.mark.asyncio
async def test_resend_true_delivers_all(authed_app, tmp_path):
    delivered, targets = await _delivered_after_rerun(authed_app, tmp_path, resend=True)
    assert delivered == sorted([targets["b"], targets["c"]])


# --- archive keeps the history ------------------------------------------------


def test_archive_keeps_versions_and_rerun_logs(tmp_path):
    from vts.api._helpers.artifact_store import ARCHIVED_LOG_MESSAGE, archive_artifact_dir

    run_id = uuid.uuid4()
    _write(tmp_path, "media/video.mkv", b"video")
    _write(tmp_path, "outputs/transcript.txt", "words")
    _write(tmp_path, "versions/001-20261216T000000/manifest.json", "{}")
    _write(tmp_path, "versions/001-20261216T000000/outputs/transcript.txt", "old words")
    _write(tmp_path, f"logs/{run_id}.log", "rerun log\n")
    _write(tmp_path, "logs/task.log", "first run log\n")

    archive_artifact_dir(str(tmp_path), SimpleNamespace(transcript_path=None, summary_path=None))

    assert not (tmp_path / "media/video.mkv").exists()
    assert (tmp_path / "outputs/transcript.txt").read_text() == "words"
    assert (tmp_path / "versions/001-20261216T000000/manifest.json").read_text() == "{}"
    assert (tmp_path / "versions/001-20261216T000000/outputs/transcript.txt").read_text() == (
        "old words"
    )
    assert (tmp_path / f"logs/{run_id}.log").read_text() == "rerun log\n"
    assert (tmp_path / "logs/task.log").read_text().strip() == ARCHIVED_LOG_MESSAGE


@pytest.mark.asyncio
@pytest.mark.parametrize("continue_task", [True, False])
async def test_naming_voices_of_a_parked_rerun_is_409(
    authed_app, client, tmp_path, monkeypatch, continue_task,
):
    """Naming voices with "continue" would queue the failed rerun over the
    restored previous version, skipping Retry's restore of its own results."""
    from tests.test_speaker_api import _FakeDiarizationBackend, _override_diarization_backend

    factory, _root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    app, _factory = authed_app
    _override_diarization_backend(app, _FakeDiarizationBackend())
    expected = await _recording_state(factory, rec_id)

    resp = await client.post(f"/api/tasks/{run_id}/speakers", json={
        "resolutions": [{
            "speaker_label": "SPEAKER_00", "action": "leave_anonymous",
            "add_fragment": False, "outcome": "left_anonymous",
        }],
        "continue_task": continue_task,
    })

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == "not_current_run"
    assert (await _run(factory, run_id)).status == TaskStatus.failed
    assert await _recording_state(factory, rec_id) == expected


@pytest.mark.asyncio
async def test_a_restore_that_fails_still_reports_the_failure(authed_app, tmp_path, monkeypatch):
    """The restore raising in the worker does not hide the run's failure; the
    partial results are kept, and the startup sweep restores later."""
    from vts.services import reprocess
    from vts.services.reprocess import recover_failed_reruns

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    before = await _recording_state(factory, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    calls = _Calls()
    _install_steps(monkeypatch, factory, root, rec_id, calls, ["summarize_final"])
    real_restore = reprocess.restore_version

    async def _broken_restore(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(reprocess, "restore_version", _broken_restore)
    proc = _processor(factory, tmp_path, monkeypatch)
    await proc.process_task(run.id)

    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.failed
    assert "partial_version" in stored.options
    assert "base_restored" not in stored.options
    assert [e["data"]["status"] for e in proc.bus.events if e["event"] == "task_status"] == [
        "running", "failed",
    ]
    # Not left "processing" until the worker restarts: the state the base
    # version had (vts-6ybt).
    assert (await _recording_state(factory, rec_id))["state"] == RecordingState.complete

    monkeypatch.setattr(reprocess, "restore_version", real_restore)
    async with factory() as session:
        assert await recover_failed_reruns(session) == [run.id]
    assert await _recording_state(factory, rec_id) == before


# --- fix round 1 ---------------------------------------------------------------


def _version_manifests(root: Path) -> dict[str, dict]:
    return {
        json.loads((v / "manifest.json").read_text(encoding="utf-8"))["reason"]:
            json.loads((v / "manifest.json").read_text(encoding="utf-8"))
        for v in _versions(root)
    }


async def _rerun_the_worker_holds(factory, root: Path, rec_id) -> uuid.UUID:
    """A rerun from Transcription that a worker is processing: it has written
    new ASR rows, a new detection marker and new voice previews."""
    run = await _start(
        factory, rec_id, options={**BASE_OPTIONS, "language": "de"},
        start_stage=_stage("transcription"),
    )
    _write(root, "outputs/language_detection.json", json.dumps({"language": "de"}))
    _write(root, "outputs/speaker_previews.json", '{"SPEAKER_07": []}')
    _write(root, "outputs/preview_SPEAKER_07_0.wav", b"new clip")
    async with factory() as session:
        await Repo(session).add_asr_segment(
            recording_id=rec_id, task_id=run.id, segment_index=0, start_sec=0.0,
            end_sec=10.0, text="new0", raw_json={"text": "new0", "segments": []},
        )
        stored = await session.get(Task, run.id)
        stored.status = TaskStatus.running
        await session.commit()
    return run.id


async def _seen_listed_seed(factory, root):
    first_id, rec_id = await _seed(factory, root)
    await _mark_seen_and_listed(factory, rec_id)
    return first_id, rec_id, {
        "files": _files(root),
        "recording": await _recording_state(factory, rec_id),
        "rows": await _rows(factory, rec_id),
    }


@pytest.mark.asyncio
async def test_deleting_a_running_rerun_leaves_it_to_the_worker(authed_app, client, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id, _before = await _seen_listed_seed(factory, root)
    run_id = await _rerun_the_worker_holds(factory, root, rec_id)
    files_running = _files(root)
    recording_running = await _recording_state(factory, rec_id)

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    assert resp.json()["results"] == {str(run_id): "deleting"}
    assert _files(root) == files_running
    assert await _recording_state(factory, rec_id) == recording_running
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.running
    assert run.options["delete_requested"] is True


@pytest.mark.asyncio
async def test_a_run_being_deleted_reads_as_such_in_the_recordings_runs(authed_app, client, tmp_path):
    """The recording page shows "Deleting..." for a run whose delete the
    worker finishes (record/actions.js deletingRun): a reload reads it from
    the run's options in the runs list."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id, _before = await _seen_listed_seed(factory, root)
    run_id = await _rerun_the_worker_holds(factory, root, rec_id)
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "deleting"}

    runs = (await client.get(f"/api/recordings/{rec_id}/runs")).json()
    marks = {run["id"]: run["options"].get("delete_requested") for run in runs}
    assert marks == {str(run_id): True, str(_first): None}


async def _reap(factory, run_id):
    import asyncio

    from vts.worker.main import WorkerPool

    class _PoolBus:
        def __init__(self) -> None:
            self.events: list[dict] = []

        async def clear_cancel_request(self, task_id) -> None:
            return None

        async def publish_event(self, **kwargs) -> None:
            self.events.append(kwargs)

    bus = _PoolBus()
    pool = WorkerPool(session_factory=factory, bus=bus, processor=None, max_active=1)

    async def _cancelled():
        raise asyncio.CancelledError

    atask = asyncio.ensure_future(_cancelled())
    await asyncio.sleep(0)
    pool._active[run_id] = atask
    await pool.reap()
    return bus


@pytest.mark.asyncio
async def test_the_worker_finishes_a_requested_delete_exactly(authed_app, client, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id, before = await _seen_listed_seed(factory, root)
    run_id = await _rerun_the_worker_holds(factory, root, rec_id)
    await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    bus = await _reap(factory, run_id)

    assert await _run(factory, run_id) is None
    assert _files(root) == before["files"]
    assert await _recording_state(factory, rec_id) == before["recording"]
    assert await _rows(factory, rec_id) == before["rows"]
    assert [(e["task_id"], e["data"]) for e in bus.events] == [
        (str(run_id), {"status": "deleted", "recording_id": str(rec_id)}),
    ]
    # What the run had transcribed is kept.
    kept = _version_manifests(root)[f"deleted-{run_id}"]
    assert kept["has_asr"] is True


@pytest.mark.asyncio
async def test_the_start_up_sweep_finishes_a_requested_delete(authed_app, client, tmp_path):
    from vts.api._helpers.recordings import finish_requested_deletes

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id, before = await _seen_listed_seed(factory, root)
    run_id = await _rerun_the_worker_holds(factory, root, rec_id)
    await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    async with factory() as session:
        assert await finish_requested_deletes(session) == [(str(USER_ID), str(run_id), rec_id)]
    async with factory() as session:
        assert await finish_requested_deletes(session) == []

    assert await _run(factory, run_id) is None
    assert _files(root) == before["files"]
    assert await _recording_state(factory, rec_id) == before["recording"]


@pytest.mark.asyncio
async def test_cancel_from_transcription_restores_derived_files(authed_app, client, tmp_path):
    """The detection marker and the voice previews are rewritten in place by a
    run from Transcription; they come back with the version, and the run's
    new preview clip goes."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id, before = await _seen_listed_seed(factory, root)
    run = await _start(
        factory, rec_id, options={**BASE_OPTIONS, "language": "de"},
        start_stage=_stage("transcription"),
    )
    _write(root, "outputs/language_detection.json", json.dumps({"language": "de"}))
    _write(root, "outputs/speaker_previews.json", '{"SPEAKER_07": []}')
    _write(root, "outputs/preview_SPEAKER_00_0.wav", b"rewritten clip")
    _write(root, "outputs/preview_SPEAKER_07_0.wav", b"new clip")

    await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})

    assert _files(root) == before["files"]
    assert await _recording_state(factory, rec_id) == before["recording"]


@pytest.mark.asyncio
async def test_retry_after_a_base_restore_that_broke_midway(
    authed_app, client, tmp_path, monkeypatch,
):
    """The base restore copied one file and raised: the run's own results are
    half replaced. Retry still brings them all back and continues."""
    from vts.services import recording_versions, reprocess

    real_restore = reprocess.restore_version
    real_copy = recording_versions.shutil.copy2

    async def _breaking_restore(session, recording, version_id, **kwargs):
        copied = []

        def _copy(src, dst, *a, **k):
            if copied:
                raise OSError("disk full")
            copied.append(dst)
            return real_copy(src, dst, *a, **k)

        monkeypatch.setattr(recording_versions.shutil, "copy2", _copy)
        try:
            return await real_restore(session, recording, version_id, **kwargs)
        finally:
            monkeypatch.setattr(recording_versions.shutil, "copy2", real_copy)

    monkeypatch.setattr(reprocess, "restore_version", _breaking_restore)
    factory, root, rec_id, run_id, _before, calls, proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    stored = await _run(factory, run_id)
    assert "partial_version" in stored.options and "base_restored" not in stored.options
    monkeypatch.setattr(reprocess, "restore_version", real_restore)

    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "queued"}
    calls.final_fails = False
    await proc.process_task(run_id)

    assert calls.transcribe == 1 and calls.merge == 1
    assert (await _run(factory, run_id)).status == TaskStatus.completed
    assert (await client.get(f"/api/recordings/{rec_id}/transcript")).json()["content"] == (
        "new words"
    )


@pytest.mark.asyncio
async def test_archive_refuses_a_rerun_waiting_for_voices(authed_app, client, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        await Repo(session).set_awaiting_input(await session.get(Task, run.id), "match_speakers")
        await session.commit()

    resp = await client.post(f"/api/recordings/{rec_id}/archive")

    assert resp.status_code == 409
    assert (root / "media/video.mkv").exists()


@pytest.mark.asyncio
async def test_archive_refuses_a_failed_rerun_still_shown(authed_app, client, tmp_path):
    """Failed, but its recording was never restored (the restore broke)."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        stored = await session.get(Task, run.id)
        await Repo(session).set_task_status(stored, TaskStatus.failed)
        await session.commit()

    resp = await client.post(f"/api/recordings/{rec_id}/archive")

    assert resp.status_code == 409
    assert (root / "media/video.mkv").exists()


@pytest.mark.asyncio
async def test_archive_with_a_parked_rerun_keeps_the_previous_version(
    authed_app, client, tmp_path, monkeypatch,
):
    factory, root, rec_id, run_id, before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )

    resp = await client.post(f"/api/recordings/{rec_id}/archive")

    assert resp.status_code == 200, resp.text
    assert not (root / "media/video.mkv").exists()
    assert (await client.get(f"/api/recordings/{rec_id}/transcript")).json()["content"] == (
        "original words"
    )
    assert (await _recording_state(factory, rec_id))["state"] == RecordingState.complete
    assert _versions(root)


@pytest.mark.asyncio
async def test_a_completed_rerun_queued_again_is_an_ordinary_run(
    authed_app, client, tmp_path, monkeypatch,
):
    from tests.test_speaker_api import _FakeDiarizationBackend, _override_diarization_backend

    app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: [])
    proc = _processor(factory, tmp_path, monkeypatch)
    await proc.process_task(run.id)
    assert (await _run(factory, run.id)).status == TaskStatus.completed
    versions_done = [p.name for p in _versions(root)]

    _override_diarization_backend(app, _FakeDiarizationBackend())
    resp = await client.post(f"/api/tasks/{run.id}/speakers", json={
        "resolutions": [{
            "speaker_label": "SPEAKER_00", "action": "leave_anonymous",
            "add_fragment": False, "outcome": "left_anonymous",
        }],
        "continue_task": True,
    })
    assert resp.status_code == 200, resp.text
    # Naming voices continues only a run that waits for them.
    assert (await _run(factory, run.id)).status == TaskStatus.completed
    async with factory() as session:
        (await session.get(Task, run.id)).status = TaskStatus.queued
        await session.commit()
    # Naming the voice re-rendered the transcript: that is the state to keep.
    files_done = _files(root)
    calls = _Calls()
    _install_steps(monkeypatch, factory, root, rec_id, calls, ["summarize_final"])
    await proc.process_task(run.id)

    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.failed
    assert "partial_version" not in stored.options
    assert "base_restored" not in stored.options
    assert [p.name for p in _versions(root)] == versions_done
    def _no_logs(files):
        return {rel: data for rel, data in files.items() if not rel.startswith("logs/")}

    assert _no_logs(_files(root)) == _no_logs(files_done)
    assert (await _recording_state(factory, rec_id))["source_task_id"] == run.id


@pytest.mark.asyncio
async def test_retry_between_the_failed_status_and_the_hook(
    authed_app, client, tmp_path, monkeypatch,
):
    """Retry lands after the worker wrote `failed` and before its hook ran:
    the run stays queued with its results, and the base is not restored."""
    from vts.pipeline import processor as processor_module

    real_hook = processor_module.on_rerun_failed

    async def _retry_first(session, run, **kwargs):
        resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run.id)]})
        assert resp.json()["results"] == {str(run.id): "queued"}
        return await real_hook(session, run, **kwargs)

    monkeypatch.setattr(processor_module, "on_rerun_failed", _retry_first)
    factory, root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )

    run = await _run(factory, run_id)
    assert run.status == TaskStatus.queued
    assert "partial_version" not in run.options
    assert "base_restored" not in run.options
    assert [p.name for p in _versions(root)] == [run.options["base_version"]]
    after = await _recording_state(factory, rec_id)
    assert after["source_task_id"] == run_id
    assert (await client.get(f"/api/recordings/{rec_id}/transcript")).json()["content"] == (
        "new words"
    )


@pytest.mark.asyncio
async def test_retry_keeps_edits_made_while_failed(authed_app, client, tmp_path, monkeypatch):
    factory, root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    async with factory() as session:
        decision = await session.scalar(
            select(MatchDecision).where(MatchDecision.recording_id == rec_id)
        )
        decision.outcome = "manual"
        decision.is_noise = True
        await session.commit()

    await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})

    kept = _version_manifests(root)[f"retry-{run_id}"]
    assert kept["has_asr"] is False
    [version] = [v for v in _versions(root) if f"retry-{run_id}" in (v / "manifest.json").read_text()]
    decisions = json.loads((version / "decisions.json").read_text(encoding="utf-8"))
    assert [(d["outcome"], d["is_noise"]) for d in decisions] == [("manual", True)]


@pytest.mark.asyncio
async def test_resend_false_with_an_odd_manifest_sends_nothing(authed_app, tmp_path):
    from vts.delivery.queue import enqueue_deliveries

    _app, factory = authed_app
    root = tmp_path / "art"
    targets = await _targets(factory, ["a"])
    _first, rec_id = await _seed(factory, root)
    run = await _start(
        factory, rec_id,
        options={**BASE_OPTIONS, "delivery": [{"deliver_to": str(targets["a"])}]},
        start_stage=_stage("delivery"), resend=False,
    )
    (root / "versions" / run.options["base_version"] / "manifest.json").write_text("[]")
    async with factory() as session:
        count = await enqueue_deliveries(
            Repo(session), await session.get(Task, run.id), max_attempts=3, now=utcnow(),
        )
    assert count == 0


@pytest.mark.asyncio
async def test_search_reads_the_same_passages_after_a_cancel(
    authed_app, client, tmp_path, monkeypatch,
):
    from vts.db.models import TranscriptChunk
    from vts.services.indexing import reindex_recording

    class _Embedder:
        def __init__(self, **kwargs) -> None:
            pass

        async def embed(self, texts):
            return [[0.1] * 1024 for _ in texts]

    monkeypatch.setattr("vts.services.indexing._embedding_model", lambda settings: "bge-m3")
    monkeypatch.setattr("vts.services.embeddings.EmbeddingClient", _Embedder)
    settings = SimpleNamespace(
        embedding_enabled=True, embedding_model="bge-m3", llm_url="http://x.invalid",
        llm_api_key=None,
    )
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)

    async def _chunks():
        async with factory() as session:
            rows = (await session.scalars(
                select(TranscriptChunk).where(TranscriptChunk.recording_id == rec_id)
                .order_by(TranscriptChunk.chunk_index)
            )).all()
            return [(r.chunk_index, r.text, r.start_sec, r.end_sec) for r in rows]

    async with factory() as session:
        assert await reindex_recording(session, await session.get(Recording, rec_id), settings)
        await session.commit()
    chunks_before = await _chunks()
    run = await _start(
        factory, rec_id, options={**BASE_OPTIONS, "language": "de"},
        start_stage=_stage("transcription"),
    )
    assert await _chunks() == []

    await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})

    assert chunks_before
    assert await _chunks() == chunks_before


# --- fix round 2 ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_delete_waits_for_the_failure_hook_and_acts_on_the_parked_state(
    authed_app, client, tmp_path, monkeypatch,
):
    """The worker's failure hook holds the run while it restores; a delete
    sent meanwhile waits for it, then finds the run parked: it restores
    nothing more and deletes the run."""
    import asyncio

    from vts.pipeline import processor as processor_module
    from vts.services import reprocess

    real_restore = reprocess.restore_version
    rec_root = [tmp_path / "art"]
    observed: list[tuple[bool, bool]] = []
    hook_holds = asyncio.Event()
    release = asyncio.Event()
    delete_task: list[asyncio.Task] = []

    async def _slow_restore(*args, **kwargs):
        # Only the hook's restore waits; any other caller goes straight on.
        if not hook_holds.is_set():
            hook_holds.set()
            await release.wait()
        return await real_restore(*args, **kwargs)

    real_hook = processor_module.on_rerun_failed

    async def _hook_with_delete(session, run, **kwargs):
        run_id = run.id

        async def _delete():
            await hook_holds.wait()
            return await client.request(
                "DELETE", "/api/tasks", json={"task_ids": [str(run_id)]},
            )

        delete_task.append(asyncio.ensure_future(_delete()))
        hook = asyncio.ensure_future(real_hook(session, run, **kwargs))
        await hook_holds.wait()
        files_held = _files(rec_root[0])
        await asyncio.sleep(0.5)
        # The delete is waiting for the run's lock, and has touched nothing.
        # Recorded, not asserted: the processor would swallow the error.
        observed.append((delete_task[0].done(), _files(rec_root[0]) == files_held))
        release.set()
        await hook

    monkeypatch.setattr(reprocess, "restore_version", _slow_restore)
    monkeypatch.setattr(processor_module, "on_rerun_failed", _hook_with_delete)
    factory, root, rec_id, run_id, before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    resp = await asyncio.wait_for(delete_task[0], timeout=10)

    assert observed == [(False, True)]
    assert resp.json()["results"] == {str(run_id): "deleted"}
    assert await _run(factory, run_id) is None
    after = await _recording_state(factory, rec_id)
    assert after == before["recording"]
    assert await _rows(factory, rec_id) == before["rows"]
    reasons = sorted(_version_manifests(root))
    assert reasons == sorted(["reprocess", f"partial-{run_id}"])


@pytest.mark.asyncio
async def test_the_delete_mark_survives_a_concurrent_completion(
    authed_app, tmp_path, monkeypatch,
):
    from vts.db import repo as repo_module

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: [])
    real_lock = repo_module.Repo.lock_task
    marked: list = []

    async def _mark_then_lock(self, task_id):
        # The API marks the run after the worker's last read of it, before
        # the completion takes the run's lock.
        if not marked:
            marked.append(task_id)
            async with factory() as other:
                stored = await other.get(Task, task_id)
                stored.options = {**stored.options, "delete_requested": True}
                await other.commit()
        return await real_lock(self, task_id)

    monkeypatch.setattr(repo_module.Repo, "lock_task", _mark_then_lock)

    await _processor(factory, tmp_path, monkeypatch).process_task(run.id)

    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.completed
    assert stored.options["rerun_completed"] is True
    assert stored.options["delete_requested"] is True


@pytest.mark.asyncio
async def test_the_delete_mark_survives_a_multi_file_options_write(authed_app, tmp_path):
    from vts.pipeline.context import PipelineContext

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("download"))
    pipeline_options = {**run.options, "source_files": [{"name": "a.m4a", "offset_sec": 0.0}]}
    async with factory() as session:
        stored = await session.get(Task, run.id)
        stored.options = {**stored.options, "delete_requested": True}
        await session.commit()
    ctx = PipelineContext.__new__(PipelineContext)
    ctx.session_factory = factory

    await ctx.persist_task_options(run.id, pipeline_options)

    stored = await _run(factory, run.id)
    assert stored.options["delete_requested"] is True
    assert stored.options["source_files"] == [{"name": "a.m4a", "offset_sec": 0.0}]


@pytest.mark.asyncio
async def test_a_stale_delete_request_keeps_the_failure_markers(authed_app, tmp_path):
    """The API read the run before the failure hook parked it; marking it for
    deletion from that read must not drop the hook's markers."""
    from vts.services.reprocess import request_delete

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as api:
        stale = await api.get(Task, run.id)
        assert "partial_version" not in stale.options
        async with factory() as hook:
            stored = await hook.get(Task, run.id)
            stored.options = {**stored.options, "partial_version": "009-x", "base_restored": True}
            await hook.commit()
        await request_delete(api, stale)
        await api.commit()

    stored = await _run(factory, run.id)
    assert stored.options["partial_version"] == "009-x"
    assert stored.options["base_restored"] is True
    assert stored.options["delete_requested"] is True


async def _marked(factory, run_id, status: TaskStatus) -> None:
    async with factory() as session:
        stored = await session.get(Task, run_id)
        stored.options = {**stored.options, "delete_requested": True}
        stored.status = status
        await session.commit()


@pytest.mark.asyncio
async def test_resume_of_a_run_being_deleted_is_refused(authed_app, client, tmp_path, monkeypatch):
    factory, _root, _rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    await _marked(factory, run_id, TaskStatus.failed)
    app, _factory = authed_app
    redis = _RecordingRedis()
    app.state.redis = redis

    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})

    assert resp.status_code == 200, resp.text
    assert resp.json()["results"] == {str(run_id): "cannot_resume:being_deleted"}
    assert (await _run(factory, run_id)).status == TaskStatus.failed
    # Refused before any pending request on the run was withdrawn.
    assert [key for key in redis.deleted if str(run_id) in key] == []


@pytest.mark.asyncio
async def test_start_up_deletes_a_marked_running_run_instead_of_requeuing_it(
    authed_app, tmp_path, monkeypatch,
):
    import logging as logging_module

    from vts.worker import main as worker_main

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id, before = await _seen_listed_seed(factory, root)
    run_id = await _rerun_the_worker_holds(factory, root, rec_id)
    await _marked(factory, run_id, TaskStatus.running)
    monkeypatch.setattr(worker_main, "SessionLocal", factory)

    requeued = await worker_main.recover_pending_tasks(logging_module.getLogger("test"))

    assert requeued == []
    assert await _run(factory, run_id) is None
    assert _files(root) == before["files"]
    assert await _recording_state(factory, rec_id) == before["recording"]


@pytest.mark.asyncio
async def test_admission_does_not_start_a_run_being_deleted(authed_app, tmp_path):
    from vts.worker.main import WorkerPool

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id, before = await _seen_listed_seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    await _marked(factory, run.id, TaskStatus.queued)

    class _PoolBus:
        def __init__(self) -> None:
            self.events: list[dict] = []

        async def is_cancel_requested(self, task_id) -> bool:
            return False

        async def is_pause_requested(self, task_id) -> bool:
            return False

        async def clear_cancel_request(self, task_id) -> None:
            return None

        async def publish_event(self, **kwargs) -> None:
            self.events.append(kwargs)

    class _Processor:
        def __init__(self) -> None:
            self.started: list = []

        async def process_task(self, task_id) -> None:
            self.started.append(task_id)

    bus, processor = _PoolBus(), _Processor()
    pool = WorkerPool(session_factory=factory, bus=bus, processor=processor, max_active=1)

    await pool.admit()

    assert processor.started == []
    assert await _run(factory, run.id) is None
    assert _files(root) == before["files"]
    assert [(e["task_id"], e["data"]) for e in bus.events] == [
        (str(run.id), {"status": "deleted", "recording_id": str(rec_id)}),
    ]


@pytest.mark.asyncio
async def test_a_cancelled_rerun_from_download_restores_the_trim_marker(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id, before = await _seen_listed_seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("download"))
    _write(root, "outputs/audio_preprocess.json", json.dumps({"trimmed_seconds": 0.0}))

    await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})

    assert _files(root) == before["files"]


@pytest.mark.asyncio
async def test_the_base_version_takes_the_cleared_files_by_move(authed_app, tmp_path):
    import os

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    inode = os.stat(root / "summary/final.md").st_ino
    content = (root / "summary/final.md").read_bytes()

    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))

    held = root / "versions" / run.options["base_version"] / "summary/final.md"
    assert not (root / "summary/final.md").exists()
    assert held.read_bytes() == content
    assert os.stat(held).st_ino == inode
    assert not list(root.glob(".reprocess-hold-*"))


@pytest.mark.asyncio
async def test_a_retry_version_holds_only_the_recordings_own_files(
    authed_app, client, tmp_path, monkeypatch,
):
    factory, root, _rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )

    await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})

    kept = _version_manifests(root)[f"retry-{run_id}"]
    assert kept["stage"] is None
    assert kept["has_asr"] is False
    for rel in (
        "outputs/speaker_previews.json", "outputs/preview_SPEAKER_00_0.wav",
        "outputs/language_detection.json", "outputs/segments_manifest.json",
        "media/audio_16k_trimmed.wav",
    ):
        assert rel not in kept["files"], rel
    assert "outputs/transcript.json" in kept["files"]


# --- fix round 3 ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_mixed_delete_batch_defers_a_run_that_started_meanwhile(
    authed_app, client, tmp_path, monkeypatch,
):
    """One rerun is running, one queued. Between deciding and deleting, a
    worker starts the queued one: it must be deferred too, not restored
    under the worker."""
    from vts.api.routers import tasks as tasks_router
    from vts.services import reprocess

    app, factory = authed_app
    root_a, root_b = tmp_path / "a", tmp_path / "b"
    _first_a, rec_a = await _seed(factory, root_a)
    run_a = await _rerun_the_worker_holds(factory, root_a, rec_a)
    _first_b, rec_b = await _seed(factory, root_b)
    run_b = (await _start(
        factory, rec_b, options=BASE_OPTIONS, start_stage=_stage("prompts"),
    )).id
    # What a worker sees when a cancel request reaches it: the mark must be
    # committed by then, or the worker lets go of the run unmarked.
    mark_seen_at_cancel: dict = {}

    class _CheckingRedis(_RecordingRedis):
        async def set(self, key, value, ex=None) -> None:
            await super().set(key, value, ex)
            for run_id in (run_a, run_b):
                if str(run_id) in str(key) and str(key).endswith(":cancel"):
                    async with factory() as worker:
                        stored = await worker.get(Task, run_id)
                        mark_seen_at_cancel[run_id] = stored.options.get("delete_requested")

    redis = _CheckingRedis()
    app.state.redis = redis
    files_b = _files(root_b)
    real_lock = reprocess.lock_run_for_delete
    calls: dict = {}

    async def _lock(session, run):
        calls[run.id] = calls.get(run.id, 0) + 1
        if run.id == run_b and calls[run.id] == 2:
            async with factory() as worker:
                stored = await worker.get(Task, run_b)
                stored.status = TaskStatus.running
                await worker.commit()
        return await real_lock(session, run)

    monkeypatch.setattr(reprocess, "lock_run_for_delete", _lock)
    monkeypatch.setattr(tasks_router, "lock_run_for_delete", _lock)

    resp = await client.request(
        "DELETE", "/api/tasks", json={"task_ids": [str(run_a), str(run_b)]},
    )

    assert resp.json()["results"] == {str(run_a): "deleting", str(run_b): "deleting"}
    stored = await _run(factory, run_b)
    assert stored.status == TaskStatus.running
    assert stored.options["delete_requested"] is True
    assert _files(root_b) == files_b
    assert mark_seen_at_cancel == {run_a: True, run_b: True}


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", ["after_move", "after_rename"])
async def test_a_start_that_crashed_after_moving_files_is_recovered(
    authed_app, tmp_path, monkeypatch, crash,
):
    from vts.services import reprocess
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    before = _files(root)

    class _Crash(BaseException):
        pass

    real_publish = reprocess.publish_version

    def _publish(*args, **kwargs):
        if crash == "after_rename":
            real_publish(*args, **kwargs)
        raise _Crash()

    monkeypatch.setattr(reprocess, "publish_version", _publish)
    # The process dies: nothing puts the files back.
    monkeypatch.setattr(reprocess, "_undo_start", lambda *args, **kwargs: None)
    with pytest.raises(_Crash):
        await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    assert not (root / "summary/final.md").exists()

    async with factory() as session:
        assert await recover_interrupted_starts(session) == 1
    async with factory() as session:
        assert await recover_interrupted_starts(session) == 0

    assert _files(root) == before
    assert not (root / "versions").exists() or list((root / "versions").iterdir()) == []
    monkeypatch.undo()
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    assert (await _run(factory, run.id)).status == TaskStatus.queued


@pytest.mark.asyncio
async def test_the_recovery_sweep_leaves_a_committed_start_alone(authed_app, tmp_path):
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    files = _files(root)

    async with factory() as session:
        assert await recover_interrupted_starts(session) == 0

    assert _files(root) == files
    assert [p.name for p in _versions(root)] == [run.options["base_version"]]


@pytest.mark.asyncio
async def test_completion_locks_the_run_before_the_recording(authed_app, tmp_path, monkeypatch):
    """While another session holds the run, the completing worker waits
    without having taken the recording's row first."""
    import asyncio

    from sqlalchemy import text

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        # A title for the completion to write, so it does update the recording.
        stored = await session.get(Task, run.id)
        stored.source_title = "A new title"
        await session.commit()
    holder = factory()
    holding = asyncio.Event()

    class _TakesTheRun:
        lane = None

        async def already_done(self, ctx, st):
            return False

        async def run(self, ctx, st):
            # Another request locks the run just as the last step ends.
            await Repo(holder).lock_task(st.task_id)
            holding.set()
            return True

    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: ["summarize_final"])
    monkeypatch.setattr("vts.pipeline.processor.resolve_step", lambda name: _TakesTheRun())
    proc = _processor(factory, tmp_path, monkeypatch)

    worker = asyncio.ensure_future(proc.process_task(run.id))
    await asyncio.wait_for(holding.wait(), timeout=10)
    await asyncio.sleep(0.5)
    async with factory() as probe:
        try:
            await probe.execute(
                text("select id from recordings where id = :id for update nowait"),
                {"id": rec_id},
            )
            recording_free = True
        except Exception:  # noqa: BLE001 - lock_not_available
            recording_free = False
        await probe.rollback()
    await holder.commit()
    await holder.close()
    await asyncio.wait_for(worker, timeout=10)

    assert recording_free is True
    assert (await _run(factory, run.id)).status == TaskStatus.completed
    assert (await _recording_state(factory, rec_id))["title"] == "A new title"


@pytest.mark.asyncio
async def test_a_failed_delete_on_admission_leaves_the_run_failed(authed_app, tmp_path, monkeypatch):
    from vts.api._helpers import recordings as recordings_helpers
    from vts.worker.main import WorkerPool

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    await _marked(factory, run.id, TaskStatus.queued)

    async def _broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(recordings_helpers, "finish_requested_delete", _broken)
    monkeypatch.setattr("vts.worker.main.finish_requested_delete", _broken)

    class _PoolBus:
        async def is_cancel_requested(self, task_id) -> bool:
            return False

        async def is_pause_requested(self, task_id) -> bool:
            return False

        async def clear_cancel_request(self, task_id) -> None:
            return None

        async def publish_event(self, **kwargs) -> None:
            return None

    class _Processor:
        def __init__(self) -> None:
            self.started: list = []

        async def process_task(self, task_id) -> None:
            self.started.append(task_id)

    processor = _Processor()
    pool = WorkerPool(session_factory=factory, bus=_PoolBus(), processor=processor, max_active=1)

    await pool.admit()

    assert processor.started == []
    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.failed
    assert stored.options["delete_requested"] is True


@pytest.mark.asyncio
async def test_requeue_after_a_restart_skips_a_run_being_deleted(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    await _marked(factory, run.id, TaskStatus.running)

    async with factory() as session:
        assert await Repo(session).requeue_running_tasks() == []
        await session.commit()
    assert (await _run(factory, run.id)).status == TaskStatus.running


@pytest.mark.asyncio
async def test_continuing_a_run_being_deleted_after_naming_voices_is_409(
    authed_app, client, tmp_path,
):
    from tests.test_speaker_api import _FakeDiarizationBackend, _override_diarization_backend

    app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    await _marked(factory, run.id, TaskStatus.awaiting_input)
    _override_diarization_backend(app, _FakeDiarizationBackend())

    resp = await client.post(f"/api/tasks/{run.id}/speakers", json={
        "resolutions": [{
            "speaker_label": "SPEAKER_00", "action": "leave_anonymous",
            "add_fragment": False, "outcome": "left_anonymous",
        }],
        "continue_task": True,
    })

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == "being_deleted"
    assert (await _run(factory, run.id)).status == TaskStatus.awaiting_input


@pytest.mark.asyncio
async def test_the_delete_mark_survives_a_detected_language_write(authed_app, tmp_path):
    from vts.pipeline.context import PipelineContext

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    ctx = PipelineContext.__new__(PipelineContext)
    ctx.session_factory = factory

    real_get = Repo.get_task_by_id

    async def _get_then_mark(self, task_id):
        task = await real_get(self, task_id)
        async with factory() as other:
            stored = await other.get(Task, task_id)
            stored.options = {**stored.options, "delete_requested": True}
            await other.commit()
        return task

    import pytest as _pytest  # noqa: F401
    mp = _pytest.MonkeyPatch()
    mp.setattr(Repo, "get_task_by_id", _get_then_mark)
    try:
        await ctx.persist_detected_language(run.id, "german", 0.9)
    finally:
        mp.undo()

    stored = await _run(factory, run.id)
    assert stored.options["detected_language"] == "german"
    assert stored.options["delete_requested"] is True


# --- fix round 4 ---------------------------------------------------------------


async def _wait_until_blocked(factory, timeout: float = 5.0) -> None:
    """Return once some backend waits on a lock that is not granted."""
    import asyncio

    from sqlalchemy import text

    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        async with factory() as probe:
            waiting = await probe.scalar(text("select count(*) from pg_locks where not granted"))
        if waiting:
            return
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("nothing ever waited on a lock")
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_a_start_behind_a_run_being_finished_is_409_not_a_deadlock(authed_app, tmp_path):
    """A worker has written its run's status and is about to write the
    recording (the status sync). A start arriving meanwhile waits on the
    one-unfinished-run index; it must not hold the recording while it does,
    or the two deadlock. The index decides first: the start is refused."""
    import asyncio

    from sqlalchemy import text

    from vts.services.reprocess import RunInProgress

    _app, factory = authed_app
    root = tmp_path / "art"
    first, rec_id = await _seed(factory, root)
    async with factory() as session:
        (await session.get(Task, first)).status = TaskStatus.running
        await session.commit()

    worker = factory()
    await worker.execute(
        text("update tasks set status = 'failed' where id = :id"), {"id": first},
    )
    start = asyncio.ensure_future(
        _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    )
    try:
        await _wait_until_blocked(factory)
        await asyncio.wait_for(worker.execute(
            text("select id from recordings where id = :id for update"), {"id": rec_id},
        ), timeout=10)
        await worker.commit()
    finally:
        await worker.close()

    with pytest.raises(RunInProgress):
        await asyncio.wait_for(start, timeout=10)
    assert (await _run(factory, first)).status == TaskStatus.failed


def _manifest(root: Path, version_id: str) -> dict:
    return json.loads((root / "versions" / version_id / "manifest.json").read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_the_sweep_only_settles_a_pending_version_whose_run_exists(
    authed_app, tmp_path, monkeypatch,
):
    """The start committed, but settling its version failed: the run exists,
    so the moved files are the version's. The sweep moves nothing back and
    clears the flag."""
    from vts.services import reprocess
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)

    def _broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(reprocess, "settle_version", _broken)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    monkeypatch.undo()
    version_id = run.options["base_version"]
    assert _manifest(root, version_id)["pending_move"] is True
    live = _files(root)
    kept = _files(root / "versions" / version_id)
    assert "summary/final.md" in kept and "summary/final.md" not in live

    async with factory() as session:
        assert await recover_interrupted_starts(session) == 0

    assert _files(root) == live
    assert _files(root / "versions" / version_id) == {
        **kept, "manifest.json": (root / "versions" / version_id / "manifest.json").read_bytes(),
    }
    assert _manifest(root, version_id)["pending_move"] is False


@pytest.mark.asyncio
async def test_the_sweep_skips_a_start_in_flight(authed_app, tmp_path, monkeypatch):
    """A sweep that runs while a start is between its version and its commit
    leaves that start alone: the start holds the recording's row."""
    import asyncio

    from vts.services import reprocess
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    real_snapshot = reprocess.snapshot_version
    swept: list[int] = []

    async def _snapshot_then_sweep(*args, **kwargs):
        version_id = await real_snapshot(*args, **kwargs)
        async with factory() as other:
            swept.append(await asyncio.wait_for(recover_interrupted_starts(other), timeout=5))
        return version_id

    monkeypatch.setattr(reprocess, "snapshot_version", _snapshot_then_sweep)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))

    assert swept == [0]
    assert (await _run(factory, run.id)).status == TaskStatus.queued
    version_id = run.options["base_version"]
    assert [p.name for p in _versions(root)] == [version_id]
    assert "summary/final.md" in _files(root / "versions" / version_id)
    assert _manifest(root, version_id)["pending_move"] is False


def test_undo_start_keeps_a_version_it_could_not_empty(tmp_path):
    """A failed start moves its files back; one whose place is taken stays in
    the version, and so does the version."""
    from vts.services.reprocess import _undo_start

    root = tmp_path / "art"
    version = root / "versions" / ".tmp-v1"
    _write(version, "summary/final.md", "old summary")
    _write(version, "outputs/transcript.txt", "old words")
    _write(root, "outputs/transcript.txt", "someone else's words")

    _undo_start(root, [version], ["summary/final.md", "outputs/transcript.txt"])

    assert (root / "summary/final.md").read_text(encoding="utf-8") == "old summary"
    assert (root / "outputs/transcript.txt").read_text(encoding="utf-8") == "someone else's words"
    assert (version / "outputs/transcript.txt").read_text(encoding="utf-8") == "old words"
    assert not (version / "summary/final.md").exists()


async def _start_unsettled(factory, rec_id, monkeypatch, start_stage: str = "prompts"):
    """A start whose version could not be settled after its commit."""
    from vts.services import reprocess

    def _broken(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(reprocess, "settle_version", _broken)
        return await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage(start_stage))


@pytest.mark.asyncio
async def test_a_completed_rerun_settles_its_base_version(
    authed_app, client, tmp_path, monkeypatch,
):
    """Settling failed after the start; the run completes and is deleted
    later. A later sweep must not take the base version's files out."""
    from vts.services.reprocess import on_rerun_completed, recover_interrupted_starts

    app, factory = authed_app
    app.state.redis = _RecordingRedis()
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start_unsettled(factory, rec_id, monkeypatch)
    version_id = run.options["base_version"]
    async with factory() as session:
        stored = await session.get(Task, run.id)
        stored.status = TaskStatus.completed
        await on_rerun_completed(session, stored)
        await session.commit()
    assert _manifest(root, version_id)["pending_move"] is False
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})
    assert resp.json()["results"] == {str(run.id): "deleted"}
    live = _files(root)
    kept = _files(root / "versions" / version_id)

    async with factory() as session:
        assert await recover_interrupted_starts(session) == 0

    assert _files(root) == live
    assert _files(root / "versions" / version_id) == kept


@pytest.mark.asyncio
async def test_deleting_a_rerun_settles_its_base_version(authed_app, client, tmp_path, monkeypatch):
    app, factory = authed_app
    app.state.redis = _RecordingRedis()
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start_unsettled(factory, rec_id, monkeypatch)
    version_id = run.options["base_version"]
    assert _manifest(root, version_id)["pending_move"] is True

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})

    assert resp.json()["results"] == {str(run.id): "deleted"}
    assert _manifest(root, version_id)["pending_move"] is False


@pytest.mark.asyncio
async def test_the_sweep_goes_on_past_a_recording_it_cannot_handle(
    authed_app, tmp_path, monkeypatch,
):
    from vts.services import reprocess
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app

    class _Crash(BaseException):
        pass

    def _publish(*args, **kwargs):
        raise _Crash()

    roots = {}
    for name in ("broken", "fine"):
        root = tmp_path / name
        rec_id = (await _seed(factory, root))[1]
        with monkeypatch.context() as patch:
            patch.setattr(reprocess, "publish_version", _publish)
            patch.setattr(reprocess, "_undo_start", lambda *args, **kwargs: None)
            with pytest.raises(_Crash):
                await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
        roots[name] = root
    (pending,) = (roots["broken"] / "versions").iterdir()
    manifest = json.loads((pending / "manifest.json").read_text(encoding="utf-8"))
    (pending / "manifest.json").write_text(
        json.dumps({**manifest, "run_id": "not-a-run-id"}), encoding="utf-8",
    )

    async with factory() as session:
        assert await recover_interrupted_starts(session) == 1

    assert (roots["fine"] / "summary/final.md").exists()
    assert not (roots["broken"] / "summary/final.md").exists()
    assert (pending / "summary/final.md").exists()


@pytest.mark.asyncio
@pytest.mark.real_startup_sweep
async def test_the_api_starts_without_waiting_for_the_sweep(monkeypatch):
    """The API's start-up sweep runs in the background: a database that does
    not answer must not keep the API from serving. It stops with the app."""
    import asyncio

    from vts.api.main import create_app

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _hangs(session) -> int:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return 0

    monkeypatch.setattr("vts.services.reprocess.recover_interrupted_starts", _hangs)
    app = create_app()
    lifespan = app.router.lifespan_context(app)

    await asyncio.wait_for(lifespan.__aenter__(), timeout=5)
    await asyncio.wait_for(started.wait(), timeout=5)
    await asyncio.wait_for(lifespan.__aexit__(None, None, None), timeout=5)

    assert cancelled.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "expected"), [
    (TaskStatus.completed, TaskStatus.completed),
    (TaskStatus.canceled, TaskStatus.failed),
])
async def test_a_failed_delete_on_reap_fails_only_a_run_the_worker_let_go(
    authed_app, tmp_path, monkeypatch, status, expected,
):
    """The run completed before the cancel landed and kept its delete mark;
    the delete then fails. The completed run stays completed and its
    recording complete. A run the cancel stopped is failed, so it is listed
    for the user to delete again."""
    from vts.api._helpers import recordings as recordings_helpers
    from vts.services.reprocess import on_rerun_completed
    from vts.worker.main import WorkerPool

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        stored = await session.get(Task, run.id)
        if status is TaskStatus.completed:
            await on_rerun_completed(session, stored)
            recording = await session.get(Recording, rec_id)
            recording.state = RecordingState.complete
        stored = await session.get(Task, run.id)
        stored.status = status
        await session.commit()
    await _marked(factory, run.id, status)
    state_before = (await _recording_state(factory, rec_id))["state"]

    async def _broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(recordings_helpers, "finish_requested_delete", _broken)
    monkeypatch.setattr("vts.worker.main.finish_requested_delete", _broken)
    bus = _ProcBus()
    pool = WorkerPool(session_factory=factory, bus=bus, processor=None, max_active=1)

    assert await pool._delete_if_requested(run.id) is True

    # A page that shows "Deleting…" learns that the run failed instead; one
    # whose run kept its status is told nothing.
    assert bus.events == ([] if status is TaskStatus.completed else [{
        "user_id": str(USER_ID), "task_id": str(run.id), "event": "task_status",
        "data": {"status": "failed", "recording_id": str(rec_id)},
    }])
    stored = await _run(factory, run.id)
    assert stored.status == expected
    assert stored.options["delete_requested"] is True
    assert (await _recording_state(factory, rec_id))["state"] == state_before


# --- stage-end cleanup: start-up sweeps ------------------------------------------


def _age(directory: Path, seconds: float) -> None:
    """Make a directory and everything in it look `seconds` old."""
    import os
    import time

    stamp = time.time() - seconds
    for path in [*directory.rglob("*"), directory]:
        os.utime(path, (stamp, stamp))


@pytest.mark.asyncio
async def test_the_sweep_removes_only_abandoned_temporary_versions(authed_app, tmp_path):
    """A snapshot that died while being built leaves `versions/.tmp-*`. The
    sweep removes one older than an hour that holds no moved files: without
    a manifest, or with one that moved nothing. A recent one, and one whose
    manifest lists files moved in that are still there, stay."""
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    versions = root / "versions"

    no_manifest = versions / ".tmp-005-20261201T000000"
    (no_manifest / "outputs").mkdir(parents=True)
    (no_manifest / "outputs/transcript.txt").write_text("half a copy", encoding="utf-8")
    _age(no_manifest, 2 * 3600)

    copied_only = versions / ".tmp-006-20261201T000000"
    (copied_only / "summary").mkdir(parents=True)
    (copied_only / "summary/final.md").write_text("a copy", encoding="utf-8")
    (copied_only / "manifest.json").write_text(json.dumps({
        "reason": "partial", "moved_in": [], "pending_move": False,
    }), encoding="utf-8")
    _age(copied_only, 2 * 3600)

    recent = versions / ".tmp-007-20261201T000000"
    (recent / "outputs").mkdir(parents=True)
    (recent / "outputs/transcript.txt").write_text("being copied", encoding="utf-8")
    _age(recent, 10 * 60)

    # Moved files of a start whose run exists: its run committed, so the
    # sweep publishes it (see the run_id test below).
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    holds_moved = versions / ".tmp-008-20261201T000000"
    (holds_moved / "summary").mkdir(parents=True)
    (holds_moved / "summary/moved.md").write_text("moved in", encoding="utf-8")
    (holds_moved / "manifest.json").write_text(json.dumps({
        "reason": "reprocess", "run_id": str(run.id),
        "moved_in": ["summary/moved.md"], "pending_move": True,
    }), encoding="utf-8")
    _age(holds_moved, 2 * 3600)

    # Its manifest no longer says pending and names no run that exists, but
    # it lists files moved in that are still there: kept all the same.
    settled_moved = versions / ".tmp-009-20261201T000000"
    (settled_moved / "outputs").mkdir(parents=True)
    (settled_moved / "outputs/audio_16k.wav").write_bytes(b"RIFF")
    (settled_moved / "manifest.json").write_text(json.dumps({
        "reason": "reprocess", "run_id": str(uuid.uuid4()),
        "moved_in": ["outputs/audio_16k.wav"], "pending_move": False,
    }), encoding="utf-8")
    _age(settled_moved, 2 * 3600)

    async with factory() as session:
        assert await recover_interrupted_starts(session) == 0

    left = sorted(p.name for p in versions.iterdir())
    assert left == sorted([
        run.options["base_version"], ".tmp-007-20261201T000000", "008-20261201T000000",
        ".tmp-009-20261201T000000",
    ])
    published = versions / "008-20261201T000000"
    assert (published / "summary/moved.md").read_text(encoding="utf-8") == "moved in"
    assert json.loads((published / "manifest.json").read_text(encoding="utf-8"))["pending_move"] is False
    assert (settled_moved / "outputs/audio_16k.wav").read_bytes() == b"RIFF"
    assert (recent / "outputs/transcript.txt").read_text(encoding="utf-8") == "being copied"


@pytest.mark.asyncio
async def test_the_sweep_reads_the_manifest_again_once_it_holds_the_recording(
    authed_app, tmp_path, monkeypatch,
):
    """Between the sweep's first read and its lock, the version was settled
    (its run committed and has since been deleted). The sweep must act on the
    manifest as it is under the lock: the version is history, not a crash to
    undo."""
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    version_id = run.options["base_version"]
    async with factory() as session:
        (await session.get(Recording, rec_id)).source_task_id = first_id
        await session.delete(await session.get(Task, run.id))
        await session.commit()
    manifest_path = root / "versions" / version_id / "manifest.json"
    settled = manifest_path.read_text(encoding="utf-8")
    live = _files(root)
    kept = _files(root / "versions" / version_id)
    # What the sweep reads first: the version still pending.
    manifest_path.write_text(
        json.dumps({**json.loads(settled), "pending_move": True}), encoding="utf-8",
    )

    async with factory() as session:
        real_scalar = session.scalar

        async def _scalar(statement, *args, **kwargs):
            if getattr(statement, "_for_update_arg", None) is not None:
                # Settled while the sweep waited for the row.
                manifest_path.write_text(settled, encoding="utf-8")
            return await real_scalar(statement, *args, **kwargs)

        monkeypatch.setattr(session, "scalar", _scalar)
        assert await recover_interrupted_starts(session) == 0

    assert _files(root) == live
    assert _files(root / "versions" / version_id) == kept


@pytest.mark.asyncio
async def test_a_failing_rollback_does_not_stop_the_sweep(authed_app, tmp_path, monkeypatch):
    """One version that cannot be handled, whose rollback raises as well,
    leaves the sweep going on to the next."""
    from vts.services import reprocess
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app
    root = tmp_path / "art"
    await _seed(factory, root)
    (root / "versions" / "001-a").mkdir(parents=True)
    (root / "versions" / "002-b").mkdir(parents=True)
    seen: list[str] = []

    async def _one(session, recording_id, root_dir, directory):
        seen.append(directory.name)
        if directory.name == "001-a":
            raise RuntimeError("broken version")
        return 1

    monkeypatch.setattr(reprocess, "_recover_interrupted_start", _one)
    async with factory() as session:
        async def _rollback():
            raise RuntimeError("connection lost")

        monkeypatch.setattr(session, "rollback", _rollback)
        assert await recover_interrupted_starts(session) == 1

    assert seen == ["001-a", "002-b"]


@pytest.mark.asyncio
async def test_worker_start_up_sweeps_are_bounded(authed_app, monkeypatch):
    """A sweep that hangs is given up after its time and logged; the next
    sweep still runs and the worker starts."""
    import asyncio
    import logging as logging_module

    from vts.worker import main as worker_main

    _app, factory = authed_app
    monkeypatch.setattr(worker_main, "SessionLocal", factory)
    monkeypatch.setattr(worker_main, "_START_UP_SWEEP_TIMEOUT_S", 0.2)
    ran: list[str] = []

    async def _hangs(session) -> int:
        ran.append("interrupted_starts")
        await asyncio.Event().wait()
        return 0

    async def _restores(session) -> list:
        ran.append("failed_reruns")
        return []

    monkeypatch.setattr(worker_main, "recover_interrupted_starts", _hangs)
    monkeypatch.setattr(worker_main, "recover_failed_reruns", _restores)

    requeued = await asyncio.wait_for(
        worker_main.recover_pending_tasks(logging_module.getLogger("test")), timeout=5,
    )

    assert requeued == []
    assert ran == ["interrupted_starts", "failed_reruns"]


@pytest.mark.asyncio
@pytest.mark.real_startup_sweep
async def test_a_failed_api_start_leaves_no_recovery_sweep_running(monkeypatch):
    """The sweep is created inside the try whose finally cancels it: a start
    that fails after it (here Redis) leaves nothing running."""
    import asyncio

    from vts.api import main as api_main
    from vts.api.main import create_app

    started = asyncio.Event()
    stopped = asyncio.Event()

    async def _hangs(session) -> int:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        return 0

    def _no_redis(url):
        raise RuntimeError("redis is down")

    monkeypatch.setattr("vts.services.reprocess.recover_interrupted_starts", _hangs)
    monkeypatch.setattr(api_main, "make_redis", _no_redis)
    app = create_app()
    lifespan = app.router.lifespan_context(app)

    with pytest.raises(RuntimeError, match="redis is down"):
        await asyncio.wait_for(lifespan.__aenter__(), timeout=5)
    # Give a leaked sweep the chance to start.
    await asyncio.sleep(0.2)

    assert not started.is_set() or stopped.is_set()


@pytest.mark.asyncio
async def test_the_sweep_publishes_a_temporary_version_whose_run_committed(authed_app, tmp_path):
    """A crash between a start's commit and its publish leaves `.tmp-*` with
    the only copy of the cleared rows (asr.json, decisions.json). Its run
    exists, so it is the run's base version: the sweep finishes the publish,
    never removes it, however old and whatever `moved_in` says."""
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    versions = root / "versions"
    stranded = versions / ".tmp-005-20261201T000000"
    stranded.mkdir(parents=True)
    (stranded / "asr.json").write_text('{"fields": [], "rows": [[1]]}', encoding="utf-8")
    (stranded / "decisions.json").write_text('[{"speaker_label": "SPEAKER_00"}]', encoding="utf-8")
    (stranded / "manifest.json").write_text(json.dumps({
        "reason": "reprocess", "run_id": str(run.id), "moved_in": [], "pending_move": False,
    }), encoding="utf-8")
    _age(stranded, 2 * 3600)

    async with factory() as session:
        assert await recover_interrupted_starts(session) == 0

    published = versions / "005-20261201T000000"
    assert not stranded.exists()
    assert (published / "asr.json").read_text(encoding="utf-8") == '{"fields": [], "rows": [[1]]}'
    assert (published / "decisions.json").read_text(encoding="utf-8") == '[{"speaker_label": "SPEAKER_00"}]'
    assert json.loads((published / "manifest.json").read_text(encoding="utf-8"))["run_id"] == str(run.id)


@pytest.mark.asyncio
async def test_a_failing_commit_does_not_stop_the_sweep(authed_app, tmp_path, monkeypatch):
    """The commit after one version fails: it is rolled back, not counted,
    and the sweep goes on to the next version."""
    from vts.services import reprocess
    from vts.services.reprocess import recover_interrupted_starts

    _app, factory = authed_app
    root = tmp_path / "art"
    await _seed(factory, root)
    (root / "versions" / "001-a").mkdir(parents=True)
    (root / "versions" / "002-b").mkdir(parents=True)
    seen: list[str] = []

    async def _one(session, recording_id, root_dir, directory):
        seen.append(directory.name)
        return 1

    monkeypatch.setattr(reprocess, "_recover_interrupted_start", _one)
    async with factory() as session:
        real_commit, real_rollback = session.commit, session.rollback
        calls: list[str] = []

        async def _commit():
            calls.append("commit")
            # The sweep's own first commit precedes the loop; the next one is
            # 001-a's.
            if calls.count("commit") == 2:
                raise RuntimeError("commit lost")
            return await real_commit()

        async def _rollback():
            calls.append("rollback")
            return await real_rollback()

        monkeypatch.setattr(session, "commit", _commit)
        monkeypatch.setattr(session, "rollback", _rollback)
        assert await recover_interrupted_starts(session) == 1

    assert seen == ["001-a", "002-b"]
    assert calls == ["commit", "commit", "rollback", "commit"]


@pytest.mark.asyncio
@pytest.mark.real_startup_sweep
async def test_a_failure_inside_the_api_lifespan_cancels_the_running_sweep(monkeypatch):
    """The sweep has started; then the app fails while serving, inside the
    lifespan's try: its finally cancels the sweep and the failure goes on."""
    import asyncio

    from vts.api.main import create_app

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _hangs(session) -> int:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return 0

    monkeypatch.setattr("vts.services.reprocess.recover_interrupted_starts", _hangs)
    app = create_app()
    lifespan = app.router.lifespan_context(app)
    await asyncio.wait_for(lifespan.__aenter__(), timeout=5)
    await asyncio.wait_for(started.wait(), timeout=5)

    failure = RuntimeError("serving failed")
    # The failure is not swallowed: returned as not suppressed, or raised
    # again (wrapped in a group by the MCP sub-app's task group).
    try:
        suppressed = await asyncio.wait_for(
            lifespan.__aexit__(RuntimeError, failure, None), timeout=5,
        )
    except BaseExceptionGroup as group:
        assert group.subgroup(lambda e: e is failure) is not None
    except RuntimeError as raised:
        assert raised is failure
    else:
        assert suppressed is False

    assert cancelled.is_set()


class _FlagRedis(_FakeRedis):
    """Keeps the pause and cancel flags, so the API's decisions read them.
    `drop_pause_after_reads`: the pause flag goes after that many reads, as
    when the worker honours the pause meanwhile."""

    def __init__(self, drop_pause_after_reads: int | None = None) -> None:
        self.store: dict[str, object] = {}
        self._drop_after = drop_pause_after_reads
        self.pause_reads = 0

    async def set(self, key, value, ex=None) -> None:
        self.store[key] = value

    async def delete(self, *keys) -> None:
        for key in keys:
            self.store.pop(key, None)

    async def exists(self, key) -> int:
        present = int(key in self.store)
        if key.endswith(":pause"):
            self.pause_reads += 1
            if self._drop_after is not None and self.pause_reads >= self._drop_after:
                self.store.pop(key, None)
        return present

    def pause_flag(self, run_id) -> bool:
        return any(key.endswith(f"task:{run_id}:pause") for key in self.store)

    def drop_pause(self, run_id) -> None:
        for key in [k for k in self.store if k.endswith(f"task:{run_id}:pause")]:
            del self.store[key]


@pytest.mark.asyncio
async def test_deleting_a_rerun_paused_while_its_worker_holds_it_is_left_to_the_worker(
    authed_app, client, tmp_path,
):
    app, factory = authed_app
    redis = _FlagRedis()
    app.state.redis = redis
    root = tmp_path / "art"
    _first, rec_id, before = await _seen_listed_seed(factory, root)
    run_id = await _rerun_the_worker_holds(factory, root, rec_id)
    paused = await client.post("/api/tasks/pause", json={"task_ids": [str(run_id)]})
    assert paused.json()["results"] == {str(run_id): "paused"}
    assert redis.pause_flag(run_id) is True
    files_paused = _files(root)

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    assert resp.json()["results"] == {str(run_id): "deleting"}
    assert _files(root) == files_paused
    run = await _run(factory, run_id)
    assert run.status == TaskStatus.paused
    assert run.options["delete_requested"] is True
    # The worker honours the pause (the flag goes) and lets go of the run.
    redis.drop_pause(run_id)
    await _reap(factory, run_id)
    assert await _run(factory, run_id) is None
    assert _files(root) == before["files"]
    assert await _recording_state(factory, rec_id) == before["recording"]


@pytest.mark.asyncio
async def test_pausing_a_queued_rerun_leaves_no_pause_flag_and_its_delete_is_immediate(
    authed_app, client, tmp_path,
):
    app, factory = authed_app
    redis = _FlagRedis()
    app.state.redis = redis
    root = tmp_path / "art"
    _first, rec_id, before = await _seen_listed_seed(factory, root)
    run = await _start(factory, rec_id, options=dict(BASE_OPTIONS), start_stage=_stage("prompts"))

    paused = await client.post("/api/tasks/pause", json={"task_ids": [str(run.id)]})

    assert paused.json()["results"] == {str(run.id): "paused"}
    assert (await _run(factory, run.id)).status == TaskStatus.paused
    # No worker holds a queued run, so nothing would ever clear the flag.
    assert redis.pause_flag(run.id) is False
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})
    assert resp.json()["results"] == {str(run.id): "deleted"}
    assert await _run(factory, run.id) is None
    assert _files(root) == before["files"]


@pytest.mark.asyncio
async def test_a_paused_rerun_the_worker_lets_go_of_meanwhile_is_deleted_at_once(
    authed_app, client, tmp_path,
):
    """The delete reads the pause flag, marks the run; the worker honours the
    pause and reaps the run before the mark is committed, so the reap sees no
    mark. The delete reads the flag again after its commit and finishes."""
    app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id, before = await _seen_listed_seed(factory, root)
    run_id = await _rerun_the_worker_holds(factory, root, rec_id)
    redis = _FlagRedis()
    app.state.redis = redis
    await client.post("/api/tasks/pause", json={"task_ids": [str(run_id)]})
    redis.pause_reads = 0
    redis._drop_after = 1

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    assert resp.json()["results"] == {str(run_id): "deleted"}
    assert await _run(factory, run_id) is None
    assert _files(root) == before["files"]
    assert await _recording_state(factory, rec_id) == before["recording"]


# --- final fix wave: archive against start and Retry ---------------------------


async def _archive(factory, rec_id, *, commit_after=None):
    """`archive_recording`, locks first, in its own session; commits after `commit_after`
    (an awaitable) when given. Returns the outcome's status."""
    from vts.api._helpers.recordings import archive_recording, lock_for_archive

    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        await lock_for_archive(session, Repo(session), [recording])
        outcome = await archive_recording(session, Repo(session), recording)
        if commit_after is not None:
            await commit_after
        await session.commit()
        return outcome.status


@pytest.mark.asyncio
async def test_an_archive_behind_a_retry_waits_and_finds_the_run_queued(
    authed_app, tmp_path, monkeypatch,
):
    """Retry holds the parked run (task first, then the recording). An archive
    arriving meanwhile must wait for it, then see the run queued and refuse;
    it must neither deadlock with it nor archive the recording under it."""
    import asyncio

    from vts.services.reprocess import on_rerun_retry

    factory, root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    retry = factory()
    try:
        locked = await Repo(retry).lock_task(run_id)
        archive = asyncio.ensure_future(_archive(factory, rec_id))
        await _wait_until_blocked(factory)
        await on_rerun_retry(retry, locked)
        await Repo(retry).set_task_status(locked, TaskStatus.queued)
        await asyncio.wait_for(retry.commit(), timeout=10)
    finally:
        await retry.close()

    assert await asyncio.wait_for(archive, timeout=10) == "in_progress"
    assert (await _run(factory, run_id)).status == TaskStatus.queued
    async with factory() as session:
        assert (await session.get(Recording, rec_id)).archived_at is None
    assert (root / "media/video.mkv").exists()


@pytest.mark.asyncio
async def test_an_archive_during_a_start_waits_and_finds_the_run(authed_app, tmp_path, monkeypatch):
    """A start is building its base version; an archive arriving meanwhile
    must not strip the directory under it: it waits and refuses."""
    import asyncio

    import vts.services.reprocess as reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    in_snapshot = asyncio.Event()
    go = asyncio.Event()
    real_snapshot = reprocess.snapshot_version

    async def _held_snapshot(*args, **kwargs):
        in_snapshot.set()
        await go.wait()
        return await real_snapshot(*args, **kwargs)

    monkeypatch.setattr(reprocess, "snapshot_version", _held_snapshot)
    start = asyncio.ensure_future(
        _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    )
    await asyncio.wait_for(in_snapshot.wait(), timeout=10)
    archive = asyncio.ensure_future(_archive(factory, rec_id))
    await asyncio.wait({archive}, timeout=1)
    go.set()
    run = await asyncio.wait_for(start, timeout=10)

    assert await asyncio.wait_for(archive, timeout=10) == "in_progress"
    assert (await _run(factory, run.id)).status == TaskStatus.queued
    async with factory() as session:
        assert (await session.get(Recording, rec_id)).archived_at is None
    assert (root / "media/video.mkv").exists()


@pytest.mark.asyncio
async def test_a_start_behind_an_archive_is_refused_and_leaves_nothing(
    authed_app, tmp_path, monkeypatch,
):
    """A start has passed its checks; an archive commits before the start
    holds the recording. The start must see the recording archived and undo
    itself: no run, no version."""
    import asyncio

    from vts.db.repo import Repo as RepoClass
    from vts.services.reprocess import ReprocessRefused

    _app, factory = authed_app
    root = tmp_path / "art"
    first, rec_id = await _seed(factory, root)
    checked = asyncio.Event()
    archived = asyncio.Event()
    real_create = RepoClass.create_task_for_recording

    async def _create_after_the_archive(self, *args, **kwargs):
        checked.set()
        await archived.wait()
        return await real_create(self, *args, **kwargs)

    monkeypatch.setattr(RepoClass, "create_task_for_recording", _create_after_the_archive)
    start = asyncio.ensure_future(
        _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    )
    await asyncio.wait_for(checked.wait(), timeout=10)
    async def _commit_once_the_start_waits():
        archived.set()
        await _wait_until_blocked(factory)

    assert await _archive(factory, rec_id, commit_after=_commit_once_the_start_waits()) == "archived"

    with pytest.raises(ReprocessRefused) as refused:
        await asyncio.wait_for(start, timeout=10)
    assert (refused.value.status_code, refused.value.reason) == (409, "archived")
    async with factory() as session:
        runs = (await session.scalars(select(Task.id).where(Task.recording_id == rec_id))).all()
    assert runs == [first]
    assert _versions(root) == []


async def _start_with_a_failing_commit(factory, rec_id, *, committed: bool):
    """A start from Transcription whose commit raises, once: after the server
    committed (`committed`), or before. Returns the raised error's message."""
    from vts.services.reprocess import start_reprocess
    from tests.test_reprocess_start import _Bus

    async with factory() as session:
        real_commit = session.commit
        calls = {"n": 0}

        async def failing_commit():
            calls["n"] += 1
            if calls["n"] == 1:
                if committed:
                    await real_commit()
                raise ConnectionError("connection lost during commit")
            await real_commit()

        session.commit = failing_commit
        with pytest.raises(ConnectionError) as raised:
            await start_reprocess(
                session, _Bus(), user_id=USER_ID, recording_id=rec_id,
                options={**BASE_OPTIONS, "language": "de"},
                start_stage=_stage("transcription"), resend=True,
            )
        return str(raised.value)


@pytest.mark.asyncio
async def test_a_start_whose_commit_raised_after_committing_keeps_its_version(
    authed_app, tmp_path,
):
    """The run committed; only the answer was lost. Its base version holds
    the only copy of what the start cleared (the ASR rows and bindings are in
    no other place): it must stay, published and settled."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    before = _files(root)

    assert await _start_with_a_failing_commit(factory, rec_id, committed=True) == (
        "connection lost during commit"
    )

    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        run = await session.get(Task, recording.source_task_id)
        assert run.status == TaskStatus.queued
        version_id = run.options["base_version"]
        assert await session.scalar(
            select(func.count()).select_from(AsrSegment).where(AsrSegment.recording_id == rec_id)
        ) == 0
    manifest = _manifest(root, version_id)
    assert manifest["pending_move"] is False
    assert [p.name for p in _versions(root)] == [version_id]
    assert len(json.loads((root / "versions" / version_id / "asr.json").read_text())["rows"]) == 3
    for rel in manifest["moved_in"]:
        assert (root / "versions" / version_id / rel).read_bytes() == before[rel]
        assert (root / rel).exists() is False


@pytest.mark.asyncio
async def test_a_start_whose_commit_raised_without_committing_is_undone(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    first, rec_id = await _seed(factory, root)
    before = _files(root)

    await _start_with_a_failing_commit(factory, rec_id, committed=False)

    assert _files(root) == before
    assert _versions(root) == []
    assert [p.name for p in (root / "versions").iterdir()] == []
    async with factory() as session:
        runs = (await session.scalars(select(Task.id).where(Task.recording_id == rec_id))).all()
        assert runs == [first]
        assert (await session.get(Recording, rec_id)).source_task_id == first


@pytest.mark.asyncio
async def test_a_failing_restore_with_an_unreadable_base_leaves_the_recording_incomplete(
    authed_app, tmp_path, monkeypatch,
):
    from vts.services import reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    (root / "versions" / run.options["base_version"] / "manifest.json").write_text("{broken")
    calls = _Calls()
    _install_steps(monkeypatch, factory, root, rec_id, calls, ["summarize_final"])

    async def _broken_restore(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(reprocess, "restore_version", _broken_restore)
    proc = _processor(factory, tmp_path, monkeypatch)
    await proc.process_task(run.id)

    assert (await _run(factory, run.id)).status == TaskStatus.failed
    assert (await _recording_state(factory, rec_id))["state"] == RecordingState.incomplete


@pytest.mark.asyncio
@pytest.mark.usefixtures("copies_leave_the_loop_free")
async def test_deleting_a_parked_rerun_after_a_retry_whose_commit_failed_restores_the_files(
    authed_app, client, tmp_path, monkeypatch,
):
    """A Retry put the partial version's files back, then its commit failed:
    the rows rolled back (the run is parked, the recording shows its base)
    but the files are the partial's. Deleting the run puts the base's files
    back; the rows, a speaker named meanwhile included, stay as they are."""
    from vts.services.reprocess import on_rerun_retry

    factory, root, rec_id, run_id, before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    parked_files = _files(root)
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.title = "Renamed while failed"
        recording.title_is_custom = True
        await session.commit()
    expected = await _recording_state(factory, rec_id)
    rows = await _rows(factory, rec_id)
    async with factory() as session:
        await on_rerun_retry(session, await session.get(Task, run_id))
        await session.rollback()
    assert _files(root) != parked_files
    assert (await _run(factory, run_id)).options.get("base_restored") is True

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    assert resp.json()["results"] == {str(run_id): "deleted"}
    assert await _run(factory, run_id) is None
    assert _files(root) == parked_files
    assert await _recording_state(factory, rec_id) == expected
    assert await _rows(factory, rec_id) == rows


@pytest.mark.asyncio
async def test_a_delete_batch_locks_its_runs_in_id_order(authed_app, client, tmp_path, monkeypatch):
    """Two batches over the same runs in different orders must not deadlock:
    each locks the runs in id order, whatever order the request names them."""
    import vts.api.routers.tasks as tasks_router

    _app, factory = authed_app
    runs = []
    for name in ("one", "two"):
        _first, rec_id = await _seed(factory, tmp_path / name)
        run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
        runs.append(run.id)
    ordered = sorted(runs, key=str)
    locked: list[uuid.UUID] = []
    real_lock = tasks_router.lock_run_for_delete

    async def _recording_lock(session, run):
        locked.append(run.id)
        return await real_lock(session, run)

    monkeypatch.setattr(tasks_router, "lock_run_for_delete", _recording_lock)

    resp = await client.request(
        "DELETE", "/api/tasks", json={"task_ids": [str(r) for r in reversed(ordered)]},
    )

    assert resp.json()["results"] == {str(r): "deleted" for r in runs}
    assert locked == ordered + ordered


@pytest.mark.asyncio
async def test_deleting_a_parked_rerun_keeps_files_rewritten_while_it_was_parked(
    authed_app, client, tmp_path, monkeypatch,
):
    """Naming voices on the restored recording re-renders its transcript
    while the failed rerun waits. Deleting the rerun afterwards must not put
    the base version's transcript back over it: only a Retry that reached
    its swap and failed to commit leaves other files to undo."""
    factory, root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    _write(root, "outputs/transcript.txt", "original words, voices named")
    edited = _files(root)

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    assert resp.json()["results"] == {str(run_id): "deleted"}
    assert _files(root) == edited


# --- a batch of retries (vts-zyhw) ---------------------------------------------


async def _two_parked_reruns(authed_app, tmp_path, monkeypatch):
    """Two recordings, each with a parked rerun; ordered as a batch takes them
    (by id). Returns (factory, [(rec_id, run_id, root), …])."""
    parked = []
    for name in ("one", "two"):
        home = tmp_path / name
        home.mkdir()
        factory, root, rec_id, run_id, _before, _calls, _proc = (
            await _fail_a_rerun_from_transcription(authed_app, home, monkeypatch)
        )
        parked.append((rec_id, run_id, root))
    return factory, sorted(parked, key=lambda item: str(item[1]))


def _flags_redis(authed_app, run_ids):
    """A Redis that keeps flags, with every request flag up for the runs."""
    from tests.test_edit_lock import _CapturingRedis
    from vts.core.config import get_settings

    app, _factory = authed_app
    redis = app.state.redis = _CapturingRedis()
    prefix = get_settings().redis_prefix
    for run_id in run_ids:
        for flag in ("pause", "cancel"):
            redis.store[f"{prefix}task:{run_id}:{flag}"] = b"1"
    return redis, lambda run_id: sorted(
        key.rsplit(":", 1)[1] for key in redis.store if f":{run_id}:" in key
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("fails_at", ["restore", "commit"])
async def test_a_batch_retry_that_fails_on_one_run_keeps_the_others(
    authed_app, client, tmp_path, monkeypatch, fails_at,
):
    """The first run's files were swapped, then the second one failed: the
    first is queued with its own results, the second still failed under its
    previous version, files included, and each says so in the answer."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from vts.services import reprocess

    factory, [(rec_a, run_a, root_a), (rec_b, run_b, root_b)] = await _two_parked_reruns(
        authed_app, tmp_path, monkeypatch,
    )
    redis, flags = _flags_redis(authed_app, [run_a, run_b])
    shown_b = (_files(root_b), await _recording_state(factory, rec_b), await _rows(factory, rec_b))
    real_restore = reprocess.restore_version
    real_commit = AsyncSession.commit
    broken = {"now": False}

    async def _restore(session, recording, version_id, **kwargs):
        await real_restore(session, recording, version_id, **kwargs)
        if recording.id == rec_b:
            if fails_at == "restore":
                raise OSError("disk full")
            broken["now"] = True

    async def _commit(self):
        if broken["now"]:
            broken["now"] = False
            raise ConnectionError("database went away")
        await real_commit(self)

    monkeypatch.setattr(reprocess, "restore_version", _restore)
    monkeypatch.setattr(AsyncSession, "commit", _commit)

    resp = await client.post(
        "/api/tasks/resume", json={"task_ids": [str(run_b), str(run_a)]},
    )

    assert resp.status_code == 200
    assert resp.json()["results"] == {str(run_a): "queued", str(run_b): "error"}
    # The first: queued, its own results in rows and files.
    stored_a = await _run(factory, run_a)
    assert stored_a.status == TaskStatus.queued
    assert "base_restored" not in stored_a.options and "partial_version" not in stored_a.options
    assert (await _recording_state(factory, rec_a))["source_task_id"] == run_a
    assert (root_a / "outputs/transcript.txt").read_text() == "new words"
    # The second: as it was.
    stored_b = await _run(factory, run_b)
    assert stored_b.status == TaskStatus.failed
    assert stored_b.options["base_restored"] is True and stored_b.options["partial_version"]
    assert (root_b / "outputs/transcript.txt").read_text() == "original words"
    assert (
        _files(root_b), await _recording_state(factory, rec_b), await _rows(factory, rec_b),
    ) == shown_b
    # Only the queued run's requests are withdrawn, and only it is announced.
    # (Withdrawn just before the commit, so a failed commit has lost them.)
    assert flags(run_a) == []
    assert flags(run_b) == (["cancel", "pause"] if fails_at == "restore" else [])
    assert redis.status_events() == [
        (str(run_a), {"status": "queued", "recording_id": str(rec_a)}),
    ]
    assert redis.queue_notifies() == 1


@pytest.mark.asyncio
async def test_a_retry_whose_commit_raised_after_committing_is_reported_queued(
    authed_app, client, tmp_path, monkeypatch,
):
    from sqlalchemy.ext.asyncio import AsyncSession

    from vts.services import reprocess

    factory, root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    real_restore, real_commit = reprocess.restore_version, AsyncSession.commit
    broken = {"now": False}

    async def _restore(*args, **kwargs):
        await real_restore(*args, **kwargs)
        broken["now"] = True

    async def _commit(self):
        await real_commit(self)
        if broken["now"]:
            broken["now"] = False
            raise ConnectionError("connection lost during commit")

    monkeypatch.setattr(reprocess, "restore_version", _restore)
    monkeypatch.setattr(AsyncSession, "commit", _commit)

    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})

    assert resp.json()["results"] == {str(run_id): "queued"}
    assert (await _run(factory, run_id)).status == TaskStatus.queued
    assert (root / "outputs/transcript.txt").read_text() == "new words"


@pytest.mark.asyncio
@pytest.mark.parametrize("redis_down", [False, True])
async def test_a_run_whose_delete_failed_is_deleted_by_the_next_request(
    authed_app, client, tmp_path, monkeypatch, redis_down,
):
    """The user deletes a running rerun, the worker lets go and its delete
    fails: the run is failed, its mark kept. Deleting it again is not left to
    a worker, which holds nothing any more: the run goes at once, and the
    recording shows its base again. An unreachable Redis changes none of it."""
    from vts.worker.main import WorkerPool

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    files, shown = _files(root), await _recording_state(factory, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        (await session.get(Task, run.id)).status = TaskStatus.running
        await session.commit()
    body = {"task_ids": [str(run.id)]}
    first = await client.request("DELETE", "/api/tasks", json=body)
    assert first.json()["results"] == {str(run.id): "deleting"}

    async def _broken(*args, **kwargs):
        raise OSError("disk full")

    class _Bus(_ProcBus):
        async def publish_event(self, **kwargs) -> None:
            if redis_down:
                raise ConnectionError("redis is away")
            await super().publish_event(**kwargs)

    bus = _Bus()
    with monkeypatch.context() as broken:
        broken.setattr("vts.worker.main.finish_requested_delete", _broken)
        pool = WorkerPool(session_factory=factory, bus=bus, processor=None, max_active=1)
        assert await pool._delete_if_requested(run.id) is True
    assert [e["data"] for e in bus.events] == ([] if redis_down else [
        {"status": "failed", "recording_id": str(rec_id)},
    ])
    stored = await _run(factory, run.id)
    assert stored.status == TaskStatus.failed
    assert stored.options["delete_requested"] is True

    second = await client.request("DELETE", "/api/tasks", json=body)

    assert second.json()["results"] == {str(run.id): "deleted"}
    assert await _run(factory, run.id) is None
    after = await _recording_state(factory, rec_id)
    assert after["source_task_id"] == first_id
    assert after == shown
    assert _files(root) == files


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["first_run", "wakeup"])
async def test_a_redis_error_in_a_batch_resume_is_one_runs_own(
    authed_app, client, tmp_path, monkeypatch, broken,
):
    """The first run's requests could not be withdrawn: queued with its cancel
    flag up, the worker would cancel it unseen, so it is not queued, and its
    files are what they were. The next run is resumed. A wakeup that fails
    after the commits takes nothing back: the worker looks by itself."""
    factory, [(rec_a, run_a, root_a), (rec_b, run_b, root_b)] = await _two_parked_reruns(
        authed_app, tmp_path, monkeypatch,
    )
    redis, flags = _flags_redis(authed_app, [run_a, run_b])
    files_a = _files(root_a)
    real_delete, real_publish = redis.delete, redis.publish

    async def _delete(*keys):
        if broken == "first_run" and any(str(run_a) in key and key.endswith("cancel") for key in keys):
            raise ConnectionError("redis is away")
        await real_delete(*keys)

    async def _publish(channel, message):
        if broken == "wakeup":
            raise ConnectionError("redis is away")
        return await real_publish(channel, message)

    monkeypatch.setattr(redis, "delete", _delete)
    monkeypatch.setattr(redis, "publish", _publish)

    resp = await client.post(
        "/api/tasks/resume", json={"task_ids": [str(run_a), str(run_b)]},
    )

    assert resp.status_code == 200
    first = "error" if broken == "first_run" else "queued"
    assert resp.json()["results"] == {str(run_a): first, str(run_b): "queued"}
    stored_a, stored_b = await _run(factory, run_a), await _run(factory, run_b)
    assert stored_b.status == TaskStatus.queued
    assert (root_b / "outputs/transcript.txt").read_text() == "new words"
    assert flags(run_b) == []
    if broken == "wakeup":
        assert stored_a.status == TaskStatus.queued and flags(run_a) == []
        return
    assert stored_a.status == TaskStatus.failed
    assert stored_a.options["base_restored"] is True
    assert "cancel" in flags(run_a)
    assert _files(root_a) == files_a
    assert redis.status_events() == [
        (str(run_b), {"status": "queued", "recording_id": str(rec_b)}),
    ]
    assert redis.queue_notifies() == 1


# --- a failed Retry puts back exactly what it replaced ---------------------------


async def _parked_with_edits(authed_app, tmp_path, monkeypatch):
    """A parked rerun whose restored recording the user has worked on since:
    voices named, so the transcript differs from the base version's. Returns
    (factory, root, rec_id, run_id, files)."""
    factory, root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    _write(root, "outputs/transcript.txt", "original words, voices named")
    return factory, root, rec_id, run_id, _files(root)


async def _resume(client, run_id) -> str:
    resp = await client.post("/api/tasks/resume", json={"task_ids": [str(run_id)]})
    assert resp.status_code == 200, resp.text
    return resp.json()["results"][str(run_id)]


def _failing_restore(monkeypatch, *, swaps: bool):
    """Retry's restore of the partial version raises, once: after it swapped
    the files, or before."""
    from vts.services import reprocess

    real = reprocess.restore_version

    async def _restore(*args, **kwargs):
        monkeypatch.setattr(reprocess, "restore_version", real)
        if swaps:
            await real(*args, **kwargs)
        raise OSError("disk full")

    monkeypatch.setattr(reprocess, "restore_version", _restore)


@pytest.mark.asyncio
async def test_a_failed_retry_keeps_files_rewritten_while_parked(
    authed_app, client, tmp_path, monkeypatch,
):
    _factory, root, _rec, run_id, edited = await _parked_with_edits(
        authed_app, tmp_path, monkeypatch,
    )
    _failing_restore(monkeypatch, swaps=True)

    assert await _resume(client, run_id) == "error"
    assert _files(root) == edited

    # And it can still be retried: the run's own results come back.
    assert await _resume(client, run_id) == "queued"
    assert (root / "outputs/transcript.txt").read_text() == "new words"


@pytest.mark.asyncio
async def test_a_retry_that_failed_before_its_swap_touches_no_file(
    authed_app, client, tmp_path, monkeypatch,
):
    """An earlier Retry swapped, failed and was undone. The user went on
    working. The next Retry fails while still taking its own copy: nothing of
    the earlier one may be put back."""
    from vts.services import reprocess

    _factory, root, _rec, run_id, _edited = await _parked_with_edits(
        authed_app, tmp_path, monkeypatch,
    )
    _failing_restore(monkeypatch, swaps=True)
    assert await _resume(client, run_id) == "error"
    _write(root, "outputs/transcript.txt", "original words, voices named twice")
    later = _files(root)
    real_snapshot = reprocess.snapshot_version

    async def _no_snapshot(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(reprocess, "snapshot_version", _no_snapshot)
    assert await _resume(client, run_id) == "error"
    assert _files(root) == later
    monkeypatch.setattr(reprocess, "snapshot_version", real_snapshot)

    # Nor when it fails between its copy and the swap, nor on a delete after.
    _failing_restore(monkeypatch, swaps=False)
    assert await _resume(client, run_id) == "error"
    assert _files(root) == later
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})
    assert resp.json()["results"] == {str(run_id): "deleted"}
    assert _files(root) == later


@pytest.mark.asyncio
@pytest.mark.usefixtures("copies_leave_the_loop_free")
async def test_a_retry_after_one_that_died_mid_way_starts_from_the_original_files(
    authed_app, client, tmp_path, monkeypatch,
):
    """The process died after the swap, before the commit: the partial's
    files lie under the base's rows. The next Retry's own copy must be of the
    original files, so that its failure brings those back."""
    from vts.services.reprocess import on_rerun_retry

    factory, root, _rec, run_id, edited = await _parked_with_edits(
        authed_app, tmp_path, monkeypatch,
    )
    async with factory() as session:
        await on_rerun_retry(session, await session.get(Task, run_id))
        await session.rollback()
    assert _files(root) != edited

    _failing_restore(monkeypatch, swaps=True)
    assert await _resume(client, run_id) == "error"
    assert _files(root) == edited


@pytest.mark.asyncio
@pytest.mark.usefixtures("copies_leave_the_loop_free")
async def test_a_failed_edit_of_a_parked_run_puts_every_file_back(
    authed_app, tmp_path, monkeypatch,
):
    """The edit starts earlier than the run did, so it clears files the run's
    base version never held; then it fails."""
    from vts.services import reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    _write(root, "summary/final.md", "# partial")
    async with factory() as session:
        (await session.get(Task, run.id)).status = TaskStatus.failed
        await session.commit()
        await reprocess.on_rerun_failed(session, await session.get(Task, run.id))
    assert (await _run(factory, run.id)).options["base_restored"] is True
    _write(root, "outputs/transcript.txt", "original words, voices named")
    files, rows = _files(root), await _rows(factory, rec_id)
    real_clear = reprocess.clear_results_from_stage

    async def _clear_then_fail(*args, **kwargs):
        await real_clear(*args, **kwargs)
        raise RuntimeError("disk gone")

    monkeypatch.setattr(reprocess, "clear_results_from_stage", _clear_then_fail)
    async with factory() as session:
        with pytest.raises(RuntimeError):
            await reprocess.apply_edit(
                session, _ProcBus(), await session.get(Task, run.id),
                options={**BASE_OPTIONS, "language": "de"},
                start_stage=_stage("transcription"), resend=True,
            )

    assert _files(root) == files
    assert await _rows(factory, rec_id) == rows
    assert (await _run(factory, run.id)).options["base_restored"] is True


def _commit_after_the_swap(monkeypatch, then) -> None:
    """The first commit after Retry's restore goes through `then(session,
    real_commit)` instead."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from vts.services import reprocess

    real_restore, real_commit = reprocess.restore_version, AsyncSession.commit
    armed = {"now": False}

    async def _restore(*args, **kwargs):
        await real_restore(*args, **kwargs)
        armed["now"] = True

    async def _commit(self):
        if not armed["now"]:
            return await real_commit(self)
        armed["now"] = False
        await then(self, real_commit)

    monkeypatch.setattr(reprocess, "restore_version", _restore)
    monkeypatch.setattr(AsyncSession, "commit", _commit)


@pytest.mark.asyncio
async def test_a_resumed_run_a_worker_has_taken_already_is_reported_queued(
    authed_app, client, tmp_path, monkeypatch,
):
    """The commit went through though it raised, and a worker took the run
    before the database was asked: resumed all the same. The worker has
    announced `running`; `queued` after it would be wrong."""
    factory, root, _rec, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    redis, _flags = _flags_redis(authed_app, [run_id])

    async def _committed_and_taken(session, real_commit):
        await real_commit(session)
        async with factory() as other:
            (await other.get(Task, run_id)).status = TaskStatus.running
            await real_commit(other)
        raise ConnectionError("connection lost during commit")

    _commit_after_the_swap(monkeypatch, _committed_and_taken)

    assert await _resume(client, run_id) == "queued"
    assert (await _run(factory, run_id)).status == TaskStatus.running
    assert (root / "outputs/transcript.txt").read_text() == "new words"
    assert redis.status_events() == []


@pytest.mark.asyncio
async def test_a_retry_refused_after_its_swap_puts_the_files_back(
    authed_app, client, tmp_path, monkeypatch,
):
    from vts.services.reprocess import RunInProgress

    factory, root, _rec, run_id, edited = await _parked_with_edits(
        authed_app, tmp_path, monkeypatch,
    )

    async def _refused(session, real_commit):
        raise RunInProgress()

    _commit_after_the_swap(monkeypatch, _refused)

    assert await _resume(client, run_id) == "cannot_resume:run_in_progress"
    assert _files(root) == edited
    assert (await _run(factory, run_id)).options["base_restored"] is True


async def _parked_after_a_failed_retry(authed_app, client, tmp_path, monkeypatch):
    """The failure hook kept the partial results but could not restore the
    base; a Retry then swapped files and failed; the worker's next start
    finished the hook. Returns (factory, root, rec_id, run_id, before)."""
    from vts.services import reprocess

    _failing_restore(monkeypatch, swaps=False)
    factory, root, rec_id, run_id, before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    options = (await _run(factory, run_id)).options
    assert options["partial_version"] and "base_restored" not in options
    _failing_restore(monkeypatch, swaps=True)
    assert await _resume(client, run_id) == "error"

    async with factory() as session:
        assert await reprocess.recover_failed_reruns(session) == [run_id]
    parked = (await _run(factory, run_id)).options
    assert parked["base_restored"] is True
    assert parked["partial_version"] == options["partial_version"]
    return factory, root, rec_id, run_id, before


@pytest.mark.asyncio
async def test_a_retry_that_failed_before_the_run_was_parked_is_not_undone_by_a_delete(
    authed_app, client, tmp_path, monkeypatch,
):
    factory, root, rec_id, run_id, before = await _parked_after_a_failed_retry(
        authed_app, client, tmp_path, monkeypatch,
    )
    shown = _files(root)
    assert (root / "outputs/transcript.txt").read_text() == "original words"

    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run_id)]})

    assert resp.json()["results"] == {str(run_id): "deleted"}
    assert _files(root) == shown
    assert await _rows(factory, rec_id) == before["rows"]
    assert await _recording_state(factory, rec_id) == before["recording"]


@pytest.mark.asyncio
async def test_a_retry_that_failed_before_the_run_was_parked_is_not_undone_by_a_retry(
    authed_app, client, tmp_path, monkeypatch,
):
    """What the user changed while the run was parked is in the Retry's own
    version, not overwritten before it was copied."""
    _factory, root, _rec, run_id, _before = await _parked_after_a_failed_retry(
        authed_app, client, tmp_path, monkeypatch,
    )
    _write(root, "outputs/transcript.txt", "original words, voices named")

    assert await _resume(client, run_id) == "queued"

    kept = [
        (version / "outputs/transcript.txt").read_text()
        for version in _versions(root)
        if _manifest(root, version.name)["reason"] == f"retry-{run_id}"
    ]
    # The one that failed took the run's own results, still in place then.
    assert sorted(kept) == ["new words", "original words, voices named"]
    assert (root / "outputs/transcript.txt").read_text() == "new words"


@pytest.mark.asyncio
async def test_parking_a_run_clears_a_swap_mark_left_before(
    authed_app, client, tmp_path, monkeypatch,
):
    """A mark on a version from before the run was parked says nothing about
    a Retry of the parked run."""
    from vts.services import reprocess
    from vts.services.recording_versions import annotate_version

    _failing_restore(monkeypatch, swaps=False)
    factory, root, rec_id, run_id, _before, _calls, _proc = await _fail_a_rerun_from_transcription(
        authed_app, tmp_path, monkeypatch,
    )
    partial = (await _run(factory, run_id)).options["partial_version"]
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        kept = await reprocess.snapshot_version(
            session, recording, reason=f"retry-{run_id}", include_asr=False,
        )
        annotate_version(recording, kept, swapped_for=partial)
        await session.commit()
        assert await reprocess.recover_failed_reruns(session) == [run_id]

    assert _manifest(root, kept)["swapped_for"] is None


# --- a resume that fails keeps the pause a worker still has to honour ------------


async def _pausing_run(factory, root) -> uuid.UUID:
    """A run the user paused while its worker is still on a step."""
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        (await session.get(Task, run.id)).status = TaskStatus.paused
        await session.commit()
    return run.id


@pytest.mark.asyncio
@pytest.mark.parametrize("broken, left", [
    ("commit", ["pause"]), ("refused", ["pause"]), ("committed", []), ("not_pausing", []),
])
async def test_a_resume_whose_commit_failed_raises_the_pause_flag_again(
    authed_app, client, tmp_path, monkeypatch, broken, left,
):
    """The worker reads the flag, not the status: without it the paused run
    would go on, and a delete or an edit would act under its hands."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from vts.services.reprocess import RunInProgress

    _app, factory = authed_app
    run_id = await _pausing_run(factory, tmp_path / "art")
    redis, flags = _flags_redis(authed_app, [run_id] if broken != "not_pausing" else [])
    for key in [k for k in redis.store if k.endswith(":cancel")]:
        del redis.store[key]
    real_delete, real_commit = redis.delete, AsyncSession.commit
    armed = {"now": False}

    async def _delete(*keys):
        await real_delete(*keys)
        armed["now"] = any(key.endswith(":pause") for key in keys)

    async def _commit(self):
        if not armed["now"]:
            return await real_commit(self)
        armed["now"] = False
        if broken == "refused":
            raise RunInProgress()
        if broken == "committed":
            await real_commit(self)
        raise ConnectionError("database went away")

    monkeypatch.setattr(redis, "delete", _delete)
    monkeypatch.setattr(AsyncSession, "commit", _commit)

    result = await _resume(client, run_id)

    assert result == {
        "refused": "cannot_resume:run_in_progress", "committed": "queued",
    }.get(broken, "error")
    status = (await _run(factory, run_id)).status
    # The flag said a worker still has the run, so it goes on running.
    assert status == (TaskStatus.running if broken == "committed" else TaskStatus.paused)
    assert flags(run_id) == left


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["a second delete", "the worker's start"])
async def test_a_delete_that_ended_after_the_files_were_back_is_finished(
    authed_app, client, tmp_path, monkeypatch, by,
):
    """The base's files are back and the delete never commits (a full disk,
    the process ended). The run must not go on over them as if they were its
    own; the next delete, or the worker's start, takes it away (vts-isid)."""
    from vts.api._helpers.recordings import finish_requested_deletes
    from vts.services import reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    files, shown = _files(root), await _recording_state(factory, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        (await session.get(Task, run.id)).status = TaskStatus.paused
        await session.commit()
    _write(root, "outputs/transcript.txt", "of the rerun")
    real = reprocess.restore_version

    async def _restore_and_fail(*args, **kwargs):
        await real(*args, **kwargs)
        raise OSError("the process ended")

    body = {"task_ids": [str(run.id)]}
    with monkeypatch.context() as broken:
        broken.setattr(reprocess, "restore_version", _restore_and_fail)
        with pytest.raises(OSError):
            await client.request("DELETE", "/api/tasks", json=body)

    # Failed: what the pages offer to delete again.
    assert (await _run(factory, run.id)).status == TaskStatus.failed
    assert await _resume(client, run.id) == "cannot_resume:being_deleted"
    if by == "a second delete":
        again = await client.request("DELETE", "/api/tasks", json=body)
        assert again.json()["results"] == {str(run.id): "deleted"}
    else:
        async with factory() as session:
            assert len(await finish_requested_deletes(session)) == 1
    assert await _run(factory, run.id) is None
    assert _files(root) == files
    assert await _recording_state(factory, rec_id) == shown


@pytest.mark.asyncio
async def test_a_failed_delete_does_not_keep_the_rest_of_the_batch(
    authed_app, client, tmp_path, monkeypatch,
):
    from vts.services import reprocess

    _app, factory = authed_app
    runs, roots = {}, {}
    for name in ("a", "b"):
        roots[name] = tmp_path / name
        _first, rec_id = await _seed(factory, roots[name])
        runs[name] = await _start(
            factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"),
        )
    real = reprocess.restore_version

    async def _restore(session, recording, *args, **kwargs):
        if recording.artifact_dir == str(roots["a"]):
            raise OSError("disk full")
        await real(session, recording, *args, **kwargs)

    monkeypatch.setattr(reprocess, "restore_version", _restore)
    with pytest.raises(OSError):
        await client.request("DELETE", "/api/tasks", json={
            "task_ids": [str(run.id) for run in runs.values()],
        })

    assert await _run(factory, runs["a"].id) is not None
    assert await _run(factory, runs["b"].id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_a_canceled_rerun_is_deleted_next_to_a_newer_unfinished_one(
    authed_app, client, tmp_path, monkeypatch, fails,
):
    """A canceled run is no unfinished one, so a newer run may be. The delete
    must not make it a second one (uq_tasks_one_unfinished_run), and what the
    newer run has is left alone. A delete that fails leaves it canceled."""
    from vts.services import reprocess

    app, factory = authed_app
    app.state.redis = redis = _RecordingRedis()
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    old = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        (await session.get(Task, old.id)).status = TaskStatus.canceled
        await session.commit()
    new = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    _write(root, "outputs/transcript.txt", "of the newer run")
    files, shown = _files(root), await _recording_state(factory, rec_id)
    body = {"task_ids": [str(old.id)]}

    if fails:
        async def _fail(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr("vts.api._helpers.recordings.delete_task", _fail)
        with pytest.raises(OSError):
            await client.request("DELETE", "/api/tasks", json=body)
        assert (await _run(factory, old.id)).status == TaskStatus.canceled
        assert [
            message["data"]["status"] for _channel, message in redis.published
            if message.get("event") == "task_status"
        ] == ["canceled"]
    else:
        resp = await client.request("DELETE", "/api/tasks", json=body)
        assert (resp.status_code, resp.json()["results"]) == (200, {str(old.id): "deleted"})
        assert await _run(factory, old.id) is None

    assert (await _run(factory, new.id)).status == TaskStatus.queued
    assert _files(root) == files
    assert await _recording_state(factory, rec_id) == shown
    assert reprocess.is_rerun(await _run(factory, new.id))


@pytest.mark.asyncio
async def test_a_delete_goes_on_when_the_cancel_request_cannot_be_sent(
    authed_app, client, tmp_path, monkeypatch,
):
    """Redis is away after the delete's mark is committed. No worker holds the
    run, so nobody waits for that request: the delete must not stop half way."""
    from vts.services.redis_bus import RedisBus

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    files, shown = _files(root), await _recording_state(factory, rec_id)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))

    async def _away(self, task_id):
        raise ConnectionError("redis is away")

    monkeypatch.setattr(RedisBus, "request_cancel", _away)
    resp = await client.request("DELETE", "/api/tasks", json={"task_ids": [str(run.id)]})

    assert (resp.status_code, resp.json()["results"]) == (200, {str(run.id): "deleted"})
    assert await _run(factory, run.id) is None
    assert _files(root) == files
    assert await _recording_state(factory, rec_id) == shown


@pytest.mark.asyncio
async def test_a_delete_a_worker_could_not_be_told_of_is_accepted_and_finished(
    authed_app, client, tmp_path, monkeypatch,
):
    """A worker holds one of the runs and Redis takes no cancel. The committed
    mark is enough: the worker finishes the delete with Redis still away, so
    the page is not shown an error."""
    import vts.worker.main as main_mod
    from vts.services.redis_bus import RedisBus

    _app, factory = authed_app
    runs = {}
    for name in ("held", "free"):
        _first, rec_id = await _seed(factory, tmp_path / name)
        runs[name] = await _start(
            factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"),
        )
    async with factory() as session:
        (await session.get(Task, runs["held"].id)).status = TaskStatus.running
        await session.commit()

    async def _away(self, task_id):
        raise ConnectionError("redis is away")

    monkeypatch.setattr(RedisBus, "request_cancel", _away)
    resp = await client.request("DELETE", "/api/tasks", json={
        "task_ids": [str(run.id) for run in runs.values()],
    })
    assert (resp.status_code, resp.json()["results"]) == (200, {
        str(runs["held"].id): "deleting", str(runs["free"].id): "deleted",
    })
    assert await _run(factory, runs["free"].id) is None
    assert (await _run(factory, runs["held"].id)).options["delete_requested"]

    class _AwayBus:
        async def _refuse(self, *args, **kwargs):
            raise RedisConnectionError("redis is away")

        is_cancel_requested = is_pause_requested = _refuse
        clear_cancel_request = clear_pause_request = publish_event = _refuse

    interrupted = asyncio.Event()

    async def _step(_task_id) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            interrupted.set()

    pool = main_mod.WorkerPool(
        session_factory=factory, bus=_AwayBus(), processor=None, max_active=1,
    )
    pool._active[runs["held"].id] = asyncio.create_task(_step(runs["held"].id))
    for _ in range(100):
        await pool.tick()
        if not pool.active_count:
            break
        await asyncio.sleep(0.01)
    assert interrupted.is_set()
    assert await _run(factory, runs["held"].id) is None
