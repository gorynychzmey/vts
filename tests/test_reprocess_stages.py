"""Pipeline stages a reprocess can start from, and which one a change reaches.

The stages are user-facing groups over the DAG (vts-6ybt). The expected
mappings below are written out as literals on purpose: deriving them from
`STAGE_STEPS` would let the test agree with whatever the module says.
"""
from __future__ import annotations

import pytest

from vts.pipeline.types import DAG_HEAD
from vts.services.recording_meta import ORDER_OPTION_KEYS
from vts.services.reprocess_stages import (
    PARAMETER_STAGE,
    Stage,
    changed_prompt_refs,
    first_changed_stage,
    selectable_stages,
    stage_of_step,
)

_TARGET_A = "11111111-1111-1111-1111-111111111111"
_TARGET_B = "22222222-2222-2222-2222-222222222222"

_BASE = {
    "language": "ru",
    "audio_only": False,
    "transcript": True,
    "diarize": True,
    "speaker_no_manual_stop": False,
    "prompts": ["system:summary", "user:memo"],
    "delivery": [{"deliver_to": _TARGET_A}, {"deliver_to": _TARGET_B, "variant": "summary"}],
}


def test_stage_values_and_order():
    assert [s.value for s in Stage] == [
        "download", "transcription", "diarization", "speaker_matching",
        "clean_text", "prompts", "delivery",
    ]


_EXPECTED_STEP_STAGE = {
    "download": "download",
    "extract_audio": "download",
    "trim_initial_silence": "download",
    "segment_audio": "download",
    "detect_language": "transcription",
    "transcribe_segments": "transcription",
    "diarize": "diarization",
    "merge_transcript": "diarization",
    "prepare_llama_model": "clean_text",
    "match_speakers": "speaker_matching",
    "prepare_summary_chunks": "clean_text",
    "summarize_windows": "clean_text",
    "pack_window_notes": "clean_text",
    "summarize_final": "prompts",
    "finalize:user:x": "prompts",
}


def test_stage_of_every_dag_step():
    # The literal table covers the whole DAG: a step added to DAG_HEAD without
    # a stage fails here rather than at the first reprocess.
    assert set(_EXPECTED_STEP_STAGE) == set(DAG_HEAD) | {"summarize_final", "finalize:user:x"}
    for step, stage in _EXPECTED_STEP_STAGE.items():
        assert stage_of_step(step) == Stage(stage), step


def test_stage_of_an_unknown_step_raises():
    with pytest.raises(KeyError):
        stage_of_step("no_such_step")


def test_every_order_option_has_a_stage():
    assert set(PARAMETER_STAGE) == set(ORDER_OPTION_KEYS)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"audio_only": True}, "download"),
        ({"language": "de"}, "transcription"),
        ({"transcript": False}, "transcription"),
        ({"diarize": False}, "diarization"),
        ({"speaker_no_manual_stop": True}, "speaker_matching"),
        ({"prompts": ["system:summary", "user:other"]}, "prompts"),
        ({"delivery": [{"deliver_to": _TARGET_A}]}, "delivery"),
        # A changed variant is a changed delivery.
        ({"delivery": [{"deliver_to": _TARGET_A},
                       {"deliver_to": _TARGET_B, "variant": "raw"}]}, "delivery"),
        # The earliest of several changes wins.
        ({"prompts": [], "diarize": False, "language": "en"}, "transcription"),
    ],
)
def test_first_changed_stage(change, expected):
    new = {**_BASE, **change}
    assert first_changed_stage(_BASE, new) == Stage(expected)


def test_first_changed_stage_is_none_when_nothing_changed():
    assert first_changed_stage(_BASE, dict(_BASE)) is None


def test_reordered_prompts_and_delivery_are_not_a_change():
    new = {
        **_BASE,
        "prompts": [{"source": "user", "id": "memo"}, "system:summary"],
        "delivery": [{"deliver_to": _TARGET_B, "variant": "summary"}, {"deliver_to": _TARGET_A}],
    }
    assert first_changed_stage(_BASE, new) is None


def test_absent_keys_read_as_their_defaults():
    # A snapshot from an older run may lack keys the dialog now sends with
    # their default values; that is not a change.
    old = {"prompts": ["system:summary"]}
    new = {
        "language": None, "audio_only": False, "transcript": True, "diarize": False,
        "speaker_no_manual_stop": False, "prompts": ["system:summary"], "delivery": [],
    }
    assert first_changed_stage(old, new) is None
    assert first_changed_stage(None, new) is None
    # Language spelling is not a change either.
    assert first_changed_stage({"language": "RU "}, {"language": "ru"}) is None


def test_changed_prompt_refs():
    old = {"prompts": ["user:a", "user:b"]}
    new = {"prompts": ["user:b", "user:c"]}
    assert changed_prompt_refs(old, new) == ({"user:c"}, {"user:a"})


def test_changed_prompt_refs_accepts_dict_refs():
    old = {"prompts": [{"source": "user", "id": "a"}]}
    new = {"prompts": ["user:a", {"source": "system", "id": "summary"}]}
    assert changed_prompt_refs(old, new) == ({"system:summary"}, set())


def test_selectable_stages():
    assert selectable_stages(None) == list(Stage)
    assert len(selectable_stages(None)) == 7
    assert selectable_stages(Stage.diarization) == [
        Stage.download, Stage.transcription, Stage.diarization,
    ]
    assert selectable_stages(Stage.delivery) == list(Stage)


def test_stages_compare_in_pipeline_order_not_alphabetically():
    # Alphabetically "delivery" < "prompts" and "transcription" > "speaker_matching".
    assert Stage.prompts < Stage.delivery
    assert Stage.delivery > Stage.prompts
    assert Stage.download <= Stage.transcription
    assert Stage.speaker_matching < Stage.clean_text
    assert Stage.transcription >= Stage.transcription
    shuffled = [Stage.delivery, Stage.clean_text, Stage.download, Stage.prompts,
                Stage.speaker_matching, Stage.transcription, Stage.diarization]
    assert [s.value for s in sorted(shuffled)] == [
        "download", "transcription", "diarization", "speaker_matching",
        "clean_text", "prompts", "delivery",
    ]


def test_a_stage_value_string_compares_in_pipeline_order():
    # A plain str left to str's own comparison would answer alphabetically.
    assert (Stage.delivery < "prompts") is False
    assert (Stage.delivery > "prompts") is True
    assert ("prompts" < Stage.delivery) is True
    assert (Stage.transcription <= "speaker_matching") is True


def test_an_unknown_string_cannot_be_ordered_against_a_stage():
    with pytest.raises(TypeError):
        Stage.prompts < "nonsense"  # noqa: B015


def test_a_non_string_operand_gets_its_reflected_comparison():
    """`NotImplemented`, not a TypeError of our own: the other operand's
    reflected method is asked, and Python raises only when nobody answers."""

    class _Other:
        def __gt__(self, other):
            return "reflected"

    assert (Stage.prompts < _Other()) == "reflected"
    with pytest.raises(TypeError):
        Stage.prompts < 3  # noqa: B015


def test_run_input_is_not_a_changed_setting():
    """The recording keeps its run input next to the order; it is not a
    setting, so it never moves the first changed stage."""
    from vts.services.reprocess_stages import first_changed_stage

    order = {"language": "ru", "transcript": True, "prompts": ["system:summary"]}
    with_input = {
        **order,
        "source_files": [{"name": "a.mp3", "offset_sec": 0.0, "duration_sec": 3.0}],
        "source_files_order": "filename",
        "source_files_kind": "audio",
    }
    assert first_changed_stage(with_input, order) is None
    assert first_changed_stage(order, with_input) is None
