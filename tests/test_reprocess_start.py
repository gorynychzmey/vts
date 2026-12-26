"""Starting a reprocessing run of a finished recording (vts-6ybt).

A reprocess is a new run of the same recording that starts from a chosen
stage. Before it replaces anything, the recording's current results go into a
version; the files of the start stage and every later one are removed; the
steps of the earlier stages are inserted as completed, so the worker skips
them; and the recording follows the new run.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from tests.conftest import _TEST_USER_ID
from vts.db.models import (
    AsrSegment,
    MatchDecision,
    Prompt,
    Recording,
    RecordingState,
    Step,
    StepStatus,
    Task,
    TaskStatus,
    TranscriptChunk,
    User,
)
from vts.db.repo import Repo

USER_ID = uuid.UUID(_TEST_USER_ID)
OTHER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000c3")
MEMO = "6f1d2c3b-0000-4000-8000-000000000001"
NOTE = "6f1d2c3b-0000-4000-8000-000000000002"
KEPT = "kept from the previous version"
LLM_MODEL = "test-model"

BASE_OPTIONS = {
    "language": None,
    "audio_only": False,
    "transcript": True,
    "diarize": True,
    "speaker_no_manual_stop": False,
    "prompts": [{"source": "system", "id": "summary"}, {"source": "user", "id": MEMO}],
    "delivery": [],
}

# The pipeline's head in order, written out rather than imported: the test
# states what a run from Prompts must have kept.
HEAD_STEPS = [
    "download", "extract_audio", "trim_initial_silence", "segment_audio",
    "detect_language", "transcribe_segments", "diarize", "merge_transcript",
    "prepare_llama_model", "match_speakers", "prepare_summary_chunks",
    "summarize_windows", "pack_window_notes",
]
DOWNLOAD_STEPS = ["download", "extract_audio", "trim_initial_silence", "segment_audio"]


class _FakeRedis:
    async def get(self, key):
        return None

    async def set(self, key, value, ex=None) -> None:
        return None

    async def setex(self, key, ttl, value) -> None:
        return None

    async def delete(self, *keys) -> None:
        return None

    async def exists(self, *keys) -> int:
        return 0

    async def publish(self, *args, **_kwargs) -> None:
        return None


@pytest.fixture(autouse=True)
def _wire_redis(request):
    if "authed_app" not in request.fixturenames:
        return
    app, _factory = request.getfixturevalue("authed_app")
    app.state.redis = _FakeRedis()


class _Bus:
    def __init__(self) -> None:
        self.queued = 0
        self.events: list[dict] = []

    async def notify_queued(self) -> None:
        self.queued += 1

    async def publish_event(self, **kwargs) -> None:
        self.events.append(kwargs)


def _write(root: Path, rel: str, content: str | bytes) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _finished_dir(root: Path) -> None:
    """What a finished run leaves behind: the segment WAVs are gone (merge
    removes them), the trimmed audio and every marker stay."""
    _write(root, "media/video.mkv", b"video")
    _write(root, "media/audio.original.m4a", b"audio")
    _write(root, "media/audio_16k_trimmed.wav", b"trimmed")
    _write(root, "outputs/audio_preprocess.json", json.dumps({"trimmed_seconds": 1.5}))
    _write(root, "outputs/segments_manifest.json", json.dumps({"segments": [
        {"segment_index": 0, "file": "seg_000.wav"},
        {"segment_index": 1, "file": "seg_001.wav"},
    ]}))
    (root / "segments").mkdir(parents=True, exist_ok=True)
    _write(root, "outputs/language_detection.json", json.dumps({"language": "ru"}))
    _write(root, "asr/segments_raw.json", json.dumps({"segments": []}))
    _write(root, "outputs/diarization.json", json.dumps({"segments": []}))
    _write(root, "outputs/speaker_previews.json", "{}")
    _write(root, "outputs/preview_SPEAKER_00_0.wav", b"clip")
    _write(root, "outputs/transcript.json", json.dumps({"entries": [
        {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00", "text": "original words"},
    ]}))
    _write(root, "outputs/transcript.txt", "original words")
    _write(root, "outputs/speaker_matches.json", "{}")
    _write(root, "outputs/llama_model_ready.json", json.dumps({"model": LLM_MODEL}))
    _write(root, "summary/chunks.json", json.dumps({"chunks": [], "diarized": True}))
    _write(root, "summary/windows.json", json.dumps({"windows": []}))
    _write(root, "summary/packed_notes.json", "{}")
    _write(root, "summary/window_01.txt", "window one")
    _write(root, "outputs/summary_chunks.json", "{}")
    _write(root, "outputs/window_summaries.json", "{}")
    _write(root, "outputs/redacted_transcript.txt", "redacted")
    _write(root, "summary/final.md", "# summary")
    _write(root, "summary/final.json", '{"raw": "# summary"}')
    _write(root, "outputs/summary.md", "# summary")
    _write(root, "outputs/summary.json", '{"raw": "# summary"}')
    _write(root, f"summary/results/user__{MEMO}.md", "memo")
    _write(root, f"summary/results/user__{MEMO}.json", '{"raw": "memo"}')
    _write(root, "logs/task.log", "first run log\n")


async def _seed(
    factory, root: Path, *, user_id: uuid.UUID = USER_ID, run_options: dict | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    """A finished recording with its first run, files, ASR rows, a speaker
    binding and a search chunk. Returns (first run id, recording id)."""
    _finished_dir(root)
    async with factory() as session:
        if await session.get(User, user_id) is None:
            session.add(User(id=user_id, username=f"u-{user_id.hex[:6]}"))
            await session.flush()
        for prompt_id, name in ((MEMO, "Memo"), (NOTE, "Note")):
            if await session.get(Prompt, uuid.UUID(prompt_id)) is None:
                session.add(Prompt(
                    id=uuid.UUID(prompt_id), user_id=user_id, name=name, system_prompt=name,
                ))
        await session.flush()
        repo = Repo(session)
        task = await repo.create_task(
            user_id=user_id, source_url="https://example.com/talk",
            options={**BASE_OPTIONS, "detected_language": "ru", **(run_options or {})},
            artifact_dir=str(root),
        )
        recording = await session.get(Recording, task.recording_id)
        for name in HEAD_STEPS + ["summarize_final", f"finalize:user:{MEMO}"]:
            session.add(Step(task_id=task.id, name=name, status=StepStatus.completed))
        task.status = TaskStatus.completed
        recording.state = RecordingState.complete
        recording.options = dict(BASE_OPTIONS)
        recording.language = "ru"
        recording.transcript_path = str(root / "outputs/transcript.txt")
        recording.summary_path = str(root / "summary/final.md")
        recording.redacted_path = str(root / "outputs/redacted_transcript.txt")
        recording.prompt_results = [
            {"source": "system", "id": "summary", "name": "Summary",
             "path": str(root / "summary/final.md"), "status": "completed"},
            {"source": "user", "id": MEMO, "name": "Memo",
             "path": str(root / f"summary/results/user__{MEMO}.md"), "status": "completed"},
        ]
        for index in range(3):
            session.add(AsrSegment(
                recording_id=recording.id, task_id=task.id, segment_index=index,
                start_sec=index * 10.0, end_sec=index * 10.0 + 10.0, text=f"w{index}",
                raw_json={"segments": [{"text": f"w{index}"}]},
                payload={"tokens": [[f"w{index}", 0.0, 1.0]], "sentences": [], "meta": {}},
            ))
        session.add(MatchDecision(
            user_id=user_id, source_task_id=task.id, recording_id=recording.id,
            speaker_label="SPEAKER_00", speaker_id=None, distance=0.1,
            embedding_model="ecapa", outcome="auto", is_noise=False,
        ))
        session.add(TranscriptChunk(
            recording_id=recording.id, user_id=user_id, chunk_index=0,
            start_sec=0.0, end_sec=5.0, text="original words", embedding=[0.1] * 1024,
            embedding_model="bge-m3",
        ))
        await session.commit()
        return task.id, recording.id


def _options(**changes) -> dict:
    return {**BASE_OPTIONS, **changes}


async def _start(factory, recording_id, *, options, start_stage, resend=True, bus=None):
    from vts.services.reprocess import start_reprocess

    async with factory() as session:
        return await start_reprocess(
            session, bus or _Bus(), user_id=USER_ID, recording_id=recording_id,
            options=options, start_stage=start_stage, resend=resend,
        )


async def _steps(factory, task_id) -> dict[str, tuple[str, str | None]]:
    async with factory() as session:
        rows = (await session.scalars(select(Step).where(Step.task_id == task_id))).all()
        return {row.name: (row.status.value, row.message) for row in rows}


def _drop_media(root: Path) -> None:
    for path in (root / "media").iterdir():
        path.unlink()


def _versions(root: Path) -> list[Path]:
    base = root / "versions"
    return sorted(p for p in base.iterdir() if (p / "manifest.json").is_file()) if base.is_dir() else []


# --- the brief's tests --------------------------------------------------------


@pytest.mark.asyncio
async def test_reprocess_from_prompts_keeps_transcript_and_reruns_only_changed_prompts(
    authed_app, client, tmp_path,
):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    transcript_before = (root / "outputs/transcript.json").read_bytes()

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": _options(prompts=[
            {"source": "system", "id": "summary"}, {"source": "user", "id": NOTE},
        ]),
        "start_stage": "prompts",
    })
    assert resp.status_code == 201, resp.text
    run_id = uuid.UUID(resp.json()["id"])

    steps = await _steps(factory, run_id)
    assert steps == {name: ("completed", KEPT) for name in HEAD_STEPS}
    assert (root / "outputs/transcript.json").read_bytes() == transcript_before
    # The removed prompt's result moved into the version; the kept one stays.
    assert not (root / f"summary/results/user__{MEMO}.md").exists()
    assert (root / "summary/final.md").read_text(encoding="utf-8") == "# summary"
    # The clean text the prompts are built from is kept too.
    assert (root / "summary/packed_notes.json").exists()
    [version] = _versions(root)
    assert (version / f"summary/results/user__{MEMO}.md").read_text(encoding="utf-8") == "memo"

    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        run = await session.get(Task, run_id)
        assert recording.source_task_id == run_id
        assert recording.state == RecordingState.processing
        assert recording.summary_path == str(root / "summary/final.md")
        assert [(e["source"], e["id"]) for e in recording.prompt_results] == [("system", "summary")]
        assert run.status == TaskStatus.queued
        assert run.options["start_stage"] == "prompts"
        assert run.options["resend"] is True
        assert run.options["base_version"] == version.name
        assert run.options["detected_language"] == "ru"


@pytest.mark.asyncio
async def test_reprocess_from_transcription_snapshots_asr_and_clears_it(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)

    run = await _start(
        factory, rec_id, options=_options(language="de"), start_stage=_stage("transcription"),
    )

    [version] = _versions(root)
    asr = json.loads((version / "asr.json").read_text(encoding="utf-8"))
    assert len(asr["rows"]) == 3
    assert len(json.loads((version / "decisions.json").read_text(encoding="utf-8"))) == 1
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        assert recording.transcript_path is None
        assert recording.summary_path is None
        assert recording.redacted_path is None
        assert recording.prompt_results == []
        assert await _count(session, AsrSegment, rec_id) == 0
        assert await _count(session, MatchDecision, rec_id) == 0
        assert await _count(session, TranscriptChunk, rec_id) == 0
        stored = await session.get(Task, run.id)
        assert "detected_language" not in stored.options
        assert stored.options["language"] == "de"
    assert await _steps(factory, run.id) == {name: ("completed", KEPT) for name in DOWNLOAD_STEPS}
    for rel in (
        "outputs/transcript.json", "outputs/segments_manifest.json", "asr/segments_raw.json",
        "outputs/diarization.json", "outputs/speaker_matches.json", "summary/chunks.json",
        "summary/final.md", f"summary/results/user__{MEMO}.md",
    ):
        assert not (root / rel).exists(), rel
    # The source and the working audio stay: transcription re-cuts segments
    # from the trimmed audio, and the trim marker keeps times on the source.
    for rel in (
        "media/video.mkv", "media/audio.original.m4a", "media/audio_16k_trimmed.wav",
        "outputs/audio_preprocess.json",
    ):
        assert (root / rel).exists(), rel


@pytest.mark.asyncio
async def test_reprocess_refused_while_a_run_is_unfinished(authed_app, client, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        await Repo(session).create_task_for_recording(recording, {}, user_id=USER_ID)
        await session.commit()

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": BASE_OPTIONS, "start_stage": "prompts",
    })
    assert resp.status_code == 409
    assert resp.json()["detail"] == "lock_required"
    assert _versions(root) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["archived", "no_media"])
async def test_reprocess_refused_for_archived_or_mediumless_recording(
    authed_app, client, tmp_path, reason,
):
    from vts.db.models import utcnow

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    if reason == "archived":
        async with factory() as session:
            (await session.get(Recording, rec_id)).archived_at = utcnow()
            await session.commit()
    else:
        _drop_media(root)
        (root / "outputs/transcript.json").unlink()

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": BASE_OPTIONS, "start_stage": "prompts",
    })
    assert resp.status_code == 409
    assert resp.json()["detail"] == reason
    assert _versions(root) == []


TEXT_STAGES = ["speaker_matching", "clean_text", "prompts", "delivery"]


@pytest.mark.asyncio
@pytest.mark.parametrize("start", TEXT_STAGES)
async def test_without_media_a_run_starts_from_the_saved_text(authed_app, client, tmp_path, start):
    _app, factory = authed_app
    root = tmp_path / "art"
    first, rec_id = await _seed(factory, root)
    _drop_media(root)

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": BASE_OPTIONS, "start_stage": start,
    })
    assert resp.status_code == 201, resp.text
    assert resp.json()["id"] != str(first)
    assert (root / "outputs/transcript.json").is_file()
    assert (root / "outputs/diarization.json").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("start, change", [
    ("download", {}), ("transcription", {}), ("diarization", {}),
    # The change alone needs the media, wherever the run is to start.
    ("prompts", {"language": "de"}), ("prompts", {"audio_only": True}),
    ("prompts", {"diarize": False}), ("transcription", {"language": "de"}),
])
async def test_without_media_what_needs_it_is_refused(authed_app, client, tmp_path, start, change):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    _drop_media(root)

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": _options(**change), "start_stage": start,
    })
    assert (resp.status_code, resp.json()["detail"]) == (422, "needs_media")
    assert _versions(root) == []
    assert (root / "outputs/transcript.json").is_file()


@pytest.mark.asyncio
async def test_without_media_or_voice_prints_matching_keeps_the_names(authed_app, client, tmp_path):
    """An old recording without an order is not diarized by its run: matching
    would drop the automatic names and find none."""
    _app, factory = authed_app
    root = tmp_path / "art"
    first, rec_id = await _seed(factory, root)
    _drop_media(root)
    async with factory() as session:
        (await session.get(Recording, rec_id)).options = None
        await session.delete(await session.get(Task, first))
        await session.commit()
    options = _options(diarize=False, prompts=[{"source": "system", "id": "summary"}])

    preview = (await client.post(f"/api/recordings/{rec_id}/reprocess/preview", json={
        "options": options,
    })).json()
    assert (preview["error"], [s["stage"] for s in preview["stages"] if s["selectable"]]) == (
        None, ["clean_text", "prompts", "delivery"],
    )
    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": options, "start_stage": "speaker_matching",
    })
    assert (resp.status_code, resp.json()["detail"]) == (422, "needs_media")
    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": options, "start_stage": "clean_text",
    })
    assert resp.status_code == 201, resp.text
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(MatchDecision).where(
            MatchDecision.recording_id == rec_id)) == 1


@pytest.mark.asyncio
async def test_media_that_vanishes_during_the_start_is_noticed(authed_app, tmp_path, monkeypatch):
    """The state is judged again once the recording's row is held."""
    from vts.services.reprocess import ReprocessRefused

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    real = Repo.lock_recording

    async def vanish(self, *args, **kwargs):
        _drop_media(root)
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Repo, "lock_recording", vanish)
    with pytest.raises(ReprocessRefused) as refused:
        await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    assert refused.value.reason == "needs_media"
    assert (root / "outputs/transcript.json").is_file()
    assert _versions(root) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [
    "transcript.json", "transcript.txt", "diarization.json", "language",
])
async def test_without_media_an_incomplete_text_is_no_media(
    authed_app, client, tmp_path, missing,
):
    """The worker would run the skipped steps again, and they need the audio."""
    _app, factory = authed_app
    root = tmp_path / "art"
    first, rec_id = await _seed(factory, root)
    _drop_media(root)
    if missing == "language":
        (root / "outputs/language_detection.json").unlink()
        async with factory() as session:
            (await session.get(Recording, rec_id)).language = None
            run = await session.get(Task, first)
            run.options = {k: v for k, v in run.options.items() if k != "detected_language"}
            await session.commit()
    else:
        (root / "outputs" / missing).unlink()

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": BASE_OPTIONS, "start_stage": "prompts",
    })
    assert (resp.status_code, resp.json()["detail"]) == (409, "no_media")
    preview = (await client.post(f"/api/recordings/{rec_id}/reprocess/preview", json={
        "options": BASE_OPTIONS,
    })).json()
    assert preview["error"] == "no_media"
    assert [s["stage"] for s in preview["stages"] if s["selectable"]] == []


@pytest.mark.asyncio
async def test_reprocess_start_after_first_change_is_422(authed_app, client, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": _options(language="de"), "start_stage": "diarization",
    })
    assert resp.status_code == 422
    assert resp.json()["detail"] == "stage_after_change"

    broken = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": _options(transcript=False, prompts=[]), "start_stage": "download",
    })
    assert broken.status_code == 422
    assert broken.json()["detail"] == "diarize requires transcript"
    assert _versions(root) == []
    async with factory() as session:
        runs = await Repo(session).tasks_for_recording(USER_ID, rec_id)
        assert len(runs) == 1


@pytest.mark.asyncio
async def test_reprocess_of_another_users_recording_is_404(authed_app, client, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root, user_id=OTHER_USER_ID)

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": BASE_OPTIONS, "start_stage": "prompts",
    })
    assert resp.status_code == 404
    preview = await client.post(
        f"/api/recordings/{rec_id}/reprocess/preview", json={"options": BASE_OPTIONS},
    )
    assert preview.status_code == 404
    assert _versions(root) == []


@pytest.mark.asyncio
async def test_preview_reports_first_changed_and_selectable(authed_app, client, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    all_stages = [
        "download", "transcription", "diarization", "speaker_matching",
        "clean_text", "prompts", "delivery",
    ]

    async def preview(options):
        resp = await client.post(
            f"/api/recordings/{rec_id}/reprocess/preview", json={"options": options},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        selectable = [s["stage"] for s in body["stages"] if s["selectable"]]
        assert [s["stage"] for s in body["stages"]] == all_stages
        return body["first_changed"], selectable, body["error"]

    assert await preview(BASE_OPTIONS) == (None, all_stages, None)
    assert await preview(_options(prompts=[{"source": "system", "id": "summary"}])) == (
        "prompts", all_stages[:6], None,
    )
    assert await preview(_options(language="de")) == (
        "transcription", ["download", "transcription"], None,
    )
    assert await preview(_options(transcript=False)) == (
        "transcription", ["download", "transcription"], "prompts require transcript",
    )
    # Nothing was started by previewing.
    assert _versions(root) == []


@pytest.mark.asyncio
async def test_concurrent_reprocess_creates_one_run(authed_app, tmp_path):
    from vts.services.reprocess import RunInProgress

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)

    results = await asyncio.gather(
        _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts")),
        _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts")),
        return_exceptions=True,
    )
    runs = [r for r in results if isinstance(r, Task)]
    refused = [r for r in results if isinstance(r, RunInProgress)]
    assert (len(runs), len(refused)) == (1, 1), results
    assert len(_versions(root)) == 1
    assert [p.name for p in (root / "versions").iterdir()] == [_versions(root)[0].name]
    async with factory() as session:
        unfinished = await session.scalar(
            select(func.count()).select_from(Task).where(
                Task.recording_id == rec_id, Task.status == TaskStatus.queued,
            )
        )
        assert unfinished == 1


@pytest.mark.asyncio
async def test_rerun_logs_to_its_own_file(authed_app, client, tmp_path):
    from vts.services.storage import task_log_path

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))

    async with factory() as session:
        first = await session.get(Task, first_id)
        rerun = await session.get(Task, run.id)
        assert task_log_path(root / "logs", first.id, first.options) == root / "logs" / "task.log"
        assert task_log_path(root / "logs", rerun.id, rerun.options) == root / "logs" / f"{run.id}.log"
    (root / "logs" / f"{run.id}.log").write_text("second run log\n", encoding="utf-8")

    assert (await client.get(f"/api/tasks/{first_id}/log")).text == "first run log\n"
    assert (await client.get(f"/api/tasks/{run.id}/log")).text == "second run log\n"


# --- supporting tests -----------------------------------------------------------


def _files(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*") if p.is_file() and not p.relative_to(root).as_posix().startswith("versions/")
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("start", ["download", "transcription"])
async def test_failure_after_clearing_puts_the_files_back(authed_app, tmp_path, monkeypatch, start):
    """A start that fails once the files are cleared leaves the recording as
    it was: every file back byte for byte, derived ones included (they are
    not in the version), no version, no run."""
    import vts.services.reprocess as reprocess

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    _write(root, "media/audio_16k.wav", b"sixteen-k")
    _write(root, "segments/seg_000.wav", b"segment zero")
    before = _files(root)

    class _Boom(Exception):
        pass

    real_clear = reprocess.clear_from_stage

    def clear_then_fail(*args, **kwargs):
        real_clear(*args, **kwargs)
        raise _Boom()

    monkeypatch.setattr(reprocess, "clear_from_stage", clear_then_fail)
    options = _options(audio_only=True) if start == "download" else _options(language="de")
    with pytest.raises(_Boom):
        await _start(factory, rec_id, options=options, start_stage=_stage(start))

    assert _files(root) == before
    assert _versions(root) == []
    assert [p.name for p in root.iterdir() if p.name.startswith(".")] == []
    async with factory() as session:
        assert len(await Repo(session).tasks_for_recording(USER_ID, rec_id)) == 1
        assert await _count(session, AsrSegment, rec_id) == 3


@pytest.mark.asyncio
async def test_clear_from_download_keeps_the_source_media(tmp_path):
    from vts.api._helpers.artifact_store import clear_from_stage

    root = tmp_path / "art"
    _finished_dir(root)
    _write(root, "media/audio_16k.wav", b"16k")
    _write(root, "segments/seg_000.wav", b"seg")

    removed = clear_from_stage(root, _stage("download"), prompts_to_compute=set())

    for rel in ("media/video.mkv", "media/audio.original.m4a", "logs/task.log"):
        assert (root / rel).exists(), rel
    for rel in (
        "media/audio_16k.wav", "media/audio_16k_trimmed.wav", "segments/seg_000.wav",
        "outputs/segments_manifest.json", "outputs/transcript.json",
        "outputs/diarization.json", "outputs/speaker_matches.json", "summary/final.md",
    ):
        assert not (root / rel).exists(), rel
        assert rel in removed


@pytest.mark.asyncio
async def test_clear_from_delivery_removes_nothing(tmp_path):
    from vts.api._helpers.artifact_store import clear_from_stage

    root = tmp_path / "art"
    _finished_dir(root)
    before = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    assert clear_from_stage(root, _stage("delivery"), prompts_to_compute={"system:summary"}) == []
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("start, media, asr_rows", [
    ("diarization", True, True),
    *((start, True, True) for start in TEXT_STAGES),
    *((start, False, rows) for start in TEXT_STAGES for rows in (True, False)),
])
async def test_every_kept_step_is_already_done(authed_app, tmp_path, start, media, asr_rows):
    """The worker skips a kept step only when its `already_done` agrees. For a
    finished recording every kept head step must, or the run would redo it."""
    from vts.pipeline.steps.registry import resolve_step
    from vts.pipeline.steps.base import StepState
    from vts.services.storage import ensure_task_dirs

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    if not media:
        _drop_media(root)
    if not asr_rows:
        # They went with the deleted task of an old recording (vts-0ze3).
        async with factory() as session:
            await Repo(session).clear_asr_for_recording(rec_id)
            await session.commit()
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage(start))
    kept = [name for name, (status, _m) in (await _steps(factory, run.id)).items()
            if status == "completed" and name in HEAD_STEPS]
    assert kept, "nothing was kept"

    ctx = SimpleNamespace(
        settings=SimpleNamespace(llm_model=LLM_MODEL),
        session_factory=factory,
        task_flag=lambda options, key, default: bool(options.get(key, default)),
    )
    async with factory() as session:
        options = dict((await session.get(Task, run.id)).options)
    not_done = []
    for name in kept:
        st = StepState(
            task_id=run.id, user_id=str(USER_ID), dirs=ensure_task_dirs(root),
            logger=None, task_options=dict(options), recording_id=rec_id,
        )
        if not await resolve_step(name).already_done(ctx, st):
            not_done.append(name)
    assert not_done == []


@pytest.mark.asyncio
async def test_from_transcription_segment_audio_reruns(authed_app, tmp_path):
    """Merge removes the segment WAVs, so a run from Transcription must cut
    them again: its kept segment_audio step is not already done."""
    from vts.pipeline.steps.registry import resolve_step
    from vts.pipeline.steps.base import StepState
    from vts.services.storage import ensure_task_dirs

    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("transcription"))
    ctx = SimpleNamespace(
        settings=SimpleNamespace(llm_model=LLM_MODEL), session_factory=factory,
        task_flag=lambda options, key, default: bool(options.get(key, default)),
    )
    done = {}
    for name in DOWNLOAD_STEPS:
        st = StepState(
            task_id=run.id, user_id=str(USER_ID), dirs=ensure_task_dirs(root),
            logger=None, task_options={}, recording_id=rec_id,
        )
        done[name] = await resolve_step(name).already_done(ctx, st)
    assert done == {
        "download": True, "extract_audio": True, "trim_initial_silence": True,
        "segment_audio": False,
    }


@pytest.mark.asyncio
async def test_create_task_for_recording_refuses_another_users_recording(authed_app, tmp_path):
    _app, factory = authed_app
    _first, rec_id = await _seed(factory, tmp_path / "art", user_id=OTHER_USER_ID)
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        with pytest.raises(LookupError):
            await Repo(session).create_task_for_recording(recording, {}, user_id=USER_ID)


# --- an existing run re-queued while a newer one is unfinished ------------------


def _stage(name: str):
    from vts.services.reprocess_stages import Stage

    return Stage(name)


async def _count(session, model, rec_id) -> int:
    return await session.scalar(
        select(func.count()).select_from(model).where(model.recording_id == rec_id)
    )


def test_every_file_a_recording_owns_belongs_to_a_stage():
    """The stage table is the one list of what a stage writes; a file the
    recording owns that no stage lists would survive every reprocess."""
    from fnmatch import fnmatch

    from vts.api._helpers.artifact_store import (
        RECORDING_OWNED_RELPATHS,
        STAGE_OUTPUT_GLOBS,
        SYSTEM_SUMMARY_RELPATHS,
    )

    globs = [g for stage_globs in STAGE_OUTPUT_GLOBS.values() for g in stage_globs]
    globs += list(SYSTEM_SUMMARY_RELPATHS)
    assert [rel for rel in RECORDING_OWNED_RELPATHS if not any(fnmatch(rel, g) for g in globs)] == []


# --- fix round 1 -----------------------------------------------------------------

SOURCE_FILES = [
    {"name": "c-third.m4a", "offset_sec": 0.0, "duration_sec": 10.0},
    {"name": "a-first.m4a", "offset_sec": 10.0, "duration_sec": 20.0},
    {"name": "b-second.m4a", "offset_sec": 30.0, "duration_sec": 5.0},
]


@pytest.mark.asyncio
async def test_multi_file_rerun_from_download_keeps_its_source_files(authed_app, client, tmp_path):
    """The files a multi-file upload was joined from are run input, not a
    setting: without them extract_audio would take the single-file branch."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root, run_options={
        "source_files": SOURCE_FILES,
        "source_files_order": "creation_time",
        "source_files_kind": "audio",
    })

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": BASE_OPTIONS, "start_stage": "download",
    })
    assert resp.status_code == 201, resp.text
    # The About panel reads these from the run's options.
    options = resp.json()["options"]
    assert options["source_files"] == SOURCE_FILES
    assert options["source_files_order"] == "creation_time"
    assert options["source_files_kind"] == "audio"
    runs = (await client.get(f"/api/recordings/{rec_id}/runs")).json()
    assert runs[0]["id"] == resp.json()["id"]
    assert runs[0]["options"]["source_files"] == SOURCE_FILES
    async with factory() as session:
        stored = (await session.get(Task, uuid.UUID(resp.json()["id"]))).options
        assert [f["name"] for f in stored["source_files"]] == [f["name"] for f in SOURCE_FILES]


async def _forget_language(factory, root: Path, rec_id, *, base_detected: str | None) -> None:
    (root / "outputs/language_detection.json").unlink()
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.language = None
        base = await session.get(Task, recording.source_task_id)
        options = {k: v for k, v in base.options.items() if k != "detected_language"}
        if base_detected:
            options["detected_language"] = base_detected
        base.options = options
        await session.commit()


@pytest.mark.asyncio
async def test_unknown_language_limits_the_start_to_transcription(authed_app, client, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    await _forget_language(factory, root, rec_id, base_detected=None)

    preview = (await client.post(
        f"/api/recordings/{rec_id}/reprocess/preview", json={"options": BASE_OPTIONS},
    )).json()
    assert [s["stage"] for s in preview["stages"] if s["selectable"]] == [
        "download", "transcription",
    ]
    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": BASE_OPTIONS, "start_stage": "diarization",
    })
    assert resp.status_code == 422
    assert resp.json()["detail"] == "language_unknown"
    assert _versions(root) == []
    # Without a transcript there is no language to know.
    untranscribed = (await client.post(
        f"/api/recordings/{rec_id}/reprocess/preview",
        json={"options": _options(transcript=False, diarize=False, prompts=[])},
    )).json()
    assert [s["selectable"] for s in untranscribed["stages"]] == [True, True] + [False] * 5


@pytest.mark.asyncio
async def test_base_runs_detected_language_is_the_last_fallback(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    await _forget_language(factory, root, rec_id, base_detected="uk")

    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        assert (await session.get(Task, run.id)).options["detected_language"] == "uk"


@pytest.mark.asyncio
@pytest.mark.parametrize("start", ["prompts", "clean_text"])
async def test_failed_results_of_recomputed_prompts_are_dropped(authed_app, tmp_path, start):
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.prompt_results = [
            recording.prompt_results[0],
            {"source": "user", "id": MEMO, "name": "Memo", "path": None, "status": "failed"},
        ]
        await session.commit()

    # Nothing changed, so from Prompts every prompt is computed again.
    await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage(start))
    async with factory() as session:
        assert (await session.get(Recording, rec_id)).prompt_results == []


@pytest.mark.asyncio
async def test_a_rerun_without_runs_keeps_the_recordings_title(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root)
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.title = "Quarterly planning"
        recording.title_is_custom = False
        await session.delete(await session.get(Task, first_id))
        await session.commit()

    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("prompts"))
    async with factory() as session:
        assert (await session.get(Task, run.id)).source_title == "Quarterly planning"


@pytest.mark.asyncio
@pytest.mark.parametrize("ref", [
    {"source": "user", "id": "6f1d2c3b-0000-4000-8000-0000000000ff"},
    {"source": "user", "id": "not-a-uuid"},
    {"source": "system", "id": "nope"},
])
async def test_unknown_prompt_is_422(authed_app, client, tmp_path, ref):
    # A code the dialog translates (vts-6ybt); the MCP tools name the prompt.
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)

    resp = await client.post(f"/api/recordings/{rec_id}/reprocess", json={
        "options": _options(prompts=[{"source": "system", "id": "summary"}, ref]),
        "start_stage": "prompts",
    })
    assert resp.status_code == 422
    assert resp.json()["detail"] == "unknown_prompt"
    assert _versions(root) == []


@pytest.mark.asyncio
async def test_continuing_a_finished_run_after_naming_voices_leaves_it_finished(authed_app, client, tmp_path):
    from tests.test_speaker_api import (
        _FakeDiarizationBackend,
        _override_diarization_backend,
        _seed_task_with_preview,
    )

    app, factory = authed_app
    task_id, _clip = await _seed_task_with_preview(factory, tmp_path, status="completed")
    _override_diarization_backend(app, _FakeDiarizationBackend())
    async with factory() as session:
        recording = await Repo(session).recording_for_task(task_id)
        await Repo(session).create_task_for_recording(recording, {}, user_id=USER_ID)
        await session.commit()

    resp = await client.post(f"/api/tasks/{task_id}/speakers", json={
        "resolutions": [{
            "speaker_label": "SPEAKER_00", "action": "leave_anonymous",
            "add_fragment": False, "outcome": "left_anonymous",
        }],
        "continue_task": True,
    })
    assert (resp.status_code, resp.json()) == (200, {"results": {"SPEAKER_00": "resolved"}})
    async with factory() as session:
        assert (await session.get(Task, task_id)).status == TaskStatus.completed


@pytest.mark.asyncio
async def test_a_multi_file_rerun_with_every_run_deleted_keeps_its_input(authed_app, tmp_path):
    """With no run left, the recording's own options hold the run input."""
    from vts.services.recording_meta import recording_options_snapshot

    _app, factory = authed_app
    root = tmp_path / "art"
    first_id, rec_id = await _seed(factory, root, run_options={
        "source_files": SOURCE_FILES,
        "source_files_order": "creation_time",
        "source_files_kind": "audio",
    })
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        first = await session.get(Task, first_id)
        recording.options = recording_options_snapshot(first.options)
        await session.delete(first)
        await session.commit()

    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("download"))
    async with factory() as session:
        options = (await session.get(Task, run.id)).options
        assert options["source_files"] == SOURCE_FILES
        assert options["source_files_order"] == "creation_time"
        assert options["source_files_kind"] == "audio"


@pytest.mark.asyncio
async def test_run_input_falls_back_per_key_to_the_recordings_copy(authed_app, tmp_path):
    """The base run's options win key by key: a key the base run lacks comes
    from the recording's copy rather than being dropped."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root, run_options={"source_files_order": "filename"})
    async with factory() as session:
        recording = await session.get(Recording, rec_id)
        recording.options = {
            **recording.options,
            "source_files": SOURCE_FILES,
            "source_files_order": "creation_time",
            "source_files_kind": "audio",
        }
        await session.commit()

    run = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage("download"))
    async with factory() as session:
        options = (await session.get(Task, run.id)).options
        assert options["source_files"] == SOURCE_FILES
        # The base run has this key: its value wins over the recording's.
        assert options["source_files_order"] == "filename"
        assert options["source_files_kind"] == "audio"
