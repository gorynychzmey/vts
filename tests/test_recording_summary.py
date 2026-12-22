"""One answer to "what is this recording's summary" (vts-6ybt).

The vendor "Summary" prompt has two refs: the historical {system, summary},
whose result goes to `recordings.summary_path`, and the user's own row of it
({user, <uuid>}, `is_system`), which the new-task form ticks and whose result
goes only to `recordings.prompt_results`. Since 1.15.0 a summary made under the
second ref was finished, on disk, and shown nowhere.

The shapes here are the ones the pipeline writes: see FinalizePromptStep.
"""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from tests.conftest import _TEST_USER_ID
from vts.db.models import RecordingState

_USER = uuid.UUID(_TEST_USER_ID)
OWN = "# Summary\n\nMade by the row the form ticks."
HISTORICAL = "# Summary\n\nMade under the historical ref."
SYSTEM_REF = {"source": "system", "id": "summary"}


@pytest.fixture
def wired_redis(authed_app):
    from tests.test_recording_content_api import _FakeRedis

    authed_app[0].state.redis = _FakeRedis()


async def _vendor_row(factory) -> uuid.UUID:
    from vts.db.repo import Repo

    async with factory() as session:
        row = await Repo(session).create_prompt(_USER, "Summary", "text", is_system=True)
        await session.commit()
        return row.id


async def _seed(
    factory, root: Path, *, order, own: tuple[uuid.UUID, str] | None = None,
    historical: str | None = None, state=RecordingState.complete, historical_entry: bool = True,
):
    """A recording as the pipeline leaves it, with a result under either ref.

    `order` is the list of prompts of the run (None: nothing recorded)."""
    from vts.db.models import TaskStatus
    from vts.db.repo import Repo

    outputs, results = root / "outputs", root / "summary" / "results"
    outputs.mkdir(parents=True)
    results.mkdir(parents=True)
    (outputs / "transcript.txt").write_text("the transcript", encoding="utf-8")
    entries = []
    content = {"transcript_path": str(outputs / "transcript.txt")}
    if historical is not None:
        path = root / "summary" / "final.md"
        path.write_text(historical, encoding="utf-8")
        content["summary_path"] = str(path)
        if historical_entry:
            entries.append({**SYSTEM_REF, "name": "Summary", "path": str(path), "status": "completed"})
    if own is not None:
        path = results / f"user__{own[0]}.md"
        path.write_text(own[1], encoding="utf-8")
        entries.append({"source": "user", "id": str(own[0]), "name": "Summary",
                        "path": str(path), "status": "completed"})
    async with factory() as session:
        repo = Repo(session)
        options = {"transcript": True}
        if order is not None:
            options["prompts"] = order
        task = await repo.create_task(
            user_id=_USER, source_url="https://example.com/v", options=options, artifact_dir=str(root),
        )
        task.status = TaskStatus.completed
        await repo.set_task_content(task, **content)
        await repo.set_task_prompt_results(task, entries)
        recording = await repo.upsert_recording_for_task(task)
        recording.state = state
        await session.commit()
        return task.id, recording.id


def _user_ref(vendor) -> dict:
    return {"source": "user", "id": str(vendor)}


async def test_a_summary_of_the_users_own_row_is_the_recordings_summary(authed_app, wired_redis, client, tmp_path):
    _app, factory = authed_app
    vendor = await _vendor_row(factory)
    task_id, rec_id = await _seed(factory, tmp_path / "r", order=[_user_ref(vendor)], own=(vendor, OWN))

    # The page and the library read these.
    one = (await client.get(f"/api/recordings/{rec_id}")).json()
    assert one["has_summary"] is True
    assert one["summary_ref"] == _user_ref(vendor)
    listed = (await client.get("/api/recordings")).json()["items"][0]
    assert (listed["has_summary"], listed["summary_ref"]) == (True, _user_ref(vendor))
    by_task = (await client.get(f"/api/recordings/by-task/{task_id}")).json()
    assert (by_task["has_summary"], by_task["summary_ref"]) == (True, _user_ref(vendor))

    # Every address a summary is read from.
    for url in (
        f"/api/recordings/{rec_id}/text/summary",
        f"/api/tasks/{task_id}/summary",
        f"/api/recordings/{rec_id}/results/system/summary",
        f"/api/recordings/{rec_id}/results/user/{vendor}",
        f"/api/tasks/{task_id}/results/system/summary",
    ):
        answer = await client.get(url)
        assert (answer.status_code, answer.text) == (200, OWN), url
    text = await client.get(f"/api/recordings/{rec_id}/transcript", params={"variant": "summary"})
    assert (text.status_code, text.json().get("content")) == (200, OWN)

    # The task answers the same: full, in both lists and as a run.
    path = str(tmp_path / "r" / "summary" / "results" / f"user__{vendor}.md")
    for card in (
        (await client.get(f"/api/tasks/{task_id}")).json(),
        (await client.get("/api/tasks")).json()[0],
        (await client.get(f"/api/recordings/{rec_id}/runs")).json()[0],
    ):
        assert (card["summary_path"], card["stats"]["summary_chars"]) == (path, len(OWN))
    compact = (await client.get("/api/tasks", params={"compact": "true"})).json()[0]
    assert compact["stats"]["summary_chars"] == len(OWN)


async def test_the_historical_ref_still_answers_the_same(authed_app, client, tmp_path):
    _app, factory = authed_app
    await _vendor_row(factory)
    _task, rec_id = await _seed(factory, tmp_path / "r", order=[SYSTEM_REF], historical=HISTORICAL)

    one = (await client.get(f"/api/recordings/{rec_id}")).json()
    assert (one["has_summary"], one["summary_ref"]) == (True, SYSTEM_REF)
    assert (await client.get(f"/api/recordings/{rec_id}/text/summary")).text == HISTORICAL


@pytest.mark.parametrize("order_is,expected,other", [
    ("own", OWN, ("system", "summary", HISTORICAL)),
    ("historical", HISTORICAL, ("user", None, OWN)),
])
async def test_with_both_the_one_the_order_names_is_current_and_the_other_stays(
    authed_app, client, tmp_path, order_is, expected, other
):
    """The order names the ref every further run writes to, so its result is
    the current one; the other result keeps its own address and its entry."""
    _app, factory = authed_app
    vendor = await _vendor_row(factory)
    order = [_user_ref(vendor)] if order_is == "own" else [SYSTEM_REF]
    # The oldest recordings have no entry for the historical summary.
    _task, rec_id = await _seed(
        factory, tmp_path / "r", order=order, own=(vendor, OWN), historical=HISTORICAL,
        historical_entry=False,
    )
    one = (await client.get(f"/api/recordings/{rec_id}")).json()
    assert one["summary_ref"] == order[0]
    assert (await client.get(f"/api/recordings/{rec_id}/text/summary")).text == expected

    source, ref, text = other
    ref = ref or str(vendor)
    assert (source, ref) in {(e["source"], e["id"]) for e in one["prompt_results"]}
    assert (await client.get(f"/api/recordings/{rec_id}/results/{source}/{ref}")).text == text


async def test_an_order_naming_both_takes_the_later_one(authed_app, client, tmp_path):
    _app, factory = authed_app
    vendor = await _vendor_row(factory)
    _task, rec_id = await _seed(
        factory, tmp_path / "r", order=[SYSTEM_REF, _user_ref(vendor)],
        own=(vendor, OWN), historical=HISTORICAL,
    )
    assert (await client.get(f"/api/recordings/{rec_id}")).json()["summary_ref"] == _user_ref(vendor)


async def test_a_summary_being_replaced_is_not_ready_while_the_other_one_lies_there(
    authed_app, client, tmp_path
):
    """vts-lzad: a run that computes the summary again shows none until it is
    written; the result under the other ref must not pose as the new one."""
    _app, factory = authed_app
    vendor = await _vendor_row(factory)
    _task, rec_id = await _seed(
        factory, tmp_path / "r", order=[SYSTEM_REF], own=(vendor, OWN),
        state=RecordingState.processing,
    )
    one = (await client.get(f"/api/recordings/{rec_id}")).json()
    assert (one["has_summary"], one["summary_ref"]) == (False, None)
    assert (await client.get(f"/api/recordings/{rec_id}/text/summary")).status_code == 404
    # Once nothing is being computed, a result that is there is shown.
    from vts.db.models import Recording
    async with factory() as session:
        (await session.get(Recording, rec_id)).state = RecordingState.complete
        await session.commit()
    assert (await client.get(f"/api/recordings/{rec_id}/text/summary")).text == OWN


async def test_another_prompts_result_is_not_a_summary(authed_app, client, tmp_path):
    _app, factory = authed_app
    await _vendor_row(factory)
    memo = uuid.uuid4()
    _task, rec_id = await _seed(factory, tmp_path / "r", order=[_user_ref(memo)], own=(memo, "memo"))
    one = (await client.get(f"/api/recordings/{rec_id}")).json()
    assert (one["has_summary"], one["summary_ref"]) == (False, None)
    assert (await client.get(f"/api/recordings/{rec_id}/text/summary")).status_code == 404


async def test_a_summary_result_outside_the_recording_is_refused(authed_app, client, tmp_path):
    from vts.db.models import Recording

    _app, factory = authed_app
    vendor = await _vendor_row(factory)
    _task, rec_id = await _seed(factory, tmp_path / "r", order=[_user_ref(vendor)], own=(vendor, OWN))
    secret = tmp_path / "secret.md"
    secret.write_text("not yours", encoding="utf-8")
    async with factory() as session:
        rec = await session.get(Recording, rec_id)
        rec.prompt_results = [{**rec.prompt_results[0], "path": str(secret)}]
        await session.commit()
    assert (await client.get(f"/api/recordings/{rec_id}")).json()["has_summary"] is False
    assert (await client.get(f"/api/recordings/{rec_id}/text/summary")).status_code == 404


async def test_an_archived_recording_keeps_its_summary(authed_app, client, tmp_path):
    from vts.api._helpers.artifact_store import archive_artifact_dir
    from vts.db.models import Recording

    _app, factory = authed_app
    vendor = await _vendor_row(factory)
    _task, rec_id = await _seed(factory, tmp_path / "r", order=[_user_ref(vendor)], own=(vendor, OWN))
    async with factory() as session:
        archive_artifact_dir(str(tmp_path / "r"), await session.get(Recording, rec_id))
    assert (await client.get(f"/api/recordings/{rec_id}/text/summary")).text == OWN


@pytest.mark.parametrize("variant", ["summary", "system:summary"])
async def test_a_delivery_of_the_summary_sends_it(authed_app, tmp_path, monkeypatch, variant):
    """Both spellings a stored delivery may carry, through the real consumer."""
    from vts.core.config import Settings
    from vts.db.models import DeliveryAttempt
    from vts.db.repo import Repo, utcnow
    from vts.delivery import consumer

    _app, factory = authed_app
    vendor = await _vendor_row(factory)
    task_id, _rec = await _seed(factory, tmp_path / "r", order=[_user_ref(vendor)], own=(vendor, OWN))
    async with factory() as session:
        repo = Repo(session)
        cred = await repo.create_delivery_credential(
            _USER, name="c", adapter="fake", config={}, secrets_enc=None)
        target = await repo.create_delivery_target(
            _USER, name="t", adapter="fake", credential_id=cred.id, config={})
        attempt = await repo.create_delivery_attempt(
            task_id=task_id, target_id=target.id, adapter="fake", variant=variant,
            max_attempts=1, next_attempt_at=utcnow())
        await session.commit()
        attempt_id = attempt.id

    sent = []

    class _Adapter:
        async def deliver(self, payload, _config):
            from types import SimpleNamespace

            sent.append((payload.variant, payload.content, payload.content_format))
            return SimpleNamespace(external_id=None, external_url=None)

    monkeypatch.setattr(consumer, "get_adapter", lambda _name: _Adapter())
    await consumer.process_one_delivery(factory, Settings(), attempt_id)
    async with factory() as session:
        error = (await session.get(DeliveryAttempt, attempt_id)).last_error
    assert (sent, error) == ([(variant, OWN, "markdown")], None)


def test_asking_for_a_summary_without_the_vendor_prompt_is_a_programming_error():
    """A reader that forgets it would silently miss the summary again."""
    from types import SimpleNamespace

    from vts.services.recording_artifacts import read_recording_transcript

    with pytest.raises(TypeError, match="vendor_prompt"):
        read_recording_transcript(SimpleNamespace(summary_path=None, prompt_results=[]), "summary")


def test_without_an_order_the_users_own_row_wins_whatever_the_entries_sequence(tmp_path):
    from types import SimpleNamespace

    from vts.services.recording_artifacts import recording_summary

    vendor = uuid.uuid4()
    entries = []
    for source, ref in (("user", str(vendor)), ("system", "summary")):
        path = tmp_path / f"{source}.md"
        path.write_text(source, encoding="utf-8")
        entries.append({"source": source, "id": ref, "path": str(path), "status": "completed"})
    for sequence in (entries, entries[::-1]):
        found = recording_summary(SimpleNamespace(
            artifact_dir=str(tmp_path), summary_path=None, prompt_results=sequence, options=None,
        ), vendor)
        assert found is not None and found.source == "user"
