#!/usr/bin/env python3
"""Live check: can a person still get their transcript from this VTS server?

Run it against a real, running server after a release and once a week, under a
dedicated test user. It submits a link in the browser and over MCP, waits for
the transcript, reads, copies and saves it, and deletes what it created.

    VTS_LIVE_CHECK_URL=https://vts.example.com \\
    VTS_LIVE_CHECK_TOKEN=vts_... \\
    VTS_LIVE_CHECK_USER=live-check@example.com \\
    VTS_LIVE_CHECK_LINK=https://example.com/short-clip.mp4 \\
    .venv/bin/python scripts/live_check.py

Everything comes from the environment; docs/live-check.md lists the variables
and describes the test user. Exit codes: 0 works, 1 broken, 2 misconfigured,
3 not finished in time (or interrupted).

The browser part is scripts/live_check_ui.mjs, run as a child process with the
Playwright of tests/ui. This file never imports `vts`: it knows the server only
from the outside.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import signal
import ssl
import sys
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

EXIT_OK = 0
EXIT_BROKEN = 1
EXIT_MISCONFIGURED = 2
EXIT_NOT_IN_TIME = 3

UI_SCRIPT = Path(__file__).with_name("live_check_ui.mjs")

# The tag every recording of a run carries, given when it is submitted: it
# finds what a killed run left behind. One tag per run, so a run can tell its
# own recordings from another's.
MARKER_PREFIX = "vts-live-check-"
MARKER_RE = re.compile(r"vts-live-check-[0-9a-f]{16}")

CLEANUP_BUDGET_SECONDS = 120
# A marked recording of another run is a leftover only once that run cannot be
# alive any more: older than a whole run plus its cleanup.
LEFTOVER_GRACE_SECONDS = 600

SETTLE_SECONDS = 60  # how long the search index may trail the finished task
POLL_SECONDS = 3
MCP_WAIT_SECONDS = 45  # one wait_for_task call; proxies cut longer silent requests

MCP_TOOLS = {
    "submit_video", "wait_for_task", "get_status", "get_transcript",
    "get_recording_transcript", "search_transcripts", "show_summary",
}


class Outcome(Exception):
    """A step that did not succeed. `exit_code` says how the run ends."""

    exit_code = EXIT_BROKEN
    word = "FAIL"

    def __init__(self, expected: str, seen: str = "", screenshot: str | None = None) -> None:
        super().__init__(expected)
        self.expected, self.seen, self.screenshot = expected, seen, screenshot


class Broken(Outcome):
    pass


class Misconfigured(Outcome):
    exit_code = EXIT_MISCONFIGURED
    word = "CONFIG"


class NotInTime(Outcome):
    exit_code = EXIT_NOT_IN_TIME
    word = "LATE"


def final_exit_code(outcomes: list[Outcome]) -> int:
    """The worst thing that happened: a server that is broken in one place is
    broken even when another part ran out of time."""
    codes = {o.exit_code for o in outcomes}
    return next(
        (c for c in (EXIT_BROKEN, EXIT_MISCONFIGURED, EXIT_NOT_IN_TIME) if c in codes), EXIT_OK,
    )


# ------------------------------------------------------------------- settings


@dataclass(frozen=True)
class Config:
    base_url: str
    token: str = field(repr=False)
    user: str
    link: str
    file: Path | None = None
    timeout: int = 3600
    output_dir: Path | None = None
    mcp_path: str = "/mcp"

    @property
    def origin(self) -> str:
        parts = urlsplit(self.base_url)
        return f"{parts.scheme}://{parts.netloc}"


def read_config(env: Mapping[str, str]) -> Config:
    def value(name: str) -> str:
        return env.get(f"VTS_LIVE_CHECK_{name}", "").strip()

    missing = [f"VTS_LIVE_CHECK_{n}" for n in ("URL", "TOKEN", "USER", "LINK") if not value(n)]
    if missing:
        raise Misconfigured("these variables to be set", ", ".join(missing) + " missing")

    base_url = value("URL").rstrip("/")
    try:
        parts = urlsplit(base_url)
        _ = parts.port
    except ValueError as exc:
        raise Misconfigured("VTS_LIVE_CHECK_URL to be an address", str(exc)) from exc
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise Misconfigured("VTS_LIVE_CHECK_URL to start with http:// or https://")
    if parts.username or parts.password or parts.path or parts.query or parts.fragment:
        raise Misconfigured("VTS_LIVE_CHECK_URL to be scheme and host only, without a path")
    if not value("TOKEN").startswith("vts_"):
        # The value itself is not repeated: it may be another secret.
        raise Misconfigured("VTS_LIVE_CHECK_TOKEN to be a VTS API token (vts_...)")
    if urlsplit(value("LINK")).scheme not in {"http", "https"}:
        raise Misconfigured("VTS_LIVE_CHECK_LINK to be an http(s) link")

    timeout = value("TIMEOUT") or "3600"
    if not timeout.isdecimal() or not 60 <= int(timeout) <= 86400:
        raise Misconfigured("VTS_LIVE_CHECK_TIMEOUT to be 60 to 86400 seconds", timeout)

    file = Path(value("FILE")).resolve() if value("FILE") else None
    if file is not None and not file.is_file():
        raise Misconfigured("VTS_LIVE_CHECK_FILE to be a readable file", str(file))
    output_dir = Path(value("OUTPUT_DIR")).resolve() if value("OUTPUT_DIR") else None
    if output_dir is not None:
        try:
            # The pictures show the test recording; nobody else needs them.
            output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise Misconfigured("VTS_LIVE_CHECK_OUTPUT_DIR to be a writable directory", str(exc)) from exc
    # As a browser writes an origin: lower-case host, no default port. The UI
    # walk compares it with `new URL(request.url).origin`.
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    default = {"http": 80, "https": 443}[parts.scheme]
    base_url = f"{parts.scheme}://{host}" + (f":{parts.port}" if parts.port not in (None, default) else "")
    return Config(
        base_url=base_url, token=value("TOKEN"), user=value("USER").lower(), link=value("LINK"),
        file=file, timeout=int(timeout), output_dir=output_dir,
        mcp_path="/" + (value("MCP_PATH") or "/mcp").strip("/"),
    )


# --------------------------------------------------------------------- output


class Redactor:
    """Takes the token out of any text, as itself, URL-encoded, or in part."""

    def __init__(self, token: str = "") -> None:
        self._values = [v for v in {token, quote(token, safe="")} if v]

    def __call__(self, text: str) -> str:
        for value in self._values:
            text = text.replace(value, "[token]")
        # Any other API token, or a cut-off piece of this one.
        return re.sub(r"vts_[A-Za-z0-9_-]{8,}", "[token]", text)


class Report:
    """One line per step, written as it happens."""

    def __init__(self, redact: Redactor, write: Callable[[str], None] | None = None) -> None:
        self._redact = redact
        self._write = write or (lambda line: print(line, flush=True))
        self.outcomes: list[Outcome] = []

    def _clean(self, text: object, limit: int = 500) -> str:
        """Server text goes to a terminal or a journal: one line, no controls."""
        flat = "".join(c if c.isprintable() else " " for c in self._redact(str(text)))
        flat = " ".join(flat.split())
        return flat if len(flat) <= limit else flat[: limit - 1] + "…"

    def line(self, word: str, seconds: float | None, name: str, detail: str = "") -> None:
        took = f"{seconds:7.1f}s" if seconds is not None else " " * 8
        tail = f" ({self._clean(detail)})" if detail else ""
        self._write(f"{word:<6} {took}  {self._clean(name)}{tail}")

    def failed(self, name: str, seconds: float | None, outcome: Outcome) -> None:
        self.outcomes.append(outcome)
        self.line(outcome.word, seconds, name)
        self._write(f"         expected: {self._clean(outcome.expected)}")
        if outcome.seen:
            self._write(f"         seen:     {self._clean(outcome.seen)}")
        if outcome.screenshot:
            self._write(f"         picture:  {self._clean(outcome.screenshot)}")

    @contextlib.asynccontextmanager
    async def step(self, name: str) -> AsyncIterator[list[str]]:
        """Times the block and reports it. What the block appends to the list
        is shown beside the name."""
        notes: list[str] = []
        started = time.monotonic()
        try:
            yield notes
        except Outcome as exc:
            self.failed(name, time.monotonic() - started, exc)
            raise StepFailed from exc
        except (httpx.HTTPError, OSError) as exc:
            broken = Broken("the server to answer", f"{type(exc).__name__}: {exc}")
            self.failed(name, time.monotonic() - started, broken)
            raise StepFailed from exc
        self.line("ok", time.monotonic() - started, name, "; ".join(notes))


class StepFailed(Exception):
    """The step is already reported; the rest of its walk cannot go on."""


# ------------------------------------------------------------------- HTTP API


def tls_context() -> ssl.SSLContext:
    return ssl.create_default_context()  # honours SSL_CERT_FILE for a private CA


class Api:
    """The server's HTTP API as the test user.

    Redirects are never followed and proxies from the environment are not used:
    the token goes to the configured origin and nowhere else.
    """

    def __init__(self, config: Config, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = httpx.AsyncClient(
            base_url=config.base_url,
            headers={"Authorization": f"Bearer {config.token}", "Accept": "application/json, */*"},
            timeout=30, follow_redirects=False, trust_env=False,
            verify=tls_context(), transport=transport,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def call(
        self, method: str, path: str, *, ok: tuple[int, ...] = (200,), **kwargs: Any,
    ) -> httpx.Response:
        response = await self._http.request(method, path, **kwargs)
        if response.status_code not in ok:
            where = response.headers.get("location")
            raise Broken(
                f"{method} {path} to answer {' or '.join(map(str, ok))}",
                f"{response.status_code}" + (f" to {where}" if where else f" {response.text[:300]}"),
            )
        return response

    async def json(self, path: str, **kwargs: Any) -> Any:
        response = await self.call("GET", path, **kwargs)
        try:
            return response.json()
        except ValueError as exc:
            raise Broken(f"GET {path} to answer JSON", response.text[:200]) from exc

    async def text(self, path: str) -> str:
        return (await self.call("GET", path, headers={"Accept": "text/plain"})).text


async def check_server(api: Api, config: Config, notes: list[str]) -> None:
    await api.call("GET", "/healthz")
    notes.append("version " + str((await api.json("/api/version")).get("version")))


async def check_user(api: Api, config: Config) -> None:
    """Refuse anyone but the expected test user: this program deletes things."""
    response = await api.call("GET", "/api/me", ok=(200, 401, 403))
    if response.status_code != 200:
        raise Misconfigured(
            "the token to be accepted", f"{response.status_code} {response.text[:200]}",
        )
    me = response.json()
    names = {str(me.get("requested_by")).lower(), str(me.get("acting_as")).lower()}
    if names != {config.user}:
        raise Misconfigured(
            f"the token to belong to {config.user}", f"it belongs to {' acting as '.join(sorted(names))}",
        )
    if me.get("is_admin") is not False:
        raise Misconfigured("the test user not to be an administrator", f"{config.user} is one")


# -------------------------------------------------------------------- cleanup


def _tag_names(item: Mapping[str, Any]) -> set[str]:
    return {str(tag.get("name")) for tag in item.get("tags") or []}


def _created(item: Mapping[str, Any]) -> datetime:
    created = datetime.fromisoformat(str(item["created_at"]))
    return created if created.tzinfo else created.replace(tzinfo=UTC)


class Cleanup:
    """Deletes what this run created, and nothing else.

    Two ways to know it: the ids recorded when the server returned them, and
    the run's own marker, for a submit whose answer never arrived.
    """

    def __init__(self, api: Api, marker: str) -> None:
        self._api = api
        self.marker = marker
        self.tasks: set[str] = set()

    async def _marked(self, marker: str) -> tuple[dict[str, datetime], dict[str, datetime]]:
        """Recordings and tasks carrying the marker, with their creation time.

        The answer is checked again here: a server that ignored the filter
        would otherwise name everything the user has.
        """
        listed = (await self._api.json(
            "/api/recordings", params={"tag": marker, "limit": 200}))["items"]
        recordings = {str(r["id"]): _created(r) for r in listed if marker in _tag_names(r)}
        tasks: dict[str, datetime] = {}
        # The library leaves out a recording without text; its task is listed.
        for task in await self._api.json("/api/tasks", params={"tag": marker, "limit": 500}):
            if marker not in _tag_names(task):
                continue
            tasks[str(task["id"])] = _created(task)
            if task.get("recording_id"):
                recordings.setdefault(str(task["recording_id"]), _created(task))
        return recordings, tasks

    async def _delete(self, recordings: set[str], tasks: set[str]) -> None:
        for task in sorted(tasks):
            found = await self._api.call("GET", f"/api/recordings/by-task/{task}", ok=(200, 404))
            if found.status_code == 200:
                recordings = recordings | {str(found.json()["id"])}
        for recording in sorted(recordings):
            await self._api.call("DELETE", f"/api/recordings/{recording}", ok=(200, 404))
        for task in sorted(tasks):
            left = await self._api.call("GET", f"/api/tasks/{task}", ok=(200, 404))
            if left.status_code == 200:  # a task without a recording
                await self._api.call("DELETE", "/api/tasks", json={"task_ids": [task]})
        for kind, ids in (("recordings", recordings), ("tasks", tasks)):
            for one in sorted(ids):
                await self._api.call("GET", f"/api/{kind}/{one}", ok=(404,))

    async def _delete_tag(self, marker: str) -> None:
        for tag in await self._api.json("/api/tags"):
            if tag.get("name") == marker and tag.get("count") == 0:
                await self._api.call("DELETE", f"/api/tags/{tag['id']}", ok=(200, 404))

    async def own(self) -> int:
        """Delete this run's recordings; returns how many."""
        recordings, tasks = await self._marked(self.marker)
        everything = self.tasks | set(tasks)
        await self._delete(set(recordings), everything)
        await self._delete_tag(self.marker)
        return max(len(recordings), len(everything))

    async def leftovers(self, older_than: timedelta) -> int:
        """Delete what earlier runs left behind when they were killed."""
        deleted = 0
        for tag in await self._api.json("/api/tags"):
            marker = str(tag.get("name"))
            if not MARKER_RE.fullmatch(marker) or marker == self.marker:
                continue
            recordings, tasks = await self._marked(marker)
            newest = max([*recordings.values(), *tasks.values()], default=None)
            if newest is not None and datetime.now(UTC) - newest < older_than:
                continue  # that run may still be going
            await self._delete(set(recordings), set(tasks))
            await self._delete_tag(marker)
            deleted += len(recordings)
        return deleted


async def clean_up(report: Report, cleanup: Cleanup) -> None:
    """The last step, also after a failure, a timeout or a signal."""
    started = time.monotonic()
    name = "clean up: delete what this run created"
    seen = ""
    for attempt in range(3):
        if attempt:
            await asyncio.sleep(5)
        try:
            remaining = CLEANUP_BUDGET_SECONDS - (time.monotonic() - started)
            async with asyncio.timeout(max(remaining, 1)):
                count = await cleanup.own()
            report.line("ok", time.monotonic() - started, name, f"{count} recordings")
            return
        except Broken as exc:
            seen = f"{exc.expected}: {exc.seen}"
        except (httpx.HTTPError, OSError, TimeoutError) as exc:
            seen = f"{type(exc).__name__}: {exc}"
    report.failed(name, time.monotonic() - started, Broken(
        "every recording of this run to be deleted",
        f"{seen}; the next run deletes what carries the tag {cleanup.marker}",
    ))


# ----------------------------------------------------------------- the UI walk


async def ui_walk(
    config: Config, api: Api, report: Report, cleanup: Cleanup, *, file: Path | None, until: float,
) -> None:
    """Run the browser part and report its steps."""
    label = "UI file" if file else "UI link"
    order = {
        "base": config.origin, "token": config.token, "marker": cleanup.marker, "label": label,
        "link": None if file else config.link, "file": str(file) if file else None,
        "timeoutMs": max(1, int((until - time.monotonic()) * 1000)),
        "outputDir": str(config.output_dir) if config.output_dir else None,
    }
    # The token goes in through stdin: an argument or a variable of the child
    # would be readable in the process list and inherited by the browser.
    env = {k: v for k, v in os.environ.items() if k != "VTS_LIVE_CHECK_TOKEN"}
    try:
        child = await asyncio.create_subprocess_exec(
            "node", str(UI_SCRIPT), env=env, limit=8 * 1024 * 1024,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        report.failed(f"{label}: start the browser", None, Misconfigured(
            "node to be installed", str(exc)))
        raise StepFailed from exc

    assert child.stdin and child.stdout and child.stderr
    errors = asyncio.create_task(child.stderr.read())
    ended = failed = False
    task_id = None
    try:
        with contextlib.suppress(ConnectionError):
            child.stdin.write(json.dumps(order).encode())
            await child.stdin.drain()
            child.stdin.close()
        async for raw in child.stdout:
            event = json.loads(raw)
            if event["type"] == "created":
                task_id = str(event["task_id"])
                cleanup.tasks.add(task_id)
            elif event["type"] == "ok":
                report.line("ok", event["seconds"], f"{label}: {event['name']}", event.get("detail") or "")
            elif event["type"] == "failed":
                kind = {"late": NotInTime, "config": Misconfigured}.get(event["kind"], Broken)
                failed = True
                report.failed(f"{label}: {event['name']}", event["seconds"], kind(
                    event["expected"], event["seen"], event.get("screenshot")))
            elif event["type"] == "end":
                ended = True
        await child.wait()
        stderr = (await errors).decode(errors="replace")
    finally:
        errors.cancel()
        await _stop(child)
    if failed:
        raise StepFailed
    if not ended:
        report.failed(f"{label}: browser", None, Broken(
            "the browser part to run to its end",
            f"exit {child.returncode}: {stderr[-400:]}"))
        raise StepFailed
    async with report.step(f"{label}: the server processed it itself"):
        await not_cloned(api, task_id)


async def _stop(child: asyncio.subprocess.Process) -> None:
    """SIGTERM first: Playwright then closes the browser it started."""
    if child.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        child.terminate()
        try:
            async with asyncio.timeout(10):
                await child.wait()
        except TimeoutError:
            child.kill()
            await child.wait()


async def not_cloned(api: Api, task_id: str | None) -> None:
    """The server copies a finished result when another user has submitted the
    same link with the same settings. Then nothing was downloaded or
    transcribed, and the check has shown nothing."""
    task = await api.json(f"/api/tasks/{task_id}")
    if any("cloned from donor" in str(step.get("message")) for step in task["steps"]):
        raise Misconfigured(
            "a link no other user of the server has submitted",
            "the server copied another user's result instead of processing the link",
        )


# ---------------------------------------------------------------- the MCP walk


def first_difference(want: str, got: str) -> str:
    at = next((i for i, (a, b) in enumerate(zip(want, got, strict=False)) if a != b),
              min(len(want), len(got)))
    return (f"{len(got)} characters instead of {len(want)}, different from character {at}: "
            f"{got[max(0, at - 20):at + 40]!r} instead of {want[max(0, at - 20):at + 40]!r}")


def same_text(what: str, want: str, got: str) -> None:
    if want != got:
        raise Broken(f"{what} to be the text the API returns", first_difference(want, got))


def search_phrase(transcript: str) -> str:
    """The first dozen words somebody said."""
    return " ".join(transcript.split()[:12])


def waiting_words(task: Mapping[str, Any]) -> str:
    """Where a task stands, for a run that gave up on it. `waiting`: the worker
    has taken it, and another recording holds the slot it needs, so it still
    queues."""
    status = task.get("status")
    place = task.get("queue_position")
    if status == "queued":
        return "still in the queue" + (f" at position {place}" if place else "")
    if status == "waiting":
        where = ", ".join(filter(None, [task.get("queue"), f"position {place}" if place else ""]))
        return "still in the queue behind another recording" + (f" ({where})" if where else "")
    running = [s["name"] for s in task.get("steps") or [] if s.get("status") == "running"]
    return f"{status}" + (f", at step {running[0]}" if running else "")


async def mcp_walk(config: Config, api: Api, report: Report, cleanup: Cleanup, *, until: float) -> None:
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport
    from fastmcp.exceptions import ToolError

    def http_client(headers=None, timeout=None, auth=None, **_: Any) -> httpx.AsyncClient:
        # FastMCP's own client follows redirects; this one must not (see Api).
        return httpx.AsyncClient(
            headers=headers, timeout=timeout, auth=auth, follow_redirects=False,
            trust_env=False, verify=tls_context(),
        )

    client = Client(StreamableHttpTransport(
        f"{config.base_url}{config.mcp_path}/",
        headers={"Authorization": f"Bearer {config.token}"},
        httpx_client_factory=http_client,
    ))

    async def call(name: str, **args: Any) -> dict[str, Any]:
        try:
            result = await client.call_tool(name, args)
        except ToolError as exc:
            raise Broken(f"{name} to answer", str(exc)) from exc
        return result.structured_content or {}

    async with contextlib.AsyncExitStack() as stack:
        async with report.step("MCP: connect and list the tools") as notes:
            try:
                await stack.enter_async_context(client)
                tools = {t.name for t in await client.list_tools()}
            except (httpx.HTTPError, RuntimeError) as exc:
                raise Broken(
                    f"{config.mcp_path} to accept the token", f"{type(exc).__name__}: {exc}") from exc
            if missing := MCP_TOOLS - tools:
                raise Broken("the MCP server to offer its tools", "missing: " + ", ".join(sorted(missing)))
            notes.append(f"{len(tools)} tools")

        async with report.step("MCP: submit_video"):
            submitted = await call("submit_video", url=config.link, tags=[cleanup.marker])
            task_id = str(submitted["task_id"])
            cleanup.tasks.add(task_id)

        async with report.step("MCP: wait_for_task until it is done"):
            while True:
                left = until - time.monotonic()
                if left <= 1:
                    task = await api.json(f"/api/tasks/{task_id}")
                    raise NotInTime("the task to finish in time", waiting_words(task))
                waited = await call(
                    "wait_for_task", task_id=task_id, until="done",
                    timeout_seconds=int(min(left, MCP_WAIT_SECONDS)),
                )
                if waited["status"] == "completed":
                    break
                if waited["reached"]:
                    status = await call("get_status", task_id=task_id)
                    raise Broken("the task to be completed", f"{waited['status']}: {status.get('error')}")
            await not_cloned(api, task_id)

        recording_id = str((await api.json(f"/api/recordings/by-task/{task_id}"))["id"])
        async with report.step("MCP: get_transcript and get_recording_transcript") as notes:
            want = await api.text(f"/api/recordings/{recording_id}/text/raw")
            if not want.strip():
                raise Broken("a transcript with text", "it is empty; does the link contain speech?")
            same_text("get_transcript", want, (await call("get_transcript", task_id=task_id))["content"])
            same_text("get_recording_transcript", want, (
                await call("get_recording_transcript", recording_id=recording_id))["content"])
            notes.append(f"{len(want)} characters")

        async with report.step("MCP: search_transcripts finds a phrase of it"):
            phrase, waiting = search_phrase(want), time.monotonic() + SETTLE_SECONDS
            while True:
                found = await call("search_transcripts", query=phrase, limit=50)
                if any(str(hit["recording_id"]) == recording_id for hit in found["hits"]):
                    break
                if time.monotonic() > waiting:
                    raise Broken(
                        f"a search for {phrase!r} to find this recording",
                        f"{found['total']} passages, none of it (is indexing switched on?)")
                await asyncio.sleep(POLL_SECONDS)

        async with report.step("MCP: show_summary") as notes:
            summary = await api.text(f"/api/recordings/{recording_id}/text/summary")
            if not summary.strip():
                raise Broken("a summary with text", "it is empty")
            same_text("show_summary", summary, (
                await call("show_summary", recording_id=recording_id))["markdown"])
            notes.append(f"{len(summary)} characters")


# --------------------------------------------------------------------- the run


async def check(config: Config, report: Report) -> None:
    """All the walks, then the cleanup. A walk that fails does not stop the
    others: which of them work is most of the diagnosis."""
    api = Api(config)
    cleanup = Cleanup(api, MARKER_PREFIX + secrets.token_hex(8))
    until = time.monotonic() + config.timeout
    try:
        with contextlib.suppress(StepFailed):
            async with report.step("the server answers") as notes:
                await check_server(api, config, notes)
            async with report.step("the token belongs to the test user"):
                await check_user(api, config)
            await _walks(config, api, report, cleanup, until)
    finally:
        await api.close()


async def _walks(config: Config, api: Api, report: Report, cleanup: Cleanup, until: float) -> None:
    try:
        with contextlib.suppress(StepFailed):
            async with report.step("clean up: leftovers of killed runs") as notes:
                older = timedelta(seconds=config.timeout + LEFTOVER_GRACE_SECONDS)
                notes.append(f"{await cleanup.leftovers(older)} recordings")
        walks: list[tuple[str, Callable[[], Any]]] = [
            ("UI link", lambda: ui_walk(config, api, report, cleanup, file=None, until=until)),
        ]
        if config.file is not None:
            walks.append(
                ("UI file", lambda: ui_walk(config, api, report, cleanup, file=config.file, until=until)))
        walks.append(("MCP", lambda: mcp_walk(config, api, report, cleanup, until=until)))
        for name, walk in walks:
            if until - time.monotonic() < 5:
                report.failed(f"{name}: not started", None, NotInTime(
                    f"all the walks to fit into {config.timeout} seconds", "no time left"))
                continue
            with contextlib.suppress(StepFailed):
                # Each walk watches the time itself and says where it stood;
                # this only ends one that hangs.
                try:
                    async with asyncio.timeout_at(
                        asyncio.get_running_loop().time() + until - time.monotonic() + 180
                    ):
                        await walk()
                except TimeoutError:
                    report.failed(f"{name}: hung", None, Broken(
                        "every request to end", "one was still open 3 minutes after the time was up"))
    finally:
        # Entered with a cancellation under way after a signal; the cleanup
        # runs as a task of its own, which that cancellation does not touch.
        await asyncio.shield(asyncio.create_task(clean_up(report, cleanup)))


async def supervise(config: Config, report: Report) -> int:
    loop = asyncio.get_running_loop()
    run = asyncio.create_task(check(config, report))
    interrupted: list[str] = []

    def on_signal(name: str) -> None:
        # Only the first one cancels: a second must not stop the cleanup.
        if not interrupted:
            interrupted.append(name)
            run.cancel()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(sig, on_signal, sig.name)
    try:
        await run
    except asyncio.CancelledError:
        pass
    except Exception as exc:  # noqa: BLE001 - reported through the redactor, never as a traceback
        report.failed("the check itself", None, Broken(
            "no unexpected error", f"{type(exc).__name__}: {exc}"))
    if interrupted:
        report.failed("interrupted", None, NotInTime("the check to run to its end", interrupted[0]))
    return final_exit_code(report.outcomes)


def main(env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    report = Report(Redactor(env.get("VTS_LIVE_CHECK_TOKEN", "").strip()))
    try:
        config = read_config(env)
    except Misconfigured as exc:
        report.failed("the settings", None, exc)
        code = EXIT_MISCONFIGURED
    else:
        code = asyncio.run(supervise(config, report))
    word = {EXIT_OK: "works", EXIT_BROKEN: "broken", EXIT_MISCONFIGURED: "misconfigured",
            EXIT_NOT_IN_TIME: "not finished in time"}[code]
    print(f"result: {word} (exit {code})", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
