"""Filtering tasks and the library by identified people (vts-tjn4).

The rule is the one MCP's `person` filter uses (the latest decision per voice
label); list and count must agree for every combination, so each check goes
through both endpoints of a pair.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import _TEST_USER_ID
from vts.db.models import User
from vts.db.repo import Repo

pytestmark = pytest.mark.asyncio

USER_ID = uuid.UUID(_TEST_USER_ID)
OTHER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000f4")


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}

    async def publish(self, channel, message) -> int:
        return 0

    async def get(self, key):
        return self.store.get(key)

    async def setex(self, key, ttl, value) -> None:
        self.store[key] = value.encode("utf-8") if isinstance(value, str) else value


@pytest.fixture(autouse=True)
def _tmp_artifacts(monkeypatch, tmp_path):
    monkeypatch.setenv("VTS_ARTIFACTS_ROOT", str(tmp_path / "artifacts"))


@pytest.fixture(autouse=True)
def _wire_redis(authed_app):
    authed_app[0].state.redis = _FakeRedis()


@pytest.fixture
def factory(authed_app):
    return authed_app[1]


async def _make(factory, title, *, user_id=USER_ID, tags=()):
    async with factory() as s:
        repo = Repo(s)
        d = f"/tmp/person-filters-{uuid.uuid4()}"
        task = await repo.create_task(
            user_id=user_id, source_url=f"https://example.com/{title}",
            options={}, artifact_dir=d,
        )
        task.source_title = title
        await repo.set_task_content(task, transcript_path=f"{d}/transcript.txt")
        rec = await repo.upsert_recording_for_task(task)
        if tags:
            await repo.set_recording_tags(rec, list(tags))
        await s.commit()
        return task.id, rec.id


async def _person(factory, name, *, user_id=USER_ID):
    async with factory() as s:
        sp = await Repo(s).create_speaker(user_id, name)
        await s.commit()
        return sp.id


async def _bind(factory, made, label, speaker_id, *, user_id=USER_ID):
    task_id, rec_id = made
    async with factory() as s:
        await Repo(s).record_decision(
            user_id=user_id, source_task_id=task_id, recording_id=rec_id,
            speaker_label=label, speaker_id=speaker_id, voice_sample_id=None,
            distance=None, embedding_model="m", outcome="manual",
        )
        await s.commit()


@pytest.fixture
async def corpus(factory):
    async with factory() as s:
        s.add(User(id=OTHER_ID, username="other-p"))
        await s.commit()
    anna = await _person(factory, "Anna")
    boris = await _person(factory, "Boris")
    clara = await _person(factory, "Clara")
    foreign = await _person(factory, "Anna", user_id=OTHER_ID)

    alpha = await _make(factory, "alpha", tags=["Work"])   # Anna + Boris
    beta = await _make(factory, "beta")                    # Anna, on two labels
    gamma = await _make(factory, "gamma")                  # nobody
    delta = await _make(factory, "delta", user_id=OTHER_ID)
    await _bind(factory, alpha, "SPEAKER_00", anna)
    await _bind(factory, alpha, "SPEAKER_01", boris)
    await _bind(factory, beta, "SPEAKER_00", anna)
    await _bind(factory, beta, "SPEAKER_01", anna)
    # A label that was Clara's and no longer is.
    await _bind(factory, gamma, "SPEAKER_00", clara)
    await _bind(factory, gamma, "SPEAKER_00", None)
    await _bind(factory, delta, "SPEAKER_00", foreign, user_id=OTHER_ID)
    return {
        "anna": anna, "boris": boris, "clara": clara, "foreign": foreign,
        "alpha": alpha, "beta": beta, "gamma": gamma, "delta": delta,
    }


def _qs(people, match=None, extra=""):
    parts = [f"person={p}" for p in people]
    if match:
        parts.append(f"person_match={match}")
    return "&".join(parts) + (("&" + extra) if extra else "")


async def _task_titles(client, qs):
    r = await client.get(f"/api/tasks?{qs}")
    assert r.status_code == 200, r.text
    titles = sorted(t["source_title"] for t in r.json())
    c = await client.get(f"/api/tasks/count?{qs}")
    assert c.status_code == 200, c.text
    assert c.json()["total"] == len(titles), (qs, titles)
    return titles


async def _rec_titles(client, qs):
    r = await client.get(f"/api/recordings?{qs}")
    assert r.status_code == 200, r.text
    body = r.json()
    titles = sorted(i["title"] for i in body["items"])
    assert body["total"] == len(titles), (qs, titles)
    return titles


BOTH = [_task_titles, _rec_titles]


@pytest.mark.parametrize("fn", BOTH)
async def test_one_all_any(client, corpus, fn):
    anna, boris, clara = corpus["anna"], corpus["boris"], corpus["clara"]
    assert await fn(client, _qs([anna])) == ["alpha", "beta"]
    assert await fn(client, _qs([boris])) == ["alpha"]
    # A name taken off the label no longer counts.
    assert await fn(client, _qs([clara])) == []
    # default is all
    assert await fn(client, _qs([anna, boris])) == ["alpha"]
    assert await fn(client, _qs([anna, boris], "all")) == ["alpha"]
    assert await fn(client, _qs([anna, boris], "any")) == ["alpha", "beta"]
    # The same person twice is one person.
    assert await fn(client, _qs([anna, anna], "all")) == ["alpha", "beta"]


@pytest.mark.parametrize("fn", BOTH)
async def test_unknown_and_foreign_ids_match_nothing(client, corpus, fn):
    anna = corpus["anna"]
    for stranger in (corpus["foreign"], uuid.uuid4()):
        assert await fn(client, _qs([stranger])) == []
        assert await fn(client, _qs([stranger], "any")) == []
        assert await fn(client, _qs([anna, stranger], "all")) == []
        assert await fn(client, _qs([anna, stranger], "any")) == ["alpha", "beta"]


@pytest.mark.parametrize("fn", BOTH)
async def test_combines_with_search_tags_and_dates(client, corpus, fn):
    anna = corpus["anna"]
    assert await fn(client, _qs([anna], extra="q=bet")) == ["beta"]
    assert await fn(client, _qs([anna], extra="tag=work")) == ["alpha"]
    past = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    future = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert await fn(client, _qs([anna], extra=f"created_from={past}")) == ["alpha", "beta"]
    assert await fn(client, _qs([anna], extra=f"created_from={future}")) == []


@pytest.mark.parametrize("fn", BOTH)
async def test_deleted_and_merged_people(client, factory, corpus, fn):
    anna, boris = corpus["anna"], corpus["boris"]
    # A recording with only the person who is merged away: it is Anna's after.
    epsilon = await _make(factory, "epsilon")
    await _bind(factory, epsilon, "SPEAKER_00", boris)
    async with factory() as s:
        assert await Repo(s).merge_speakers(USER_ID, boris, anna)
        await s.commit()
    assert await fn(client, _qs([anna])) == ["alpha", "beta", "epsilon"]
    assert await fn(client, _qs([boris])) == []
    async with factory() as s:
        assert await Repo(s).delete_speaker(USER_ID, anna)
        await s.commit()
    assert await fn(client, _qs([anna])) == []


async def test_processing_view_and_cursor_pages(client, factory, corpus):
    anna = corpus["anna"]
    base = _qs([anna])
    r = await client.get(f"/api/tasks?{base}&limit=1")
    first = r.json()
    assert [t["source_title"] for t in first] == ["beta"]
    r = await client.get(
        f"/api/tasks?{base}&limit=1&before_ts={first[0]['created_at'].replace('+', '%2B')}&before_id={first[0]['id']}"
    )
    assert [t["source_title"] for t in r.json()] == ["alpha"]

    r = await client.get(f"/api/recordings?{base}&limit=1")
    body = r.json()
    assert ([i["title"] for i in body["items"]], body["total"]) == (["beta"], 2)
    item = body["items"][0]
    r = await client.get(
        f"/api/recordings?{base}&limit=1&before_ts={item['listed_at'].replace('+', '%2B')}&before_id={item['id']}"
    )
    assert [i["title"] for i in r.json()["items"]] == ["alpha"]

    # Every fixture run is still queued, so all of them are in Processing.
    assert await _task_titles(client, _qs([anna], extra="view=processing")) == ["alpha", "beta"]


async def test_bad_values_are_rejected(client, corpus):
    for path in ("/api/tasks", "/api/tasks/count", "/api/recordings"):
        r = await client.get(f"{path}?person={corpus['anna']}&person_match=most")
        assert r.status_code == 422, (path, r.text)
        r = await client.get(f"{path}?person=anna")
        assert r.status_code == 422, (path, r.text)


async def test_web_and_mcp_agree_on_membership(client, factory, corpus):
    """The web filter and `recordings_featuring_speaker`, which MCP's `person`
    filter reads, answer the same set — the expected one."""
    expected = {"anna": ["alpha", "beta"], "boris": ["alpha"], "clara": []}
    for name, titles in expected.items():
        want = sorted(str(corpus[t][1]) for t in titles)
        async with factory() as s:
            ids = await Repo(s).recordings_featuring_speaker(USER_ID, corpus[name])
        assert sorted(str(i) for i in ids) == want, name
        r = await client.get(f"/api/recordings?person={corpus[name]}")
        assert sorted(i["id"] for i in r.json()["items"]) == want, name


@pytest.mark.parametrize("fn", BOTH)
async def test_another_users_person_on_ones_own_voice_matches_nothing(client, factory, corpus, fn):
    """The ownership guard: even a decision of one's own that points at another
    user's person does not make that id answer."""
    await _bind(factory, corpus["gamma"], "SPEAKER_01", corpus["foreign"])
    assert await fn(client, _qs([corpus["foreign"]])) == []
    assert await fn(client, _qs([corpus["foreign"]], "any")) == []


async def test_a_run_without_the_recording_link_is_found(client, factory, corpus):
    """A legacy run is tied to its recording only by the recording pointing at
    it. The person filter follows that link, as the tag filter does, and so do
    the recording-id filters MCP passes."""
    task_id, rec_id = corpus["alpha"]
    async with factory() as s:
        repo = Repo(s)
        (await repo.get_task_by_id(task_id)).recording_id = None
        await s.commit()
    assert await _task_titles(client, _qs([corpus["boris"]])) == ["alpha"]
    async with factory() as s:
        repo = Repo(s)
        kept = await repo.list_tasks_page(USER_ID, limit=10, recording_ids=[rec_id])
        assert [t.id for t in kept] == [task_id]
        rest = await repo.list_tasks_page(USER_ID, limit=10, exclude_recording_ids=[rec_id])
        assert task_id not in [t.id for t in rest]
        assert len(rest) == 2  # beta and gamma
