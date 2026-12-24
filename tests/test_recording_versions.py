"""Versions of a recording's results, taken before a reprocess replaces them.

A version is a folder of the recording (`versions/<id>/`) holding copies of
the files it owns, its speaker bindings and, before re-transcription, its ASR
segments (vts-6ybt). Restoring one puts every piece back, so a failed or
cancelled run leaves the previous results whole, search included.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests._db import ensure_pgvector, make_test_engine
from vts.db.base import Base
from vts.db.models import (
    AsrSegment,
    MatchDecision,
    Recording,
    RecordingState,
    Speaker,
    TranscriptChunk,
    User,
)
from vts.db.repo import Repo
from vts.services import recording_versions
from vts.services.recording_versions import restore_version, snapshot_version, version_manifest
from vts.services.reprocess_stages import Stage

_USER = uuid.UUID("00000000-0000-0000-0000-0000000000b7")

_SNAPSHOT_OPTIONS = {
    "language": "ru",
    "transcript": True,
    "diarize": True,
    "prompts": ["system:summary", "user:memo"],
    "delivery": [],
}
_LISTED = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
_SEEN = datetime(2026, 12, 2, 11, 0, tzinfo=UTC)

# Three rows, one of them decomposed: its raw_json is empty and the word data
# lives in `payload` only, as for every row migration 0026 converted.
_ASR_ROWS = [
    (0, 0.0, 10.0, "первый", {"segments": [{"start": 0.0, "end": 10.0, "text": "первый"}]},
     {"tokens": [["первый", 0.0, 10.0]], "sentences": [], "meta": {}}),
    (1, 10.0, 20.0, "второй", {},
     {"tokens": [["второй", 10.0, 20.0]], "sentences": [[0, 1]], "meta": {"lang": "ru"}}),
    (2, 20.0, 30.0, "третий", {"segments": [{"start": 0.0, "end": 10.0, "text": "третий"}]},
     {"tokens": [["третий", 20.0, 30.0]], "sentences": [], "meta": {}}),
]


class _StubEmbedder:
    def __init__(self, **kwargs) -> None:
        pass

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.25] * 1024 for _ in texts]


_SETTINGS = SimpleNamespace(
    embedding_enabled=True,
    embedding_model="bge-m3",
    llm_url="http://embeddings.invalid/v1",
    llm_api_key=None,
    embedding_timeout_seconds=5,
    embedding_batch_size=8,
)


@pytest.fixture
async def factory():
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    f = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with f() as s:
        s.add(User(id=_USER, username="versions"))
        await s.commit()
    yield f
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture(autouse=True)
def _stub_embeddings(monkeypatch):
    monkeypatch.setattr("vts.services.embeddings.EmbeddingClient", _StubEmbedder)


def _transcript_json(word: str) -> str:
    entries = [
        {"start": 0.0, "end": 12.0, "speaker": "SPEAKER_00",
         "text": f"{word} passage about the quarterly plans of the team."},
        {"start": 12.0, "end": 24.0, "speaker": "SPEAKER_01",
         "text": f"{word} reply about the budget and the next steps."},
    ]
    return json.dumps({"entries": entries}, ensure_ascii=False)


def _write(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


async def _seed(session, root: Path):
    """A finished recording with files, ASR rows, two decisions and a corpus."""
    repo = Repo(session)
    task = await repo.create_task(
        user_id=_USER, source_url="https://example.com/v",
        options=dict(_SNAPSHOT_OPTIONS), artifact_dir=str(root),
    )
    recording = await session.get(Recording, task.recording_id)

    transcript_txt = _write(root, "outputs/transcript.txt", "original transcript text")
    _write(root, "outputs/transcript.json", _transcript_json("original"))
    summary = _write(root, "outputs/summary.md", "# original summary")
    redacted = _write(root, "outputs/redacted_transcript.txt", "original redacted")
    memo = _write(root, "summary/results/user__memo.md", "original memo")
    # Clean-text intermediates: a restored summary must not sit next to a
    # failed run's packed notes.
    _write(root, "summary/chunks.json", '{"chunks": ["original"]}')
    _write(root, "summary/windows.json", '{"windows": ["original"]}')
    _write(root, "summary/packed_notes.json", '{"notes": "original"}')
    _write(root, "outputs/summary_chunks.json", '{"chunks": ["original mirror"]}')
    _write(root, "outputs/window_summaries.json", '{"windows": ["original mirror"]}')
    _write(root, "summary/window_01.txt", "original window one")
    # Not owned by the recording: must neither be versioned nor removed.
    _write(root, "logs/task.log", "log line")

    recording.transcript_path = str(transcript_txt)
    recording.summary_path = str(summary)
    recording.redacted_path = str(redacted)
    recording.prompt_results = [
        {"source": "user", "id": "memo", "name": "Memo", "path": str(memo), "status": "completed"},
    ]
    recording.state = RecordingState.complete
    recording.language = "ru"
    recording.duration_sec = 30.0
    recording.options = dict(_SNAPSHOT_OPTIONS)
    recording.listed_at = _LISTED
    recording.seen_at = _SEEN

    for index, start, end, text, raw, payload in _ASR_ROWS:
        session.add(AsrSegment(
            recording_id=recording.id, task_id=task.id, segment_index=index,
            start_sec=start, end_sec=end, text=text, raw_json=raw, payload=payload,
        ))

    kept = Speaker(user_id=_USER, name="Анна")
    gone = Speaker(user_id=_USER, name="Борис")
    session.add_all([kept, gone])
    await session.flush()
    decisions = [
        MatchDecision(
            user_id=_USER, source_task_id=task.id, recording_id=recording.id,
            speaker_label="SPEAKER_00", speaker_id=kept.id, distance=0.12,
            embedding_model="ecapa", outcome="auto", is_noise=False,
        ),
        MatchDecision(
            user_id=_USER, source_task_id=task.id, recording_id=recording.id,
            speaker_label="SPEAKER_01", speaker_id=gone.id, distance=None,
            embedding_model="ecapa", outcome="manual", is_noise=True,
        ),
    ]
    session.add_all(decisions)
    await session.flush()
    await session.commit()
    return task, recording, kept, gone


def _asr_tuples(rows):
    return sorted(
        (r.segment_index, r.start_sec, r.end_sec, r.text, r.raw_json, r.payload, r.task_id)
        for r in rows
    )


def _decision_dicts(rows):
    columns = [c.name for c in MatchDecision.__table__.columns]
    return sorted(({c: getattr(r, c) for c in columns} for r in rows), key=lambda d: str(d["id"]))


_OWNED = (
    "outputs/transcript.txt",
    "outputs/transcript.json",
    "outputs/summary.md",
    "outputs/redacted_transcript.txt",
    "summary/results/user__memo.md",
    "summary/chunks.json",
    "summary/windows.json",
    "summary/packed_notes.json",
    "outputs/summary_chunks.json",
    "outputs/window_summaries.json",
    "summary/window_01.txt",
)


@pytest.mark.asyncio
async def test_snapshot_then_restore_round_trips(factory, tmp_path):
    root = tmp_path / "art"
    async with factory() as session:
        task, recording, _kept, gone = await _seed(session, root)
        original_files = {rel: (root / rel).read_bytes() for rel in _OWNED}
        original_asr = _asr_tuples(await Repo(session).get_recording_segments(recording.id))
        original_decisions = _decision_dicts(
            (await session.scalars(
                select(MatchDecision).where(MatchDecision.recording_id == recording.id)
            )).all()
        )
        original_pointers = {
            "source_task_id": task.id,
            "transcript_path": recording.transcript_path,
            "summary_path": recording.summary_path,
            "redacted_path": recording.redacted_path,
            "prompt_results": recording.prompt_results,
            "state": RecordingState.complete,
            "options": dict(_SNAPSHOT_OPTIONS),
            "language": "ru",
            "duration_sec": 30.0,
        }

        version_id = await snapshot_version(
            session, recording, reason="reprocess", include_asr=True
        )
        await session.commit()

    # Everything changes, as a run that went on to fail would change it. The
    # source task's own options now differ too, so a re-index that resynced
    # the recording from its task would overwrite the restored order.
    async with factory() as session:
        recording = await session.get(Recording, recording.id)
        task_row = await session.get(type(task), task.id)
        task_row.options = {"language": "de", "diarize": False, "prompts": []}
        for rel in _OWNED:
            (root / rel).unlink()
        _write(root, "outputs/transcript.json", _transcript_json("mutated"))
        _write(root, "summary/results/user__new.md", "a result of the failed run")
        _write(root, "summary/packed_notes.json", '{"notes": "failed run"}')
        _write(root, "summary/window_02.txt", "failed run window two")
        await Repo(session).clear_asr_for_recording(recording.id)
        await session.execute(delete(MatchDecision).where(MatchDecision.recording_id == recording.id))
        # A speaker deleted since the snapshot: its binding comes back unbound.
        await session.execute(delete(Speaker).where(Speaker.id == gone.id))
        session.add(TranscriptChunk(
            recording_id=recording.id, user_id=_USER, chunk_index=0,
            text="mutated stale chunk", start_sec=0.0, end_sec=1.0, speakers=[],
        ))
        recording.source_task_id = None
        recording.transcript_path = None
        recording.summary_path = None
        recording.redacted_path = None
        recording.prompt_results = []
        recording.state = RecordingState.processing
        recording.options = {"language": "en"}
        recording.language = "en"
        recording.duration_sec = 1.0
        new_seen = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
        recording.seen_at = new_seen
        await session.commit()

    async with factory() as session:
        recording = await session.get(Recording, recording.id)
        await restore_version(session, recording, version_id, settings=_SETTINGS)
        await session.commit()

    async with factory() as session:
        recording = await session.get(Recording, recording.id)
        for rel, data in original_files.items():
            assert (root / rel).read_bytes() == data, rel
        assert not (root / "summary/results/user__new.md").exists()
        assert not (root / "summary/window_02.txt").exists()
        assert (root / "logs/task.log").read_text(encoding="utf-8") == "log line"

        assert recording.source_task_id == original_pointers["source_task_id"]
        assert recording.transcript_path == original_pointers["transcript_path"]
        assert recording.summary_path == original_pointers["summary_path"]
        assert recording.redacted_path == original_pointers["redacted_path"]
        assert recording.prompt_results == original_pointers["prompt_results"]
        assert recording.state == RecordingState.complete
        assert recording.options == _SNAPSHOT_OPTIONS
        assert recording.language == "ru"
        assert recording.duration_sec == 30.0
        # Restore does not touch "New" or the library position.
        assert recording.seen_at == new_seen
        assert recording.listed_at == _LISTED

        assert _asr_tuples(await Repo(session).get_recording_segments(recording.id)) == original_asr

        restored = _decision_dicts(
            (await session.scalars(
                select(MatchDecision).where(MatchDecision.recording_id == recording.id)
            )).all()
        )
        expected = [dict(d) for d in original_decisions]
        for d in expected:
            if d["speaker_id"] == gone.id:
                d["speaker_id"] = None
        assert restored == expected

        chunks = (await session.scalars(
            select(TranscriptChunk).where(TranscriptChunk.recording_id == recording.id)
        )).all()
        assert chunks, "the restored transcript was not re-indexed"
        assert all("original" in c.text for c in chunks), [c.text for c in chunks]
        assert not any("mutated" in c.text for c in chunks)

    manifest = version_manifest(recording, version_id)
    assert manifest["reason"] == "reprocess"
    assert manifest["has_asr"] is True
    assert manifest["source_task_id"] == str(task.id)
    assert manifest["state"] == "complete"
    assert manifest["seen_at"] == _SEEN.isoformat()
    assert sorted(manifest["files"]) == sorted(_OWNED)


@pytest.mark.asyncio
async def test_restore_unlinks_a_source_task_that_no_longer_exists(factory, tmp_path):
    root = tmp_path / "art"
    async with factory() as session:
        task, recording, _kept, _gone = await _seed(session, root)
        version_id = await snapshot_version(
            session, recording, reason="reprocess", include_asr=True
        )
        await session.commit()

    async with factory() as session:
        await session.execute(delete(type(task)).where(type(task).id == task.id))
        await session.commit()

    async with factory() as session:
        recording = await session.get(Recording, recording.id)
        await restore_version(session, recording, version_id, settings=_SETTINGS)
        await session.commit()

    async with factory() as session:
        recording = await session.get(Recording, recording.id)
        assert recording.source_task_id is None
        rows = await Repo(session).get_recording_segments(recording.id)
        assert [r.task_id for r in rows] == [None, None, None]
        decisions = (await session.scalars(
            select(MatchDecision).where(MatchDecision.recording_id == recording.id)
        )).all()
        assert [d.source_task_id for d in decisions] == [None, None]
        chunks = (await session.scalars(
            select(TranscriptChunk).where(TranscriptChunk.recording_id == recording.id)
        )).all()
        assert chunks and all("original" in c.text for c in chunks)


@pytest.mark.asyncio
async def test_snapshot_without_asr_leaves_asr_rows_alone_on_restore(factory, tmp_path):
    root = tmp_path / "art"
    async with factory() as session:
        task, recording, _kept, _gone = await _seed(session, root)
        version_id = await snapshot_version(
            session, recording, reason="prompts", include_asr=False
        )
        await session.commit()

    version_dir = root / "versions" / version_id
    assert not (version_dir / "asr.json").exists()

    async with factory() as session:
        repo = Repo(session)
        await repo.clear_asr_for_recording(recording.id)
        session.add(AsrSegment(
            recording_id=recording.id, task_id=task.id, segment_index=0,
            start_sec=0.0, end_sec=5.0, text="newer", raw_json={"segments": []},
            payload={"tokens": [], "sentences": [], "meta": {}},
        ))
        await session.commit()

    async with factory() as session:
        recording = await session.get(Recording, recording.id)
        await restore_version(session, recording, version_id, settings=_SETTINGS)
        await session.commit()

    async with factory() as session:
        rows = await Repo(session).get_recording_segments(recording.id)
        assert _asr_tuples(rows) == [
            (0, 0.0, 5.0, "newer", {"segments": []},
             {"tokens": [], "sentences": [], "meta": {}}, task.id),
        ]
    assert version_manifest(recording, version_id)["has_asr"] is False


@pytest.mark.asyncio
async def test_version_ids_increase(factory, tmp_path):
    root = tmp_path / "art"
    async with factory() as session:
        _task, recording, _kept, _gone = await _seed(session, root)
        first = await snapshot_version(session, recording, reason="a", include_asr=False)
        second = await snapshot_version(session, recording, reason="b", include_asr=False)

    pattern = re.compile(r"^\d{3}-\d{8}T\d{6}$")
    assert pattern.match(first), first
    assert pattern.match(second), second
    assert first.startswith("001-")
    assert second.startswith("002-")
    assert sorted(p.name for p in (root / "versions").iterdir()) == [first, second]


@pytest.mark.asyncio
async def test_asr_json_is_arrays_under_a_field_header(factory, tmp_path):
    root = tmp_path / "art"
    async with factory() as session:
        task, recording, _kept, _gone = await _seed(session, root)
        version_id = await snapshot_version(session, recording, reason="r", include_asr=True)

    stored = json.loads((root / "versions" / version_id / "asr.json").read_text(encoding="utf-8"))
    assert stored["fields"] == [
        "segment_index", "start_sec", "end_sec", "text", "raw_json", "payload", "task_id",
    ]
    assert stored["rows"][1] == [1, 10.0, 20.0, "второй", {}, _ASR_ROWS[1][5], str(task.id)]


@pytest.mark.asyncio
async def test_a_failed_snapshot_leaves_no_version(factory, tmp_path, monkeypatch):
    root = tmp_path / "art"
    async with factory() as session:
        _task, recording, _kept, _gone = await _seed(session, root)

        async def _boom(self, recording_id):
            raise RuntimeError("database went away")

        with monkeypatch.context() as m:
            m.setattr(Repo, "get_recording_segments", _boom)
            with pytest.raises(RuntimeError):
                await snapshot_version(session, recording, reason="r", include_asr=True)

        versions = root / "versions"
        numbered = [p.name for p in versions.iterdir() if re.match(r"^\d{3}-", p.name)]
        assert numbered == []

        # Leftovers of an interrupted snapshot do not count as versions.
        (versions / ".tmp-007-20261201T000000").mkdir()
        (versions / "008-20261201T000000").mkdir()  # no manifest.json
        version_id = await snapshot_version(session, recording, reason="r", include_asr=False)
        assert version_id.startswith("001-"), version_id
        assert (versions / version_id / "manifest.json").is_file()


@pytest.mark.asyncio
async def test_a_failed_reindex_after_restore_empties_the_corpus(
    factory, tmp_path, monkeypatch, caplog
):
    root = tmp_path / "art"
    async with factory() as session:
        _task, recording, _kept, _gone = await _seed(session, root)
        version_id = await snapshot_version(session, recording, reason="r", include_asr=False)
        # The failed run's passages are in the corpus.
        session.add(TranscriptChunk(
            recording_id=recording.id, user_id=_USER, chunk_index=0,
            text="mutated stale chunk", start_sec=0.0, end_sec=1.0, speakers=[],
        ))
        await session.commit()

    class _Down:
        def __init__(self, **kwargs) -> None:
            pass

        async def embed(self, texts):
            from vts.services.embeddings import EmbeddingError

            raise EmbeddingError("gateway down")

    monkeypatch.setattr("vts.services.embeddings.EmbeddingClient", _Down)
    async with factory() as session:
        recording = await session.get(Recording, recording.id)
        with caplog.at_level("WARNING", logger="vts.services.recording_versions"):
            await restore_version(session, recording, version_id, settings=_SETTINGS)
        await session.commit()

    async with factory() as session:
        chunks = (await session.scalars(
            select(TranscriptChunk).where(TranscriptChunk.recording_id == recording.id)
        )).all()
        assert chunks == []
    warnings = [r for r in caplog.records
                if r.name == "vts.services.recording_versions" and r.levelname == "WARNING"]
    assert len(warnings) == 1, [r.getMessage() for r in caplog.records]
    assert str(recording.id) in warnings[0].getMessage()


@pytest.mark.asyncio
async def test_a_blank_transcript_restores_to_an_empty_corpus_without_a_warning(
    factory, tmp_path, caplog
):
    """Entries whose text is all blank index to zero chunks: nothing to index,
    not a failure, so no "re-indexing failed" warning."""
    root = tmp_path / "art"
    async with factory() as session:
        _task, recording, _kept, _gone = await _seed(session, root)
        blank = [
            {"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00", "text": "   "},
            {"start": 5.0, "end": 9.0, "speaker": "SPEAKER_01", "text": ""},
        ]
        _write(root, "outputs/transcript.json", json.dumps({"entries": blank}))
        version_id = await snapshot_version(session, recording, reason="r", include_asr=False)
        session.add(TranscriptChunk(
            recording_id=recording.id, user_id=_USER, chunk_index=0,
            text="stale chunk", start_sec=0.0, end_sec=1.0, speakers=[],
        ))
        await session.commit()

    async with factory() as session:
        recording = await session.get(Recording, recording.id)
        with caplog.at_level("WARNING", logger="vts.services.recording_versions"):
            await restore_version(session, recording, version_id, settings=_SETTINGS)
        await session.commit()

    async with factory() as session:
        chunks = (await session.scalars(
            select(TranscriptChunk).where(TranscriptChunk.recording_id == recording.id)
        )).all()
        assert chunks == []
    warnings = [r.getMessage() for r in caplog.records
                if r.name == "vts.services.recording_versions" and r.levelname == "WARNING"]
    assert warnings == []


@pytest.mark.asyncio
async def test_a_failed_database_restore_leaves_the_files_alone(factory, tmp_path, monkeypatch):
    root = tmp_path / "art"
    async with factory() as session:
        _task, recording, _kept, _gone = await _seed(session, root)
        version_id = await snapshot_version(session, recording, reason="r", include_asr=True)
        await session.commit()

    _write(root, "outputs/summary.md", "# the current run's summary")

    async def _boom(self, recording_id):
        raise RuntimeError("database went away")

    monkeypatch.setattr(Repo, "clear_asr_for_recording", _boom)
    async with factory() as session:
        recording = await session.get(Recording, recording.id)
        with pytest.raises(RuntimeError):
            await restore_version(session, recording, version_id, settings=_SETTINGS)
        await session.rollback()

    assert (root / "outputs/summary.md").read_text(encoding="utf-8") == "# the current run's summary"


# --- copying off the event loop (vts-isid) -----------------------------------


@pytest.mark.asyncio
async def test_a_snapshot_and_a_restore_copy_off_the_event_loop(
    factory, tmp_path, copies_leave_the_loop_free,
):
    root = tmp_path / "art"
    async with factory() as session:
        _task, recording, _kept, _gone = await _seed(session, root)
        version_id = await snapshot_version(session, recording, reason="r", include_asr=True)
        assert len(copies_leave_the_loop_free) == len(_OWNED)
        await restore_version(session, recording, version_id, settings=_SETTINGS)
        assert len(copies_leave_the_loop_free) == 2 * len(_OWNED)


@pytest.mark.asyncio
async def test_a_snapshot_cancelled_while_copying_leaves_nothing(factory, tmp_path, monkeypatch):
    """The copying thread cannot be stopped: the caller returns once it has
    ended, and only then is the unfinished version removed. Otherwise the
    thread would go on writing into a directory that is gone."""
    root = tmp_path / "art"
    real, started, go_on = recording_versions.shutil.copy2, threading.Event(), threading.Event()
    copied = []

    def _copy(src, dst, *args, **kwargs):
        started.set()
        go_on.wait(10)
        copied.append(real(src, dst, *args, **kwargs))

    async with factory() as session:
        _task, recording, _kept, _gone = await _seed(session, root)
        monkeypatch.setattr(recording_versions.shutil, "copy2", _copy)
        caller = asyncio.ensure_future(
            snapshot_version(session, recording, reason="r", include_asr=False)
        )
        while not started.is_set():
            await asyncio.sleep(0.01)
        caller.cancel()
        await asyncio.sleep(0.05)
        assert not caller.done(), "the caller left while the thread was still copying"
        go_on.set()
        with pytest.raises(asyncio.CancelledError):
            await caller

    assert len(copied) == len(_OWNED)
    assert list((root / "versions").iterdir()) == []


# --- files change over whole (vts-isid) ----------------------------------------


# The name a copy has until it is whole.
_HALF = ".{}.restoring"


@pytest.mark.parametrize("fails", [False, True], ids=["restored", "disk full"])
def test_a_reader_never_finds_a_file_missing_or_cut_off(tmp_path, monkeypatch, fails):
    """Pages read the files while a version's are put back: each is the old one
    or the new one, whole, at every moment. So also when a copy fails."""
    root, source = tmp_path / "art", tmp_path / "version"
    names = ["outputs/transcript.txt", "summary/final.md"]
    for rel in names:
        _write(root, rel, "of the run")
        _write(source, rel, "of the version")
    _write(root, "summary/results/user__new.md", "only the run has it")
    real, copied = recording_versions.shutil.copy2, []

    def _copy(src, dst, *args, **kwargs):
        copied.append(src)
        Path(dst).write_text("of the ver", encoding="utf-8")
        for rel in names:
            assert (root / rel).read_text(encoding="utf-8") in ("of the run", "of the version")
        if fails and len(copied) == 2:
            raise OSError("disk full")
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(recording_versions.shutil, "copy2", _copy)
    swap = lambda: recording_versions._swap_files(  # noqa: E731
        root, source, [*names, "summary/results/user__new.md"], {"files": names},
    )
    if fails:
        with pytest.raises(OSError):
            swap()
    else:
        swap()

    found = {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in root.rglob("*") if p.is_file()
    }
    assert found == {
        names[0]: "of the version", names[1]: "of the run" if fails else "of the version",
    }


def test_a_copy_left_by_a_process_that_died_is_no_artefact_and_goes(tmp_path):
    """It lies in the very directories whose every file counts as a result."""
    from vts.api._helpers.artifact_store import (
        archive_artifact_dir, stage_output_files, stage_version_files,
    )

    root = tmp_path / "art"
    kept = ["outputs/transcript.txt", "segments/seg_0.wav", "summary/results/user__memo.md"]
    left = [
        str(Path(rel).with_name(_HALF.format(Path(rel).name)))
        for rel in [*kept, "outputs/preview_SPEAKER_00_0.wav", "summary/window_01.txt"]
    ]
    for rel in kept + left:
        _write(root, rel, "x")
    recording = SimpleNamespace(
        artifact_dir=str(root), transcript_path=None, summary_path=None, redacted_path=None,
        prompt_results=[],
    )

    owned = recording_versions._owned_files(recording)
    assert owned == ["outputs/transcript.txt", "summary/results/user__memo.md"]
    for listed in (stage_output_files, stage_version_files):
        assert set(listed(root, Stage.download, prompts_to_compute=set())) == set(kept)
    # What the steps look for.
    assert [p.name for p in (root / "segments").glob("*.wav")] == ["seg_0.wav"]

    version = _write(root, "versions/001-x/outputs/transcript.txt", "of the version").parents[1]
    in_version = _write(root, f"versions/001-x/{left[0]}", "a version is never touched")
    recording_versions._swap_files(root, version, [], {"files": ["outputs/transcript.txt"]})
    assert not [rel for rel in left if (root / rel).exists()]
    assert in_version.exists()

    _write(root, left[2], "x")
    archive_artifact_dir(str(root), recording)
    assert not (root / left[2]).exists() and (root / kept[2]).exists()
