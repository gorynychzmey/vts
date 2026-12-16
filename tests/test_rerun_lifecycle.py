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

import contextlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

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


def _install_steps(monkeypatch, factory, root: Path, rec_id, calls: _Calls, steps: list[str]):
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
        return _Final() if name == "summarize_final" else resolve_step(name)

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


async def _fail_a_rerun_from_transcription(authed_app, tmp_path, monkeypatch):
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
        ["transcribe_segments", "merge_transcript", "summarize_final"],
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
async def test_continuing_a_parked_rerun_after_naming_voices_is_409(
    authed_app, client, tmp_path, monkeypatch,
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
        "continue_task": True,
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
    assert (await _recording_state(factory, rec_id))["state"] == RecordingState.processing

    monkeypatch.setattr(reprocess, "restore_version", real_restore)
    async with factory() as session:
        assert await recover_failed_reruns(session) == [run.id]
    assert await _recording_state(factory, rec_id) == before
