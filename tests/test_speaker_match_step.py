import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from vts.pipeline.steps.speaker_match import MatchSpeakersStep, decide_pause


def test_all_auto_no_pause():
    matches = {"S0": {"outcome": "auto"}, "S1": {"outcome": "auto"}}
    assert decide_pause(matches, no_stop=False) is False


def test_grey_pauses_when_stop_allowed():
    matches = {"S0": {"outcome": "auto"}, "S1": {"outcome": "grey"}}
    assert decide_pause(matches, no_stop=False) is True


def test_no_stop_flag_never_pauses():
    matches = {"S0": {"outcome": "miss"}, "S1": {"outcome": "grey"}}
    assert decide_pause(matches, no_stop=True) is False


def test_noise_speaker_alone_does_not_pause():
    # A speaker flagged as noise (e.g. no transcript entries — overlapping voices
    # Whisper never transcribed) has nothing to resolve, so it must not hold the
    # task at awaiting_input on its own even with a non-auto outcome.
    matches = {"S0": {"outcome": "auto"}, "S1": {"outcome": "miss", "noise": True}}
    assert decide_pause(matches, no_stop=False) is False


def test_real_unresolved_speaker_still_pauses_alongside_noise():
    # Noise speakers are ignored, but a genuine non-auto speaker still pauses.
    matches = {
        "S0": {"outcome": "miss", "noise": True},
        "S1": {"outcome": "grey", "noise": False},
    }
    assert decide_pause(matches, no_stop=False) is True


def test_labels_without_entries_flags_silent_clusters():
    from vts.pipeline.steps.speaker_match import labels_without_entries
    diar_labels = {"SPEAKER_00", "SPEAKER_01", "SPEAKER_02"}
    entries = [
        {"speaker": "SPEAKER_00", "text": "привет"},
        {"speaker": "SPEAKER_02", "text": "и тебе"},
        {"speaker": None, "text": "undiarized bit"},
    ]
    # SPEAKER_01 has a diarization cluster but not a single transcript entry.
    assert labels_without_entries(diar_labels, entries) == {"SPEAKER_01"}


def test_labels_without_entries_empty_when_all_spoke():
    from vts.pipeline.steps.speaker_match import labels_without_entries
    diar_labels = {"SPEAKER_00", "SPEAKER_01"}
    entries = [{"speaker": "SPEAKER_00"}, {"speaker": "SPEAKER_01"}]
    assert labels_without_entries(diar_labels, entries) == set()


# --- MatchSpeakersStep.run, stubbed repo/ctx ---------------------------------


class _FakeSpeaker:
    def __init__(self, id_, name):
        self.id = id_
        self.name = name


class _FakeRepo:
    def __init__(self, ranked_by_label: dict) -> None:
        self._ranked_by_label = ranked_by_label
        self.calls: list[tuple] = []

    async def nearest_speakers(self, user_id, embedding, embedding_model, limit=None):
        # nearest_speakers is called once per (label, vector); we key results by
        # the vector's identity via the embedding list itself, matched by caller.
        self.calls.append((user_id, embedding, embedding_model, limit))
        return self._ranked_for(embedding)

    def _ranked_for(self, embedding):
        key = tuple(embedding)
        return self._ranked_by_label.get(key, [])

    # Recording decisions when no human is needed.
    decisions: list[dict]
    decided: dict = {}

    async def decisions_for_recording(self, user_id, recording_id):
        return dict(self.decided)

    async def record_decision(self, **kwargs):
        self.__dict__.setdefault("decisions", []).append(kwargs)

    recording = SimpleNamespace(id=uuid.UUID("00000000-0000-0000-0000-000000000ec0"))

    async def get_task_by_id(self, task_id):
        return None

    async def commit(self):
        return None


class _FakeSession:
    async def __aenter__(self):
        return self

    async def commit(self):
        return None

    async def __aexit__(self, *exc):
        return False


class _FakeSessionFactory:
    def __call__(self):
        return _FakeSession()


def _dirs(tmp_path: Path) -> dict[str, Path]:
    for name in ("media", "outputs", "segments", "logs"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    return {name: tmp_path / name for name in ("media", "outputs", "segments", "logs")}


def _state(dirs: dict[str, Path], options: dict) -> SimpleNamespace:
    import logging

    return SimpleNamespace(
        task_id=uuid.uuid4(),
        user_id=str(uuid.uuid4()),
        dirs=dirs,
        logger=logging.getLogger("test"),
        task_options=options,
        recording_id=_FakeRepo.recording.id,
    )


def _ctx(
    repo: _FakeRepo,
    *,
    auto=0.25,
    candidate=0.55,
    candidates_cap=100,
    min_speaker_share=0.05,
    noise_max_distance=0.25,
) -> SimpleNamespace:
    def task_flag(options, key, *, default):
        value = options.get(key, default)
        return bool(value)

    return SimpleNamespace(
        settings=SimpleNamespace(
            diarization_enabled_default=False,
            speaker_match_max_distance_auto=auto,
            speaker_match_max_distance_candidate=candidate,
            speaker_match_candidates_cap=candidates_cap,
            diarization_min_speaker_share=min_speaker_share,
            diarization_noise_max_distance=noise_max_distance,
        ),
        session_factory=_FakeSessionFactory(),
        task_flag=task_flag,
    )


@pytest.fixture(autouse=True)
def _patch_repo(monkeypatch):
    """MatchSpeakersStep.run constructs Repo(session) itself via `Repo(session)`.
    Patch that name in the step module so the (fake) session it's given is
    handed straight back as the repo — tests then just point the fake
    session's `_repo_override` at whichever _FakeRepo they want used."""
    import vts.pipeline.steps.speaker_match as mod

    monkeypatch.setattr(mod, "Repo", lambda session: session._repo_override)
    yield


def _wire_repo_override(ctx: SimpleNamespace, repo: _FakeRepo) -> None:
    # Sessions are created fresh per `async with`; stash the repo as a class
    # attribute so every session instance the factory hands out carries it.
    class _Session(_FakeSession):
        _repo_override = repo

    ctx.session_factory = lambda: _Session()


async def test_run_writes_speaker_matches_json_all_auto(tmp_path: Path) -> None:
    dirs = _dirs(tmp_path)
    write_diar = {
        "embedding_model": "ecapa",
        "embeddings": {"SPEAKER_00": [0.0, 0.0]},
    }
    (dirs["outputs"] / "diarization.json").write_text(json.dumps(write_diar), encoding="utf-8")

    sp = _FakeSpeaker(uuid.uuid4(), "Alice")
    repo = _FakeRepo({(0.0, 0.0): [(sp, 0.1)]})
    ctx = _ctx(repo)
    _wire_repo_override(ctx, repo)
    st = _state(dirs, {"diarize": True})

    result = await MatchSpeakersStep().run(ctx, st)

    assert result is True
    payload = json.loads((dirs["outputs"] / "speaker_matches.json").read_text(encoding="utf-8"))
    assert payload["SPEAKER_00"]["outcome"] == "auto"
    assert payload["SPEAKER_00"]["speaker_id"] == str(sp.id)
    assert payload["SPEAKER_00"]["distance"] == 0.1
    assert payload["SPEAKER_00"]["candidates"] == [
        {"speaker_id": str(sp.id), "name": "Alice", "distance": 0.1}
    ]


async def test_run_passes_candidates_cap_as_limit_to_nearest_speakers(tmp_path: Path) -> None:
    """The step must pass settings.speaker_match_candidates_cap as `limit` to
    nearest_speakers — a generous pathology guard, not a UX top-N (the
    dropdown needs ALL candidates; see docs/superpowers/specs/
    2026-07-17-speaker-registry-design.md, "Диалог голосов задачи")."""
    dirs = _dirs(tmp_path)
    write_diar = {
        "embedding_model": "ecapa",
        "embeddings": {"SPEAKER_00": [0.0, 0.0]},
    }
    (dirs["outputs"] / "diarization.json").write_text(json.dumps(write_diar), encoding="utf-8")

    sp = _FakeSpeaker(uuid.uuid4(), "Alice")
    repo = _FakeRepo({(0.0, 0.0): [(sp, 0.1)]})
    ctx = _ctx(repo, candidates_cap=42)
    _wire_repo_override(ctx, repo)
    st = _state(dirs, {"diarize": True})

    await MatchSpeakersStep().run(ctx, st)

    assert len(repo.calls) == 1
    _user_id, _embedding, _model, limit = repo.calls[0]
    assert limit == 42


async def test_run_pauses_when_grey_and_stops_allowed(tmp_path: Path) -> None:
    from vts.pipeline.processor import TaskAwaitingInput

    dirs = _dirs(tmp_path)
    write_diar = {
        "embedding_model": "ecapa",
        "embeddings": {"SPEAKER_00": [0.0, 0.0]},
    }
    (dirs["outputs"] / "diarization.json").write_text(json.dumps(write_diar), encoding="utf-8")

    sp = _FakeSpeaker(uuid.uuid4(), "Bob")
    # distance 0.4 -> grey with default thresholds (auto<=0.25, candidate<=0.55)
    repo = _FakeRepo({(0.0, 0.0): [(sp, 0.4)]})
    ctx = _ctx(repo)
    _wire_repo_override(ctx, repo)
    st = _state(dirs, {"diarize": True})

    with pytest.raises(TaskAwaitingInput) as exc_info:
        await MatchSpeakersStep().run(ctx, st)

    assert exc_info.value.step == "match_speakers"
    payload = json.loads((dirs["outputs"] / "speaker_matches.json").read_text(encoding="utf-8"))
    assert payload["SPEAKER_00"]["outcome"] == "grey"
    assert payload["SPEAKER_00"]["speaker_id"] is None


async def test_run_no_stop_flag_skips_pause_even_with_grey(tmp_path: Path) -> None:
    dirs = _dirs(tmp_path)
    write_diar = {
        "embedding_model": "ecapa",
        "embeddings": {"SPEAKER_00": [0.0, 0.0]},
    }
    (dirs["outputs"] / "diarization.json").write_text(json.dumps(write_diar), encoding="utf-8")

    sp = _FakeSpeaker(uuid.uuid4(), "Bob")
    repo = _FakeRepo({(0.0, 0.0): [(sp, 0.4)]})
    ctx = _ctx(repo)
    _wire_repo_override(ctx, repo)
    st = _state(dirs, {"diarize": True, "speaker_no_manual_stop": True})

    result = await MatchSpeakersStep().run(ctx, st)

    assert result is True


async def test_run_skips_when_diarize_disabled(tmp_path: Path) -> None:
    dirs = _dirs(tmp_path)
    repo = _FakeRepo({})
    ctx = _ctx(repo)
    _wire_repo_override(ctx, repo)
    st = _state(dirs, {"diarize": False})

    result = await MatchSpeakersStep().run(ctx, st)

    assert result is True
    assert not (dirs["outputs"] / "speaker_matches.json").exists()


async def test_run_skips_when_no_diarization_json(tmp_path: Path) -> None:
    dirs = _dirs(tmp_path)
    repo = _FakeRepo({})
    ctx = _ctx(repo)
    _wire_repo_override(ctx, repo)
    st = _state(dirs, {"diarize": True})

    result = await MatchSpeakersStep().run(ctx, st)

    assert result is True
    assert not (dirs["outputs"] / "speaker_matches.json").exists()


def test_already_done_when_speaker_matches_json_exists(tmp_path: Path) -> None:
    import asyncio

    dirs = _dirs(tmp_path)
    (dirs["outputs"] / "speaker_matches.json").write_text("{}", encoding="utf-8")
    st = _state(dirs, {"diarize": True})
    ctx = _ctx(_FakeRepo({}))

    done = asyncio.run(MatchSpeakersStep().already_done(ctx, st))

    assert done is True


def test_match_speakers_is_in_the_dag_after_diarize() -> None:
    from vts.pipeline.types import DAG_HEAD

    assert "match_speakers" in DAG_HEAD
    assert DAG_HEAD.index("diarize") < DAG_HEAD.index("match_speakers")
    assert DAG_HEAD.index("match_speakers") < DAG_HEAD.index("prepare_summary_chunks")


def test_match_speakers_resolves_from_the_registry() -> None:
    from vts.pipeline.steps.registry import resolve_step

    assert isinstance(resolve_step("match_speakers"), MatchSpeakersStep)


async def test_run_writes_noise_and_share_into_speaker_matches(tmp_path: Path) -> None:
    """SPEAKER_ECHO is a tiny sliver (1s out of 101s) whose embedding is
    identical to the dominant SPEAKER_00 -> auto-flagged as noise (echo of the
    dominant speaker). SPEAKER_01 is a real, acoustically distinct third
    speaker with a healthy share -> never noise. SPEAKER_00 dominates the
    recording -> never noise either, regardless of share/distance math."""
    dirs = _dirs(tmp_path)
    write_diar = {
        "embedding_model": "ecapa",
        "segments": [
            {"start": 0.0, "end": 100.0, "speaker": "SPEAKER_00"},
            {"start": 100.0, "end": 101.0, "speaker": "SPEAKER_ECHO"},
            {"start": 101.0, "end": 121.0, "speaker": "SPEAKER_01"},
        ],
        "embeddings": {
            "SPEAKER_00": [1.0, 0.0],
            "SPEAKER_ECHO": [1.0, 0.0],
            "SPEAKER_01": [0.0, 1.0],
        },
    }
    (dirs["outputs"] / "diarization.json").write_text(json.dumps(write_diar), encoding="utf-8")

    sp0 = _FakeSpeaker(uuid.uuid4(), "Alice")
    sp1 = _FakeSpeaker(uuid.uuid4(), "Bob")
    repo = _FakeRepo(
        {
            (1.0, 0.0): [(sp0, 0.1)],
            (0.0, 1.0): [(sp1, 0.1)],
        }
    )
    ctx = _ctx(repo)
    _wire_repo_override(ctx, repo)
    st = _state(dirs, {"diarize": True, "speaker_no_manual_stop": True})

    result = await MatchSpeakersStep().run(ctx, st)

    assert result is True
    matches = json.loads((dirs["outputs"] / "speaker_matches.json").read_text(encoding="utf-8"))
    assert "share" in matches["SPEAKER_00"]
    assert "noise" in matches["SPEAKER_00"]
    # tiny speaker whose embedding echoes the dominant one is auto-noise
    assert matches["SPEAKER_ECHO"]["noise"] is True
    # dominant speaker is never noise
    assert matches["SPEAKER_00"]["noise"] is False
    # real, distinct, non-marginal speaker is never noise
    assert matches["SPEAKER_01"]["noise"] is False
    assert matches["SPEAKER_00"]["share"] == pytest.approx(100.0 / 121.0)
    assert matches["SPEAKER_ECHO"]["share"] == pytest.approx(1.0 / 121.0)
    assert matches["SPEAKER_01"]["share"] == pytest.approx(20.0 / 121.0)
    # seconds = raw diarized speaking time (vts-552), the honest per-speaker
    # duration the UI shows — NOT share * media length.
    assert matches["SPEAKER_00"]["seconds"] == pytest.approx(100.0)
    assert matches["SPEAKER_ECHO"]["seconds"] == pytest.approx(1.0)
    assert matches["SPEAKER_01"]["seconds"] == pytest.approx(20.0)


@pytest.mark.asyncio
async def test_run_flags_speaker_without_transcript_entries_as_noise(tmp_path: Path) -> None:
    """SPEAKER_SILENT has a diarization cluster but no transcript entry — several
    voices landed in one interval and Whisper produced no words for it. It must be
    auto-flagged noise (nothing to resolve) regardless of acoustic distance, and
    must not hold the task at awaiting_input."""
    dirs = _dirs(tmp_path)
    write_diar = {
        "embedding_model": "ecapa",
        "segments": [
            {"start": 0.0, "end": 100.0, "speaker": "SPEAKER_00"},
            {"start": 100.0, "end": 105.0, "speaker": "SPEAKER_SILENT"},
        ],
        "embeddings": {
            # Acoustically distinct, so auto_noise_labels would NOT flag it —
            # only the no-entry rule can.
            "SPEAKER_00": [1.0, 0.0],
            "SPEAKER_SILENT": [0.0, 1.0],
        },
    }
    (dirs["outputs"] / "diarization.json").write_text(json.dumps(write_diar), encoding="utf-8")
    # transcript.json carries entries for SPEAKER_00 only; SPEAKER_SILENT never spoke.
    transcript = {
        "entries": [
            {"start": 0.0, "end": 100.0, "text": "весь разговор", "speaker": "SPEAKER_00"},
        ]
    }
    (dirs["outputs"] / "transcript.json").write_text(json.dumps(transcript), encoding="utf-8")

    sp0 = _FakeSpeaker(uuid.uuid4(), "Alice")
    repo = _FakeRepo({(1.0, 0.0): [(sp0, 0.1)], (0.0, 1.0): []})
    ctx = _ctx(repo)
    _wire_repo_override(ctx, repo)
    st = _state(dirs, {"diarize": True})

    result = await MatchSpeakersStep().run(ctx, st)

    # No non-auto, non-noise speaker remains -> task completes, no pause raised.
    assert result is True
    matches = json.loads((dirs["outputs"] / "speaker_matches.json").read_text(encoding="utf-8"))
    assert matches["SPEAKER_SILENT"]["noise"] is True
    assert matches["SPEAKER_00"]["noise"] is False


async def test_run_records_decisions_when_every_voice_matched(tmp_path: Path) -> None:
    """Names in the transcript come from saved decisions; a task whose voices
    all matched must not finish as "Speaker 1/2" until someone presses Save."""
    dirs = _dirs(tmp_path)
    diar = {"embedding_model": "ecapa", "embeddings": {"SPEAKER_00": [0.0, 0.0], "SPEAKER_01": [1.0, 1.0]}}
    (dirs["outputs"] / "diarization.json").write_text(json.dumps(diar), encoding="utf-8")
    alice, bob = _FakeSpeaker(uuid.uuid4(), "Alice"), _FakeSpeaker(uuid.uuid4(), "Bob")
    repo = _FakeRepo({(0.0, 0.0): [(alice, 0.1)], (1.0, 1.0): [(bob, 0.12)]})
    ctx = _ctx(repo)
    _wire_repo_override(ctx, repo)

    assert await MatchSpeakersStep().run(ctx, _state(dirs, {"diarize": True})) is True

    by_label = {d["speaker_label"]: d for d in repo.decisions}
    assert by_label["SPEAKER_00"]["speaker_id"] == alice.id
    assert by_label["SPEAKER_01"]["speaker_id"] == bob.id
    assert {d["outcome"] for d in repo.decisions} == {"auto_matched"}
    assert all(d["voice_sample_id"] is None for d in repo.decisions)
    # The bindings belong to the recording the task produced (vts-0ze3).
    assert [d["recording_id"] for d in repo.decisions] == [repo.recording.id] * 2


async def test_an_unmatched_voice_gets_no_decision(tmp_path: Path) -> None:
    """The dialog tells "decided: anonymous" from "not decided" by whether a
    decision exists, so an unmatched voice must have none. While the run waits
    for the dialog nothing is recorded; without a stop the matched voice is."""
    dirs = _dirs(tmp_path)
    diar = {"embedding_model": "ecapa", "embeddings": {"SPEAKER_00": [0.0, 0.0], "SPEAKER_01": [1.0, 1.0]}}
    (dirs["outputs"] / "diarization.json").write_text(json.dumps(diar), encoding="utf-8")
    alice = _FakeSpeaker(uuid.uuid4(), "Alice")
    repo = _FakeRepo({(0.0, 0.0): [(alice, 0.1)], (1.0, 1.0): [(alice, 0.4)]})
    ctx = _ctx(repo)
    _wire_repo_override(ctx, repo)

    from vts.pipeline.processor import TaskAwaitingInput

    with pytest.raises(TaskAwaitingInput):
        await MatchSpeakersStep().run(ctx, _state(dirs, {"diarize": True}))
    assert getattr(repo, "decisions", []) == []

    # speaker_no_manual_stop: the task does not pause, yet SPEAKER_01 is unresolved.
    assert await MatchSpeakersStep().run(ctx, _state(dirs, {"diarize": True, "speaker_no_manual_stop": True})) is True
    assert [(d["speaker_label"], d["speaker_id"], d["outcome"]) for d in repo.decisions] == [
        ("SPEAKER_00", alice.id, "auto_matched"),
    ]


async def test_a_rerun_keeps_what_the_user_saved(tmp_path: Path) -> None:
    dirs = _dirs(tmp_path)
    diar = {"embedding_model": "ecapa", "embeddings": {"SPEAKER_00": [0.0, 0.0]}}
    (dirs["outputs"] / "diarization.json").write_text(json.dumps(diar), encoding="utf-8")
    alice = _FakeSpeaker(uuid.uuid4(), "Alice")
    repo = _FakeRepo({(0.0, 0.0): [(alice, 0.1)]})
    repo.decided = {"SPEAKER_00": {"speaker_id": None, "name": None, "is_noise": False}}
    ctx = _ctx(repo)
    _wire_repo_override(ctx, repo)

    assert await MatchSpeakersStep().run(ctx, _state(dirs, {"diarize": True})) is True
    assert getattr(repo, "decisions", []) == []
