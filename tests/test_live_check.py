"""The parts of scripts/live_check.py that must not go wrong: it deletes
things on a real server and holds a token."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import signal
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

_SPEC = importlib.util.spec_from_file_location(
    "live_check", Path(__file__).resolve().parent.parent / "scripts" / "live_check.py")
live_check = importlib.util.module_from_spec(_SPEC)
sys.modules["live_check"] = live_check
_SPEC.loader.exec_module(live_check)

TOKEN = "vts_AbCdEf-0123456789_abcdefghijklmnopqrstuvwxyz0"
OWN = live_check.MARKER_PREFIX + "a" * 16
OLD = live_check.MARKER_PREFIX + "b" * 16
ENV = {
    "VTS_LIVE_CHECK_URL": "https://vts.example",
    "VTS_LIVE_CHECK_TOKEN": TOKEN,
    "VTS_LIVE_CHECK_USER": "Robot@example.com",
    "VTS_LIVE_CHECK_LINK": "https://example.com/clip.mp4",
}


class FakeServer:
    """The few routes the check uses, over a set of recordings with one task each."""

    def __init__(self) -> None:
        self.recordings: dict[str, dict] = {}
        self.me = {"requested_by": "robot@example.com", "acting_as": "robot@example.com", "is_admin": False}
        self.me_status = 200
        self.requests: list[httpx.Request] = []
        self.ignore_filter = False

    def add(self, name: str, *tags: str, age: timedelta = timedelta(0), listed: bool = True) -> None:
        self.recordings[name] = {
            "id": name, "tags": [{"name": t} for t in tags], "listed": listed,
            "created_at": (datetime.now(UTC) - age).isoformat(),
        }

    def _tagged(self, request: httpx.Request) -> list[dict]:
        tag = request.url.params.get("tag")
        return [r for r in self.recordings.values()
                if self.ignore_filter or tag in {t["name"] for t in r["tags"]}]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, method = request.url.path, request.method
        found = self.recordings.get(path.rsplit("/", 1)[-1].removeprefix("task-"))
        if path == "/healthz":
            return httpx.Response(200, text="ok")
        if path == "/api/version":
            return httpx.Response(200, json={"version": "1.2.3"})
        if path == "/api/me":
            return httpx.Response(self.me_status, json=self.me)
        if path == "/api/tags":
            names = {t["name"] for r in self.recordings.values() for t in r["tags"]}
            return httpx.Response(200, json=[
                {"id": n, "name": n, "count": 1} for n in sorted(names)])
        if path == "/api/recordings":
            return httpx.Response(200, json={"items": [r for r in self._tagged(request) if r["listed"]]})
        if path == "/api/tasks" and method == "GET":
            return httpx.Response(200, json=[
                {**r, "id": f"task-{r['id']}", "recording_id": r["id"]} for r in self._tagged(request)])
        if found is None:
            return httpx.Response(404, json={"detail": "not found"})
        if method == "DELETE":
            assert path == f"/api/recordings/{found['id']}"
            del self.recordings[found["id"]]
        return httpx.Response(200, json=found)


@pytest.fixture
def server():
    return FakeServer()


@pytest.fixture
def config():
    return live_check.read_config(ENV)


@pytest.fixture
def api(server, config):
    return live_check.Api(config, transport=httpx.MockTransport(server))


# --------------------------------------------------------------------- cleanup


async def test_cleanup_deletes_only_what_the_run_created(server, api):
    server.add("recorded")                      # known by its id, the tag was removed meanwhile
    server.add("unheard", OWN, listed=False)    # the answer to its submit never arrived
    server.add("theirs", "work")
    server.add("other-run", OLD)
    cleanup = live_check.Cleanup(api, OWN)
    cleanup.tasks.add("task-recorded")

    assert await cleanup.own() == 2
    assert set(server.recordings) == {"theirs", "other-run"}


@pytest.mark.parametrize("call", ["own", "leftovers"])
async def test_cleanup_does_not_trust_the_server_to_filter(server, api, call):
    server.ignore_filter = True
    server.add("theirs", "work", age=timedelta(days=9))
    server.add("ours", OWN if call == "own" else OLD, age=timedelta(days=9))
    cleanup = live_check.Cleanup(api, OWN)
    await (cleanup.own() if call == "own" else cleanup.leftovers(timedelta(hours=1)))
    assert set(server.recordings) == {"theirs"}


async def test_leftovers_need_the_exact_marker_and_an_age(server, api):
    day = timedelta(days=1)
    server.add("left", OLD, age=day)
    server.add("alive", live_check.MARKER_PREFIX + "c" * 16)       # a run that may still be going
    server.add("named-alike", live_check.MARKER_PREFIX + "notes", age=day)
    server.add("theirs", age=day)

    assert await live_check.Cleanup(api, OWN).leftovers(timedelta(hours=1)) == 1
    assert set(server.recordings) == {"alive", "named-alike", "theirs"}


async def test_a_recording_that_stays_is_reported(server, api, monkeypatch):
    server.add("ours", OWN)
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(FakeServer, "__call__", _never_deletes(FakeServer.__call__))
    lines: list[str] = []
    report = live_check.Report(live_check.Redactor(TOKEN), lines.append)
    await live_check.clean_up(report, live_check.Cleanup(live_check.Api(
        live_check.read_config(ENV), transport=httpx.MockTransport(server)), OWN))
    assert live_check.final_exit_code(report.outcomes) == 1
    assert OWN in "\n".join(lines)


async def _no_sleep(_seconds):
    return None


def _never_deletes(real):
    def call(self, request):
        return httpx.Response(200, json={}) if request.method == "DELETE" else real(self, request)
    return call


# ------------------------------------------------------------- whose token it is


async def _refusal(api, config) -> str:
    with pytest.raises(live_check.Misconfigured) as caught:
        await live_check.check_user(api, config)
    return f"{caught.value.expected} {caught.value.seen}"


async def test_the_expected_user_is_accepted(api, config):
    await live_check.check_user(api, config)


@pytest.mark.parametrize("change", [
    {"requested_by": "person@example.com", "acting_as": "person@example.com"},
    {"acting_as": "person@example.com"},
    {"is_admin": True},
    {"is_admin": None},
])
async def test_any_other_user_is_refused(server, api, config, change):
    server.me |= change
    await _refusal(api, config)


async def test_a_refused_token_is_a_setting_not_a_defect(server, api, config):
    server.me_status = 401
    assert "401" in await _refusal(api, config)


async def test_nothing_is_changed_for_the_wrong_user(server, config, monkeypatch):
    server.add("left", OLD, age=timedelta(days=9))
    server.me |= {"requested_by": "person@example.com", "acting_as": "person@example.com"}
    code, _lines = await _supervise(server, config, monkeypatch)
    assert code == 2
    assert {r.method for r in server.requests} == {"GET"}
    assert "left" in server.recordings


# ---------------------------------------------------------- the end of a run


async def _supervise(server, config, monkeypatch, *, ui=None, mcp=None):
    real = live_check.Api
    monkeypatch.setattr(live_check, "Api", lambda c: real(c, transport=httpx.MockTransport(server)))

    async def nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(live_check, "ui_walk", ui or nothing)
    monkeypatch.setattr(live_check, "mcp_walk", mcp or nothing)
    lines: list[str] = []
    report = live_check.Report(live_check.Redactor(TOKEN), lines.append)
    return await live_check.supervise(config, report), lines


async def test_sigterm_still_cleans_up(server, config, monkeypatch):
    async def ui(_config, _api, _report, cleanup, **_kwargs):
        server.add("ours")
        cleanup.tasks.add("task-ours")
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(30)

    code, lines = await _supervise(server, config, monkeypatch, ui=ui)
    assert code == 3
    assert server.recordings == {}
    assert "SIGTERM" in "\n".join(lines)


async def test_an_unexpected_error_cleans_up_and_hides_the_token(server, config, monkeypatch):
    async def ui(_config, _api, _report, cleanup, **_kwargs):
        server.add("ours")
        cleanup.tasks.add("task-ours")
        raise KeyError(f"Bearer {TOKEN}")

    code, lines = await _supervise(server, config, monkeypatch, ui=ui)
    assert code == 1
    assert server.recordings == {}
    assert TOKEN not in "\n".join(lines) and "[token]" in "\n".join(lines)


async def test_one_failed_walk_does_not_stop_the_other(server, config, monkeypatch):
    ran = []

    async def ui(_config, _api, report, _cleanup, **_kwargs):
        async with report.step("ui"):
            raise live_check.NotInTime("in time", "still in the queue at position 4")

    async def mcp(*_args, **_kwargs):
        ran.append("mcp")

    code, lines = await _supervise(server, config, monkeypatch, ui=ui, mcp=mcp)
    assert (code, ran) == (3, ["mcp"])
    assert any("position 4" in line for line in lines)


@pytest.mark.parametrize("task,words", [
    ({"status": "queued", "queue_position": 4}, "still in the queue at position 4"),
    ({"status": "queued"}, "still in the queue"),
    # Taken by the worker, but another recording holds the slot (vts-2pp9).
    ({"status": "waiting", "queue": "gpu", "queue_position": 2},
     "still in the queue behind another recording (gpu, position 2)"),
    ({"status": "waiting", "queue": "gpu", "queue_position": None},
     "still in the queue behind another recording (gpu)"),
    ({"status": "waiting"}, "still in the queue behind another recording"),
    ({"status": "running", "steps": [
        {"name": "download", "status": "completed"}, {"name": "asr", "status": "running"}]},
     "running, at step asr"),
])
def test_a_run_that_gave_up_says_where_the_task_stands(task, words):
    assert live_check.waiting_words(task) == words


def test_exit_codes():
    broken, config, late = (
        c("x") for c in (live_check.Broken, live_check.Misconfigured, live_check.NotInTime))
    assert live_check.final_exit_code([]) == 0
    assert live_check.final_exit_code([broken]) == 1
    assert live_check.final_exit_code([config]) == 2
    assert live_check.final_exit_code([late]) == 3
    # Broken somewhere is broken, whatever else did not finish.
    assert live_check.final_exit_code([late, broken]) == 1
    assert live_check.final_exit_code([late, config, broken]) == 1


# ----------------------------------------------------------- token and settings


def test_the_token_is_taken_out_of_every_text(config):
    redact = live_check.Redactor(TOKEN)
    for text in (TOKEN, f"Bearer {TOKEN}", json.dumps({"a": TOKEN}), TOKEN[:20], "vts_AnotherTokenOfSomebody"):
        assert "vts_" not in redact(text), text
    assert redact("vts_ is the prefix of a token") == "vts_ is the prefix of a token"
    assert TOKEN not in repr(config)


async def test_the_api_does_not_follow_a_redirect(config):
    hosts = []

    def elsewhere(request):
        hosts.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://login.example.net/"})

    api = live_check.Api(config, transport=httpx.MockTransport(elsewhere))
    with pytest.raises(live_check.Broken) as caught:
        await api.json("/api/me")
    assert hosts == ["vts.example"]
    assert "login.example.net" in caught.value.seen


@pytest.mark.parametrize("change", [
    {"VTS_LIVE_CHECK_URL": ""}, {"VTS_LIVE_CHECK_TOKEN": ""},
    {"VTS_LIVE_CHECK_USER": ""}, {"VTS_LIVE_CHECK_LINK": ""},
    {"VTS_LIVE_CHECK_URL": "vts.example"}, {"VTS_LIVE_CHECK_URL": "https://u:p@vts.example"},
    {"VTS_LIVE_CHECK_URL": "https://vts.example/app"}, {"VTS_LIVE_CHECK_URL": "https://vts.example:x"},
    {"VTS_LIVE_CHECK_LINK": "file:///etc/passwd"},
    {"VTS_LIVE_CHECK_TIMEOUT": "soon"}, {"VTS_LIVE_CHECK_TIMEOUT": "5"},
    {"VTS_LIVE_CHECK_FILE": "/no/such/file.mp3"},
    {"VTS_LIVE_CHECK_TOKEN": "something-secret"},
])
def test_wrong_settings_end_with_exit_code_2(change, capsys):
    assert live_check.main(ENV | change) == 2
    assert "something-secret" not in capsys.readouterr().out


@pytest.mark.parametrize(("written", "origin"), [
    ("HTTPS://VTS.Example", "https://vts.example"),
    ("https://vts.example:443", "https://vts.example"),
    ("http://VTS.example:80/", "http://vts.example"),
    ("https://Vts.Example:8443", "https://vts.example:8443"),
    ("http://[::1]:80", "http://[::1]"),
])
def test_the_origin_is_the_one_a_browser_reports(written, origin):
    # The UI walk compares it with `new URL(...).origin` of each request.
    assert live_check.read_config(ENV | {"VTS_LIVE_CHECK_URL": written}).origin == origin
