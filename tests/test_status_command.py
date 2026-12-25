"""The command `python -m vts.status` (vts-sf93.11).

The command runs in a child process of its own. This may be a host where VTS is
installed, so the child gets nothing of the host: a new environment, an empty
working directory (no config.yaml and no .env), the file of the installation
stubbed out as tests/conftest.py does it, and the address of every service set.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from tests._db import TEST_DATABASE_URL, ensure_pgvector, make_test_engine
from vts import __version__
from vts.core.config import Settings
from vts.db.base import Base
from vts.services import system_status

ROOT = Path(__file__).resolve().parent.parent
PARTS = ("queue", "runs", "failures")

RUN = """
import runpy
import vts.core.config
vts.core.config._load_yaml_overrides = lambda: {}
from vts.services import system_status
%s
runpy.run_module("vts.status", run_name="__main__")
"""


def closed_port() -> int:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        return taken.getsockname()[1]


@pytest.fixture
def run(tmp_path):
    """Runs the command; `patch` is Python for the child to run before it."""

    def run_status(*, patch: str = "", **settings: str) -> subprocess.CompletedProcess:
        away = f"127.0.0.1:{closed_port()}"
        environment = {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(ROOT),
            "VTS_DATABASE_URL": TEST_DATABASE_URL,
            "VTS_REDIS_URL": f"redis://{away}/0",
            "VTS_WHISPER_URL": f"http://{away}",
            "VTS_DIARIZATION_URL": f"http://{away}",
            "VTS_LLM_URL": f"http://{away}/v1",
            **settings,
        }
        try:
            return subprocess.run(
                [sys.executable, "-c", RUN % patch],
                cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=30,
            )
        except subprocess.TimeoutExpired:
            pass
        # Not the exception: its traceback shows the environment.
        pytest.fail("the command did not end")

    return run_status


@pytest.fixture
async def database():
    """The tables, empty."""
    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()


def report_of(done: subprocess.CompletedProcess) -> dict:
    """The one object, from a run that said nothing else."""
    assert (done.returncode, done.stderr) == (0, "")
    return json.loads(done.stdout)


def test_the_command_prints_one_object(run, database):
    report = report_of(run())

    checks = report["checks"]
    assert set(report) == {"schema", "version", "at", "checks", *PARTS}
    assert (report["schema"], report["version"]) == (1, __version__)
    assert datetime.fromisoformat(report["at"]).utcoffset() == timedelta(0)
    assert set(checks) == {"database", "redis", "worker", "asr", "diarization", "llm"}
    assert checks["database"] == {"state": "ok", "ms": checks["database"]["ms"]}
    assert isinstance(checks["database"]["ms"], int)
    assert checks["redis"]["state"] == "down"
    assert checks["worker"] == {"state": "unknown"}
    for backend in ("asr", "diarization", "llm"):
        assert checks[backend]["state"] == "down"
        assert checks[backend]["error"] == "ConnectError"
    assert {part: report[part] for part in PARTS} == {
        "queue": {"queued": 0, "running": 0, "oldest_queued_at": None},
        "runs": {"last_success_at": None, "failed_since_success": 0, "active": []},
        "failures": [],
    }


def test_database_away(run):
    done = run(VTS_DATABASE_URL=(
        f"postgresql+asyncpg://vts:s3cretpw@127.0.0.1:{closed_port()}/vts"
    ))
    report = report_of(done)
    assert report["checks"]["database"]["state"] == "down"
    assert report["checks"]["database"]["error"].isidentifier()
    assert [report[part] for part in PARTS] == [None, None, None]
    assert "s3cretpw" not in done.stdout + done.stderr


@pytest.mark.parametrize("name, check", [
    ("VTS_DATABASE_URL", "database"),
    ("VTS_REDIS_URL", "redis"),
    ("VTS_LLM_URL", "llm"),
])
def test_an_address_that_cannot_be_read_is_down(run, database, name, check):
    done = run(**{name: "//user:s3cretpw@host:port/x"})
    checks = report_of(done)["checks"]
    assert checks[check]["state"] == "down"
    assert checks[check]["error"].isidentifier()
    assert checks["asr"]["error"] == "ConnectError"
    assert "s3cretpw" not in done.stdout


def test_one_broken_check_does_not_stop_the_others(run, database):
    done = run(patch="""
async def broken(session, *, now):
    raise RuntimeError("MARKER")
system_status.read_runs = broken
""")
    report = report_of(done)
    assert report["checks"]["database"]["state"] == "ok"
    assert report["checks"]["asr"]["error"] == "ConnectError"
    assert [report[part] for part in PARTS] == [None, None, None]
    assert "MARKER" not in done.stdout


async def test_slow_runs_do_not_make_the_database_down(run, database):
    report = report_of(run(patch="""
from sqlalchemy import text
async def slow(session, *, now):
    await session.execute(text("SELECT pg_sleep(20)"))
system_status.read_runs = slow
system_status.CHECK_TIMEOUT_S = 1.0
"""))
    assert report["checks"]["database"]["state"] == "ok"
    assert [report[part] for part in PARTS] == [None, None, None]

    # The server does not go on with it: a slow database gets no slower.
    await asyncio.sleep(1)
    engine = make_test_engine()
    async with engine.connect() as conn:
        left = await conn.scalar(text(
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'active'"
            " AND datname = current_database() AND query = 'SELECT pg_sleep(20)'"
        ))
    await engine.dispose()
    assert left == 0


def test_a_hanging_lookup_does_not_hold_the_command(run):
    began = time.monotonic()
    done = run(
        patch="""
import socket, time
socket.getaddrinfo = lambda *args, **kwargs: time.sleep(60)
""",
        VTS_DATABASE_URL="postgresql+asyncpg://vts:vts@db.example.invalid/vts",
        VTS_REDIS_URL="redis://redis.example.invalid/0",
        VTS_WHISPER_URL="http://asr.example.invalid",
        VTS_DIARIZATION_URL="http://diarization.example.invalid",
        VTS_LLM_URL="http://llm.example.invalid/v1",
    )
    took = time.monotonic() - began

    checks = report_of(done)["checks"]
    assert took < 16
    # Only the patched lookup hangs; a real one fails at once.
    for name in ("database", "redis"):
        assert checks[name]["error"] == "TimeoutError"
        assert checks[name]["ms"] >= 4900
    assert {checks[name]["state"] for name in ("asr", "diarization", "llm")} <= {"slow", "down"}


def test_settings_that_cannot_be_read(run):
    done = run(VTS_PORT="s3cretpw")
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr == "vts.status: ValidationError\n"


def test_errors_of_libraries_are_named_without_their_text(run, database):
    """asyncio puts the text of a lost exception into the message itself."""
    done = run(patch="""
import asyncio, logging, warnings
async def noisy(session, *, now):
    async def lost():
        raise RuntimeError("s3cretpw")
    task = asyncio.create_task(lost())
    await asyncio.sleep(0)
    del task
    warnings.warn("s3cretpw")
    logging.getLogger("lib").warning("s3cretpw")
    asyncio.sleep(0)  # never awaited
    return {"queue": 1, "runs": 2, "failures": 3}
system_status.read_runs = noisy
""")
    assert done.returncode == 0
    assert json.loads(done.stdout)["runs"] == 2
    assert done.stderr == "ERROR asyncio RuntimeError\n"


# --- in this process: nothing here reaches a database or a backend -----------


@pytest.fixture
async def silent_services(monkeypatch):
    """Settings whose five services take a connection and never answer."""
    for name in list(os.environ):
        if name.upper().endswith("_PROXY") or name.upper().startswith("VTS_"):
            monkeypatch.delenv(name)

    async def silent(reader, writer):
        try:
            await reader.read()
        finally:
            writer.close()

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    address = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
    yield Settings(
        _env_file=None,
        database_url=f"postgresql+asyncpg://vts:vts@{address}/vts",
        redis_url=f"redis://{address}/0",
        whisper_url=f"http://{address}",
        diarization_url=f"http://{address}",
        llm_url=f"http://{address}/v1",
    )
    server.close()


async def test_checks_run_at_the_same_time(silent_services, monkeypatch):
    from vts.status import collect

    monkeypatch.setattr(system_status, "CHECK_TIMEOUT_S", 0.5)
    began = time.monotonic()
    report = await collect(silent_services)
    assert time.monotonic() - began < 1.5
    checks = report["checks"]
    assert {name: check["state"] for name, check in checks.items()} == {
        "database": "down", "redis": "down", "worker": "unknown",
        "asr": "slow", "diarization": "slow", "llm": "slow",
    }
    assert checks["database"]["error"] == checks["redis"]["error"] == "TimeoutError"
    assert [report[part] for part in PARTS] == [None, None, None]


async def test_what_is_open_when_the_time_is_over_is_unknown(silent_services, monkeypatch):
    from vts import status

    monkeypatch.setattr(status, "COMMAND_TIMEOUT_S", 0.3)
    report = await status.collect(silent_services)
    assert set(report["checks"]) == {
        "database", "redis", "worker", "asr", "diarization", "llm",
    }
    assert all(check == {"state": "unknown"} for check in report["checks"].values())
    assert [report[part] for part in PARTS] == [None, None, None]


async def test_the_worker_is_read_under_the_prefix_of_the_settings(
    silent_services, monkeypatch,
):
    from vts import status

    now = datetime.now(timezone.utc).isoformat()

    class Redis:
        async def get(self, key):
            assert key == "other:worker:heartbeat"
            return json.dumps({"at": now, "started_at": now, "phase": "running",
                               "version": "1.2.3", "active": 2})

    monkeypatch.setattr(system_status, "CHECK_TIMEOUT_S", 0.3)
    monkeypatch.setattr(status, "make_redis", lambda url: Redis())
    silent_services.redis_prefix = "other:"
    checks = (await status.collect(silent_services))["checks"]
    assert checks["redis"]["state"] == "ok"
    assert (checks["worker"]["state"], checks["worker"]["active"]) == ("ok", 2)
