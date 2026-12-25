"""What works and what does not in an installation (vts-sf93.11).

No result holds the text of an error, which can quote a password: only the
class of the exception or `HTTP <code>`."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from vts.services.worker_heartbeat import heartbeat_key

CHECK_TIMEOUT_S = 5.0
# A heartbeat older than this: the worker is gone or stuck.
WORKER_SILENT_S = 60
# For how long after its start a worker may still be recovering.
WORKER_STARTING_S = 1800


def _ms_since(began: float) -> int:
    return round((time.monotonic() - began) * 1000)


async def check_http(url: str, *, headers: dict[str, str] | None = None) -> dict:
    """One GET. The status line and headers are the answer; the body is not
    read. The client is set up as the real calls of the backends are, so that
    the check takes the same way, a proxy of the environment included."""
    began = time.monotonic()
    state, error = "ok", None
    try:
        # httpx limits each step by itself, so the outer limit holds for the
        # sum. A connection gets a shorter one, for httpx to tell it apart.
        limit = httpx.Timeout(CHECK_TIMEOUT_S, connect=CHECK_TIMEOUT_S * 0.8)
        async with asyncio.timeout(CHECK_TIMEOUT_S):
            async with httpx.AsyncClient(timeout=limit) as client:
                async with client.stream("GET", url, headers=headers) as response:
                    code = response.status_code
        # Another answer below 500 still shows a server at work. A refused key
        # does not: every real call would fail.
        if code >= 500 or code in (401, 403):
            state, error = "down", f"HTTP {code}"
    except httpx.ConnectTimeout as exc:
        state, error = "down", type(exc).__name__
    except (httpx.ReadTimeout, TimeoutError):
        state = "slow"
    except Exception as exc:  # noqa: BLE001 - every failure is a result
        state, error = "down", type(exc).__name__
    result: dict[str, Any] = {"state": state, "ms": _ms_since(began)}
    if error:
        result["error"] = error
    return result


def backend_probes(settings) -> dict[str, tuple[str, dict[str, str]]]:
    """For each backend a GET that costs nothing: its URL and headers."""
    key = settings.llm_api_key
    return {
        "asr": (settings.whisper_url.rstrip("/") + "/", {}),
        "diarization": (settings.diarization_url.rstrip("/") + "/health", {}),
        "llm": (
            settings.llm_url.rstrip("/") + "/models",
            {"Authorization": f"Bearer {key}"} if key else {},
        ),
    }


def _time(value: Any) -> datetime | None:
    """An ISO 8601 time in UTC (without a zone it is taken as UTC), or None."""
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _worker(value: bytes | str | None, *, now: datetime) -> dict:
    """The worker's state as its heartbeat tells it."""
    if value is None:
        beat: dict = {}
        state = "down"
        seen = started = None
    else:
        try:
            beat = json.loads(value)
        except ValueError:
            return {"state": "unknown"}
        if not isinstance(beat, dict):
            return {"state": "unknown"}
        seen, started = _time(beat.get("at")), _time(beat.get("started_at"))
        if seen is None:
            return {"state": "unknown"}
        if (now - seen).total_seconds() > WORKER_SILENT_S:
            state = "down"
        elif beat.get("phase") != "starting":
            state = "ok"
        elif started is None:
            state = "unknown"
        elif (now - started).total_seconds() > WORKER_STARTING_S:
            state = "down"
        else:
            state = "starting"
    return {
        "state": state,
        "last_seen": seen and seen.isoformat(),
        "started_at": started and started.isoformat(),
        "phase": beat.get("phase"),
        "version": beat.get("version"),
        "active": beat.get("active"),
    }


async def check_redis_and_worker(
    redis: Any, prefix: str, *, now: datetime,
) -> tuple[dict, dict]:
    """Both from one read of the heartbeat. Without an answer of Redis nothing
    is known about the worker."""
    began = time.monotonic()
    try:
        # Holds for the client's retries too.
        async with asyncio.timeout(CHECK_TIMEOUT_S):
            value = await redis.get(heartbeat_key(prefix))
    except TimeoutError:
        return {"state": "slow", "ms": _ms_since(began)}, {"state": "unknown"}
    except Exception as exc:  # noqa: BLE001 - every failure is a result
        down = {"state": "down", "ms": _ms_since(began), "error": type(exc).__name__}
        return down, {"state": "unknown"}
    return {"state": "ok", "ms": _ms_since(began)}, _worker(value, now=now)
