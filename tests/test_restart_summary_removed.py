"""'Restart summary' and 'Apply a prompt...' are gone, with all their code (vts-6ybt).

The reprocess dialog and POST /api/recordings/{id}/reprocess replace both. The
tests read the real tree, so a leftover handler, flag or capability fails here
rather than rotting as dead code.
"""

from __future__ import annotations

import importlib
import re
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
VTS = ROOT / "vts"
STATIC = VTS / "static"


def _files(base: Path, suffixes: tuple[str, ...]) -> list[Path]:
    return sorted(p for p in base.rglob("*") if p.is_file() and p.suffix in suffixes)


def _hits(base: Path, suffixes: tuple[str, ...], pattern: str) -> list[str]:
    rx = re.compile(pattern)
    found = []
    for path in _files(base, suffixes):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if rx.search(line):
                found.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
    return found


@pytest.mark.asyncio
async def test_the_restart_summary_route_is_gone(client):
    resp = await client.post(
        f"/api/tasks/{uuid.uuid4()}/restart_summary", json={"mode": "full"}
    )
    # A live endpoint answers 404 "Task not found" for an unknown task; a route
    # that is gone answers the router's own "Not Found".
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Not Found"}


def test_no_route_mentions_restart_summary(authed_app):
    app, _factory = authed_app
    paths = [getattr(r, "path", "") for r in app.routes]
    assert [p for p in paths if "restart_summary" in p] == []


def test_frontend_has_no_restart_summary_code():
    pattern = (
        r"restart_summary|restartSummary|restart-final|restartFinal|restart_final"
        r"|canRestart|can_restart|apply_prompt|applyPrompt"
    )
    assert _hits(STATIC, (".js", ".html", ".css"), pattern) == []


def test_frontend_has_no_restart_summary_i18n_keys():
    keys = r"menu\.restart_summary|restart_final|restartFinal|restart_summary|apply_prompt"
    assert _hits(STATIC / "i18n", (".js",), keys) == []


def test_no_restart_flag_in_the_backend():
    pattern = r"request_restart|is_restart_requested|clear_restart_request|_restart_key|_restart_if_requested"
    assert _hits(VTS, (".py",), pattern) == []


def test_no_restart_capabilities_or_request_model_in_the_backend():
    pattern = r"can_restart|RestartSummaryRequest|restart_final_with_prompts|reset_task_for_summary_restart"
    assert _hits(VTS, (".py",), pattern) == []


def test_the_summary_restart_module_is_gone():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("vts.services.summary_restart")
    assert not (VTS / "services" / "summary_restart.py").exists()
    assert not (STATIC / "js" / "restart-final.js").exists()


def test_worker_held_statuses_live_in_reprocess():
    from vts.db.models import TaskStatus
    from vts.services.reprocess import WORKER_HELD_STATUSES

    assert WORKER_HELD_STATUSES == (TaskStatus.running, TaskStatus.waiting)


def test_task_capabilities_carry_no_restart_flags():
    from vts.api.schemas import TaskCapabilities

    assert set(TaskCapabilities.model_fields) == {"can_resolve_speakers"}
