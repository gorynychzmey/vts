"""The UI tests' status-flag fixture must equal what the server serves.

tests/ui/status-flags.mjs stands in for GET /api/status-config in the browser
scenarios. A fixture that drifts from vts.services.task_status.status_flags()
makes a scenario pass against a page the real server would not produce.
"""
from __future__ import annotations

import re
from pathlib import Path

from vts.services.task_status import status_flags

FIXTURE = Path(__file__).parent / "ui" / "status-flags.mjs"
_ROW = re.compile(r"^\s*(\w+):\s*\{(.*?)\},?\s*$")
_PAIR = re.compile(r"(\w+):\s*(true|false)")


def _parse_fixture() -> dict[str, dict[str, bool]]:
    parsed: dict[str, dict[str, bool]] = {}
    for line in FIXTURE.read_text().splitlines():
        match = _ROW.match(line)
        if not match:
            continue
        parsed[match.group(1)] = {k: v == "true" for k, v in _PAIR.findall(match.group(2))}
    return parsed


def test_the_fixture_parses_every_status():
    assert len(_parse_fixture()) == len(status_flags())


def test_the_ui_fixture_equals_the_server_flags():
    assert _parse_fixture() == status_flags()
