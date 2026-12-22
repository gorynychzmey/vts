"""An upload honours "Don't stop for review" like a link does (vts-j7f6): all
three upload paths store speaker_no_manual_stop, and refuse it without
diarize."""
from __future__ import annotations

import json

import pytest

# Fixtures and helpers of the multi-file tests.
from tests.test_uploads_multi_finalize import (  # noqa: F401
    _HEADERS,
    _tmp_artifacts,
    _wire_redis,
)

pytestmark = pytest.mark.asyncio

_AUDIO = b"abcdef"


async def _chunked(client, **options):
    return await client.post("/api/uploads/init", json={
        "filename": "talk.mp3", "total_size": len(_AUDIO), **options,
    }, headers=_HEADERS)


async def _multi(client, **options):
    return await client.post("/api/uploads/init", json={
        "files": [{"filename": n, "total_size": len(_AUDIO)} for n in ("a.mp3", "b.mp3")],
        **options,
    }, headers=_HEADERS)


async def _multipart(client, **options):
    data = {k: str(v).lower() for k, v in options.items()}
    return await client.post(
        "/api/tasks/upload", data=data, headers=_HEADERS,
        files={"file": ("talk.mp3", _AUDIO, "audio/mpeg")},
    )


@pytest.mark.parametrize("sent", [{"speaker_no_manual_stop": True}, {}])
async def test_single_shot_upload_stores_the_choice(client, sent):
    r = await _multipart(client, diarize=True, **sent)

    assert r.status_code == 200, r.text
    assert r.json()["options"]["speaker_no_manual_stop"] is bool(sent)


@pytest.mark.parametrize("sent", [{"speaker_no_manual_stop": True}, {}])
async def test_chunked_upload_stores_the_choice(client, sent):
    init = await _chunked(client, diarize=True, **sent)
    assert init.status_code == 200, init.text
    upload_id = init.json()["upload_id"]
    await client.patch(f"/api/uploads/{upload_id}?offset=0", content=_AUDIO, headers=_HEADERS)

    r = await client.post(f"/api/uploads/{upload_id}/finalize", headers=_HEADERS)

    assert r.status_code == 200, r.text
    assert r.json()["options"]["speaker_no_manual_stop"] is bool(sent)


@pytest.mark.parametrize("sent", [{"speaker_no_manual_stop": True}, {}])
async def test_a_set_stores_the_choice(client, sent, monkeypatch):
    # The parts are not real audio; only the options are under test.
    from vts.api.routers import uploads
    from vts.services.media import MediaProbe

    probe = MediaProbe(1.0, None, False, None, None, None, None, "mp3", 16000, 1)
    monkeypatch.setattr(uploads, "probe_media", lambda path: probe)
    init = await _multi(client, diarize=True, **sent)
    assert init.status_code == 200, init.text
    upload_id = init.json()["upload_id"]
    for index in (0, 1):
        await client.patch(
            f"/api/uploads/{upload_id}?offset=0&index={index}", content=_AUDIO, headers=_HEADERS
        )

    r = await client.post(f"/api/uploads/{upload_id}/finalize", headers=_HEADERS)

    assert r.status_code == 200, r.text
    assert r.json()["options"]["speaker_no_manual_stop"] is bool(sent)


@pytest.mark.parametrize("upload", [_multipart, _chunked, _multi])
async def test_it_is_refused_without_diarize(client, upload):
    r = await upload(client, diarize=False, speaker_no_manual_stop=True)

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "speaker_no_manual_stop requires diarize"
