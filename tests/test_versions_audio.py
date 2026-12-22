"""Derived audio leaves a recording's versions once no run can need it (vts-wzoc).

A version made before a run from Download or Transcription holds the working
audio that run replaced: large, and made again from the source. The texts, the
speaker clips and everything else in it stay for the retention period.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_rerun_lifecycle import (  # noqa: F401 - _no_embeddings is an autouse fixture
    _files,
    _no_embeddings,
    _processor,
    _recording_state,
    _run,
    _targets,
)
from tests.test_reprocess_start import (  # noqa: F401 - _wire_redis is an autouse fixture
    BASE_OPTIONS,
    LLM_MODEL,
    MEMO,
    USER_ID,
    _seed,
    _stage,
    _start,
    _wire_redis,
    _write,
)
from tests.test_versions_retention import NOW, _lockable, _names, _set_run, _sweep, _version
from vts.db.models import Recording, TaskStatus, utcnow
from vts.services.recording_versions import restore_version, version_manifest

AUDIO = [
    "media/audio_16k.wav", "media/audio_16k_trimmed.wav",
    "segments/seg_000.wav", "segments/seg_001.wav",
]
# Everything else a version made for a run from Download holds, written out.
KEPT = [
    "asr.json", "asr/segments_raw.json", "decisions.json",
    "outputs/audio_preprocess.json", "outputs/diarization.json",
    "outputs/language_detection.json", "outputs/llama_model_ready.json",
    "outputs/preview_SPEAKER_00_0.wav", "outputs/redacted_transcript.txt",
    "outputs/segments_manifest.json", "outputs/speaker_matches.json",
    "outputs/speaker_previews.json", "outputs/summary.json", "outputs/summary.md",
    "outputs/summary_chunks.json", "outputs/transcript.json", "outputs/transcript.txt",
    "outputs/window_summaries.json", "summary/chunks.json", "summary/final.json",
    "summary/final.md", "summary/packed_notes.json", f"summary/results/user__{MEMO}.json",
    f"summary/results/user__{MEMO}.md", "summary/window_01.txt", "summary/windows.json",
]


def _tree(directory: Path) -> dict[str, bytes]:
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*")) if p.is_file()
    }


def _manifest(directory: Path) -> dict:
    return json.loads((directory / "manifest.json").read_text(encoding="utf-8"))


async def _rerun_from_download(authed_app, tmp_path, **start):
    """A recording with all its working audio, and a run from Download.
    Returns (factory, root, first run id, recording id, run, base version)."""
    _app, factory = authed_app
    root = tmp_path / "art"
    first, rec_id = await _seed(factory, root)
    _write(root, "media/audio_16k.wav", b"whole")
    for index in range(2):
        _write(root, f"segments/seg_00{index}.wav", b"cut %d" % index)
    run = await _start(
        factory, rec_id, options=start.pop("options", BASE_OPTIONS),
        start_stage=_stage("download"), **start,
    )
    return factory, root, first, rec_id, run, root / "versions" / run.options["base_version"]


async def _process(factory, tmp_path, monkeypatch, run_id) -> None:
    monkeypatch.setattr("vts.pipeline.processor.build_dag_steps", lambda opts: [])
    await _processor(factory, tmp_path, monkeypatch).process_task(run_id)


# --- completion ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_completion_takes_the_working_audio_out_of_every_version(
    authed_app, tmp_path, monkeypatch,
):
    factory, root, _first, _rec, run, base = await _rerun_from_download(authed_app, tmp_path)
    before = _tree(base)
    assert sorted(before) == sorted([*AUDIO, *KEPT, "manifest.json"])
    manifest = _manifest(base)
    assert manifest["files"] == sorted(
        [*AUDIO, *(rel for rel in KEPT if rel not in ("asr.json", "decisions.json"))]
    )
    # Another version of the recording, and the run's own working audio.
    other = _version(root, "007-20261221T080000", NOW.isoformat(), files=[
        "outputs/transcript.txt", "segments/seg_000.wav",
    ])
    _write(root, "versions/007-20261221T080000/segments/seg_000.wav", b"cut")
    _write(root, "media/audio_16k_trimmed.wav", b"the new run's")
    current = _files(root)

    await _process(factory, tmp_path, monkeypatch, run.id)

    assert (await _run(factory, run.id)).status == TaskStatus.completed
    after = _tree(base)
    assert sorted(after) == sorted([*KEPT, "manifest.json"])
    assert {rel: after[rel] for rel in KEPT} == {rel: before[rel] for rel in KEPT}
    assert _manifest(base) == {
        **manifest, "audio_dropped": True,
        "files": [rel for rel in manifest["files"] if rel not in AUDIO],
        "moved_in": [rel for rel in manifest["moved_in"] if rel not in AUDIO],
    }
    assert sorted(_tree(other)) == ["manifest.json", "outputs/transcript.txt"]
    assert _manifest(other)["files"] == ["outputs/transcript.txt"]
    # The recording's own files are not a version's.
    assert {k: v for k, v in _files(root).items() if not k.startswith("logs/")} == {
        k: v for k, v in current.items() if not k.startswith("logs/")
    }


@pytest.mark.asyncio
async def test_the_audio_goes_after_the_completion_and_its_deliveries(
    authed_app, tmp_path, monkeypatch,
):
    from sqlalchemy import select

    from vts.db.models import DeliveryAttempt
    from vts.services import versions_retention

    _app, factory = authed_app
    targets = await _targets(factory, ["a"])
    factory, _root, _first, rec_id, run, base = await _rerun_from_download(
        authed_app, tmp_path,
        options={**BASE_OPTIONS, "delivery": [{"deliver_to": str(targets["a"])}]},
    )
    drop, seen = versions_retention.drop_versions_audio, []

    async def _look(session_factory, recording_id):
        async with factory() as session:
            attempts = (await session.scalars(
                select(DeliveryAttempt.target_id).where(DeliveryAttempt.task_id == run.id)
            )).all()
        seen.append((
            recording_id, (await _run(factory, run.id)).status, list(attempts),
            # The worker's own transaction holds nothing any more.
            await _lockable(factory, rec_id),
        ))
        await drop(session_factory, recording_id)

    monkeypatch.setattr("vts.pipeline.processor.drop_versions_audio", _look)
    await _process(factory, tmp_path, monkeypatch, run.id)

    assert seen == [(rec_id, TaskStatus.completed, [targets["a"]], True)]
    assert not (base / AUDIO[0]).exists()


@pytest.mark.asyncio
async def test_a_failing_removal_does_not_touch_the_completion(
    authed_app, tmp_path, monkeypatch,
):
    from vts.services import versions_retention

    factory, _root, _first, _rec, run, base = await _rerun_from_download(authed_app, tmp_path)

    def _broken(*args):
        raise OSError("disk error")

    with monkeypatch.context() as patched:
        patched.setattr(versions_retention, "_scan", _broken)
        await _process(factory, tmp_path, monkeypatch, run.id)

    assert (await _run(factory, run.id)).status == TaskStatus.completed
    assert (base / AUDIO[0]).read_bytes() == b"whole"
    # The next sweep does it, although the version is new.
    done = await _sweep(factory)
    assert (done.removed, done.audio_dropped, done.failed) == (0, 1, 0)
    # "whole", "trimmed", "cut 0", "cut 1".
    assert done.freed_bytes == 5 + 7 + 5 + 5
    assert sorted(_tree(base)) == sorted([*KEPT, "manifest.json"])


# --- the sweep -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_sweep_drops_audio_whatever_the_age_and_with_retention_off(
    authed_app, tmp_path,
):
    """A version made before this change, by a rerun since cancelled and gone."""
    _app, factory = authed_app
    root = tmp_path / "art"
    await _seed(factory, root)
    name = "001-20261222T115959"
    version = _version(root, name, "2026-12-22T11:59:59+00:00", files=[
        "media/audio_16k_trimmed.wav", "outputs/preview_SPEAKER_00_0.wav", "outputs/transcript.txt",
    ])
    _write(root, f"versions/{name}/media/audio_16k_trimmed.wav", b"trimmed")
    _write(root, f"versions/{name}/outputs/preview_SPEAKER_00_0.wav", b"clip")

    done = await _sweep(factory, days=0)

    assert (done.removed, done.audio_dropped, done.freed_bytes) == (0, 1, 7)
    assert sorted(_tree(version)) == [
        "manifest.json", "outputs/preview_SPEAKER_00_0.wav", "outputs/transcript.txt",
    ]
    assert _manifest(version)["files"] == [
        "outputs/preview_SPEAKER_00_0.wav", "outputs/transcript.txt",
    ]
    again = await _sweep(factory, days=0)
    assert (again.audio_dropped, again.freed_bytes) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", ["queued", "running", "waiting", "paused", "awaiting_input", "failed", "canceled"],
)
async def test_an_unfinished_rerun_keeps_all_of_its_versions_audio(authed_app, tmp_path, status):
    from vts.services.versions_retention import drop_versions_audio

    factory, _root, _first, rec_id, run, base = await _rerun_from_download(authed_app, tmp_path)
    before = _tree(base)
    await _set_run(factory, run.id, TaskStatus(status))

    await drop_versions_audio(factory, rec_id)
    done = await _sweep(factory)

    assert _tree(base) == before
    assert (done.audio_dropped, done.unfinished) == (0, 1)


@pytest.mark.asyncio
async def test_other_files_that_look_like_audio_and_unsettled_versions_stay(authed_app, tmp_path):
    _app, factory = authed_app
    root = tmp_path / "art"
    await _seed(factory, root)
    fresh = NOW.isoformat()
    names = ["001-20261222T110000", "002-20261222T110000", ".tmp-003-20261222T110000"]
    _version(root, names[0], fresh, files=[])
    for rel in (
        "media/audio.combined.wav", "media/audio.original.wav", "media/audio_16k.wav.bak",
        "outputs/media/audio_16k.wav", "segments/deep/seg_000.wav",
    ):
        _write(root, f"versions/{names[0]}/{rel}", b"x")
    _version(root, names[1], fresh, files=["segments/a.wav"], pending_move=True)
    _version(root, names[2], fresh, files=["segments/a.wav"])
    for name in names[1:]:
        _write(root, f"versions/{name}/segments/a.wav", b"only copy")
    before = _tree(root / "versions")

    done = await _sweep(factory)

    assert _tree(root / "versions") == before
    assert (done.audio_dropped, done.failed) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(("archived", "dropped"), [(False, 0), (True, 1)])
async def test_audio_without_its_source_stays_unless_the_user_archived_it(
    authed_app, tmp_path, archived, dropped,
):
    """Without the source it cannot be made again. An archive is the user's
    word to free the recording's audio, and ends its processing."""
    _app, factory = authed_app
    root = tmp_path / "art"
    _first, rec_id = await _seed(factory, root)
    (root / "media/audio.original.m4a").unlink()
    _write(root, "media/audio.original.m4a.probe.json", "{}")
    _version(root, "001-20261222T110000", NOW.isoformat(), files=["segments/a.wav"])
    audio = _write(root, "versions/001-20261222T110000/segments/a.wav", b"cut")
    if archived:
        async with factory() as session:
            (await session.get(Recording, rec_id)).archived_at = utcnow()
            await session.commit()

    done = await _sweep(factory)

    assert (done.audio_dropped, audio.exists()) == (dropped, not archived)


# --- a crash in between, and restoring ------------------------------------------


@pytest.mark.asyncio
async def test_a_crash_between_manifest_and_files_is_finished_by_the_next_sweep(
    authed_app, tmp_path, monkeypatch,
):
    from vts.services import versions_retention

    factory, root, _first, rec_id, run, base = await _rerun_from_download(authed_app, tmp_path)
    await _set_run(factory, run.id, TaskStatus.completed, rerun_completed=True)
    seen = []

    def _dies(path):
        seen.append(_manifest(base)["files"])
        raise OSError("killed")

    with monkeypatch.context() as patched:
        patched.setattr(versions_retention, "_unlink", _dies)
        done = await _sweep(factory)

    # The manifest came first, and lists nothing that may be gone.
    assert [rel for rel in seen[0] if rel in AUDIO] == []
    assert (done.audio_dropped, done.failed) == (0, 1)
    assert (base / AUDIO[0]).is_file()
    async with factory() as session:
        await restore_version(session, await session.get(Recording, rec_id), base.name)
        await session.rollback()
    assert not (root / AUDIO[0]).exists()

    done = await _sweep(factory)
    assert (done.audio_dropped, done.failed) == (1, 0)
    assert sorted(_tree(base)) == sorted([*KEPT, "manifest.json"])


@pytest.mark.asyncio
@pytest.mark.parametrize("start", ["download", "transcription", "diarization"])
async def test_a_version_without_its_audio_restores_and_can_be_processed_again(
    authed_app, tmp_path, start,
):
    from vts.pipeline.steps.base import StepState
    from vts.pipeline.steps.registry import resolve_step
    from vts.services.storage import ensure_task_dirs

    factory, root, first, rec_id, run, base = await _rerun_from_download(authed_app, tmp_path)
    await _set_run(factory, run.id, TaskStatus.completed, rerun_completed=True)
    _write(root, "media/audio_16k_trimmed.wav", b"the new run's")
    assert (await _sweep(factory)).audio_dropped == 1

    async with factory() as session:
        await restore_version(session, await session.get(Recording, rec_id), base.name)
        await session.commit()

    assert (await _recording_state(factory, rec_id))["source_task_id"] == first
    files = _files(root)
    held = _tree(base)
    listed = version_manifest(SimpleNamespace(artifact_dir=str(root)), base.name)["files"]
    assert {rel: files[rel] for rel in listed} == {rel: held[rel] for rel in listed}
    assert [rel for rel in AUDIO if rel in files] == []

    # The next run makes the audio again from the source: the steps that do it
    # are not done, although a start inserts the earlier ones as completed.
    again = await _start(factory, rec_id, options=BASE_OPTIONS, start_stage=_stage(start))
    ctx = SimpleNamespace(
        settings=SimpleNamespace(llm_model=LLM_MODEL), session_factory=factory,
        task_flag=lambda options, key, default: bool(options.get(key, default)),
    )
    done = {}
    for name in ("download", "extract_audio", "trim_initial_silence"):
        done[name] = await resolve_step(name).already_done(ctx, StepState(
            task_id=again.id, user_id=str(USER_ID), dirs=ensure_task_dirs(root),
            logger=None, task_options={}, recording_id=rec_id,
        ))
    assert done == {"download": True, "extract_audio": False, "trim_initial_silence": False}


def test_the_list_is_part_of_the_stage_tables():
    """A version holds only what the tables name, so the audio is found there;
    everything else they name that ends in .wav is a speaker clip."""
    from vts.api._helpers.artifact_store import (
        DERIVED_AUDIO_GLOBS,
        STAGE_OUTPUT_GLOBS,
        VERSIONED_STAGE_GLOBS,
        is_derived_audio,
    )

    assert DERIVED_AUDIO_GLOBS == (
        "media/audio_16k.wav", "media/audio_16k_trimmed.wav", "segments/*",
    )
    named = {
        glob for table in (STAGE_OUTPUT_GLOBS, VERSIONED_STAGE_GLOBS)
        for globs in table.values() for glob in globs
    }
    assert set(DERIVED_AUDIO_GLOBS) <= named
    assert {g for g in named - set(DERIVED_AUDIO_GLOBS) if g.startswith("media/") or ".wav" in g} == {
        "outputs/preview_*.wav",
    }
    assert [is_derived_audio(rel) for rel in (*AUDIO, "segments/a/b.wav", "x/segments/a.wav")] == [
        True, True, True, True, False, False,
    ]




@pytest.mark.asyncio
async def test_in_thread_survives_a_second_cancel_until_the_thread_ends():
    """The recording's lock must outlive the thread: a second cancel while the
    first is waiting must not let the caller return early."""
    import asyncio
    import threading

    from vts.services.versions_retention import _in_thread

    started = threading.Event()
    release = threading.Event()

    def blocked() -> str:
        started.set()
        release.wait(10)
        return "done"

    caller = asyncio.ensure_future(_in_thread(blocked))
    while not started.is_set():
        await asyncio.sleep(0.01)
    caller.cancel()
    await asyncio.sleep(0.05)
    caller.cancel()
    await asyncio.sleep(0.05)
    assert not caller.done(), "the caller returned while the thread still ran"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await caller
