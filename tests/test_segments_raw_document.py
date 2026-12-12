"""asr/segments_raw.json is written from each segment's payload, composed once
(vts-ummq): recomposing and realigning is real work, and the file used to pay
for it twice per segment."""
from __future__ import annotations

import json
from types import SimpleNamespace

from tests.test_asr_word_timeline import _response
from vts.pipeline.steps import transcription
from vts.services.asr_payload import (
    decompose_raw_json,
    segment_has_raw_payload,
    segment_raw_payload,
)


def _segments():
    drifted = _response(drifted=True)
    return [
        SimpleNamespace(segment_index=0, start_sec=0.0, end_sec=30.0,
                        payload=decompose_raw_json(drifted), raw_json={}),
        SimpleNamespace(segment_index=1, start_sec=30.0, end_sec=60.0,
                        payload=None, raw_json=_response(drifted=True)),
        SimpleNamespace(segment_index=2, start_sec=60.0, end_sec=90.0,
                        payload=None, raw_json={}),
    ]


def test_document_is_byte_identical_to_the_twice_computed_form() -> None:
    segments = _segments()
    old = {
        "segments": [
            {
                "segment_index": int(seg.segment_index),
                "start": float(seg.start_sec),
                "end": float(seg.end_sec),
                "raw_json": segment_raw_payload(seg),
            }
            for seg in segments
            if segment_raw_payload(seg)
        ]
    }
    new = transcription._segments_raw_document(segments)
    assert [s["segment_index"] for s in new["segments"]] == [0, 1]
    assert json.dumps(new, sort_keys=True) == json.dumps(old, sort_keys=True)
    assert json.dumps(new) == json.dumps(old)


def test_each_segment_is_composed_once(monkeypatch) -> None:
    calls = []

    def spy(seg):
        calls.append(seg.segment_index)
        return segment_raw_payload(seg)

    monkeypatch.setattr(transcription, "segment_raw_payload", spy)
    transcription._segments_raw_document(_segments())
    assert calls == [0, 1, 2]


def test_readiness_check_agrees_with_the_payload_without_composing(monkeypatch) -> None:
    for seg in _segments():
        assert segment_has_raw_payload(seg) is bool(segment_raw_payload(seg))
    # a non-dict payload / raw falls through to "nothing", like the full read
    assert segment_has_raw_payload(SimpleNamespace(payload="x", raw_json=None)) is False
    assert segment_has_raw_payload(SimpleNamespace(payload={}, raw_json={"segments": []})) is True
    assert segment_raw_payload(SimpleNamespace(payload={}, raw_json={"segments": []}))
