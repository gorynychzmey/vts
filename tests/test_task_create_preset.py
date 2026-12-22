"""POST /api/tasks accepts a preset and expands it (vts-xv26).

The server-side MCP `submit_video` always took a preset; the REST endpoint did
not, and pydantic dropped the key without a word. A preset supplies the options
the caller did not set; whatever the caller set explicitly wins, even when it
equals the schema default.
"""
from __future__ import annotations

import pytest

from vts.core.config import get_settings

_HEADERS = {"X-Forwarded-User": "tester"}
_URL = "https://example.com/v"


@pytest.fixture(autouse=True)
def _artifacts(monkeypatch, tmp_path):
    monkeypatch.setenv("VTS_ARTIFACTS_ROOT", str(tmp_path))
    monkeypatch.setattr(get_settings(), "artifacts_root", tmp_path, raising=False)


class _FakeRedis:
    async def publish(self, channel, message) -> int:
        return 0

    async def get(self, key):
        return None

    async def setex(self, key, ttl, value) -> None:
        return None


@pytest.fixture(autouse=True)
def _wire_redis(authed_app):
    app, _factory = authed_app
    app.state.redis = _FakeRedis()


async def _prompt(client) -> str:
    resp = await client.post(
        "/api/prompts",
        json={"name": "Memo", "system_prompt": "List the action items."},
        headers=_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


async def _tag(client, name: str) -> str:
    resp = await client.post("/api/tags", json={"name": name}, headers=_HEADERS)
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["id"]


async def _preset(client, **options) -> dict:
    resp = await client.post(
        "/api/presets", json={"name": "Meeting", "options": options}, headers=_HEADERS
    )
    assert resp.status_code == 200, resp.text
    return {"source": "user", "id": resp.json()["id"]}


async def _submit(client, **body):
    return await client.post("/api/tasks", json={"url": _URL, **body}, headers=_HEADERS)


@pytest.mark.asyncio
async def test_a_user_preset_fills_every_option_the_caller_left_out(client):
    prompt_id = await _prompt(client)
    tag_id = await _tag(client, "Kunde A")
    preset = await _preset(
        client,
        language="de",
        diarize=True,
        prompts=[{"source": "user", "id": prompt_id}],
        tags=[tag_id],
    )

    resp = await _submit(client, preset=preset)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["options"]["language"] == "de"
    assert body["options"]["diarize"] is True
    assert body["options"]["prompts"] == [{"source": "user", "id": prompt_id}]
    assert [t["name"] for t in body["tags"]] == ["Kunde A"]
    # The ref is a submit-time instruction, not an option the worker reads.
    assert "preset" not in body["options"]


@pytest.mark.asyncio
async def test_an_explicit_value_wins_even_when_it_equals_the_default(client):
    """`diarize: false` is the schema default. Sent explicitly, it is still the
    caller's decision and must beat a preset that diarizes."""
    preset = await _preset(client, language="de", diarize=True)

    resp = await _submit(client, preset=preset, diarize=False, language="ru", tags=[])

    assert resp.status_code == 200, resp.text
    options = resp.json()["options"]
    assert options["diarize"] is False
    assert options["language"] == "ru"
    # Untouched by the caller, so still the preset's prompts (none were set:
    # PresetOptions defaults to an empty list).
    assert options["prompts"] == []


@pytest.mark.asyncio
async def test_the_system_default_preset_gives_the_summary_prompt(client):
    resp = await _submit(client, preset={"source": "system", "id": "default"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["options"]["prompts"] == [{"source": "system", "id": "summary"}]


@pytest.mark.asyncio
async def test_stage_rules_are_checked_after_the_preset_is_applied(client):
    """The preset turns the transcript off; the caller asks for a prompt. The
    schema validator saw transcript=True (its default) and let it through, so
    the merged options must be validated again."""
    preset = await _preset(client, transcript=False, prompts=[])

    resp = await _submit(client, preset=preset, prompts=[{"source": "system", "id": "summary"}])

    assert resp.status_code == 422, resp.text
    assert "prompts require transcript" in resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("preset", "status"),
    [
        ({"source": "user", "id": "00000000-0000-0000-0000-000000000000"}, 404),
        ({"source": "system", "id": "no-such-preset"}, 404),
        ({"source": "nobody", "id": "x"}, 422),
    ],
)
async def test_an_unknown_or_malformed_preset_is_refused(client, preset, status):
    resp = await _submit(client, preset=preset)

    assert resp.status_code == status, resp.text


@pytest.mark.asyncio
async def test_without_a_preset_nothing_changes(client):
    resp = await _submit(client)

    assert resp.status_code == 200, resp.text
    options = resp.json()["options"]
    assert options["prompts"] == [{"source": "system", "id": "summary"}]
    assert options["diarize"] is False
    assert "preset" not in options


# vts-qfru: the stage rules used to run on the request AS SENT, before the
# preset was expanded, so they refused requests whose merged options are valid.


@pytest.mark.asyncio
async def test_speaker_no_manual_stop_is_accepted_when_the_preset_diarizes(client):
    preset = await _preset(client, diarize=True)

    resp = await _submit(client, preset=preset, speaker_no_manual_stop=True)

    assert resp.status_code == 200, resp.text
    options = resp.json()["options"]
    assert options["diarize"] is True
    assert options["speaker_no_manual_stop"] is True


@pytest.mark.asyncio
async def test_transcript_off_is_accepted_when_the_preset_selects_no_prompts(client):
    """`prompts` defaults to [summary] in the schema, but it is a preset field:
    the preset's empty list replaces that default, so nothing needs a transcript."""
    preset = await _preset(client, prompts=[])

    resp = await _submit(client, preset=preset, transcript=False)

    assert resp.status_code == 200, resp.text
    options = resp.json()["options"]
    assert options["transcript"] is False
    assert options["prompts"] == []


@pytest.mark.asyncio
async def test_a_merged_result_that_really_breaks_a_rule_is_still_422(client):
    """The preset does not diarize and the caller does not ask for it either."""
    preset = await _preset(client, diarize=False)

    resp = await _submit(client, preset=preset, speaker_no_manual_stop=True)

    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == "speaker_no_manual_stop requires diarize"


@pytest.mark.asyncio
async def test_without_a_preset_the_rules_still_refuse_the_request(client):
    resp = await _submit(client, speaker_no_manual_stop=True)

    assert resp.status_code == 422, resp.text
    messages = [e["msg"] for e in resp.json()["detail"]]
    assert messages == ["Value error, speaker_no_manual_stop requires diarize"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "sent", "expected"),
    [
        ({"diarize": True, "speaker_no_manual_stop": True}, {}, True),
        # The preset form keeps the choice while speakers are switched off. It
        # counts again once the caller asks for speakers, and not before.
        ({"diarize": False, "speaker_no_manual_stop": True}, {}, False),
        ({"diarize": False, "speaker_no_manual_stop": True}, {"diarize": True}, True),
        ({"diarize": True, "speaker_no_manual_stop": True}, {"diarize": False}, False),
        (
            {"diarize": True, "speaker_no_manual_stop": True},
            {"speaker_no_manual_stop": False},
            False,
        ),
    ],
)
async def test_a_preset_keeps_its_dont_stop_for_review(client, stored, sent, expected):
    preset = await _preset(client, **stored)

    resp = await _submit(client, preset=preset, **sent)

    assert resp.status_code == 200, resp.text
    assert resp.json()["options"]["speaker_no_manual_stop"] is expected
