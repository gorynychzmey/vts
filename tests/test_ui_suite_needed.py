"""The UI suite must not drop out of CI when a push is cancelled (vts-lbww)."""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("ui_suite_needed", ROOT / "scripts" / "ui_suite_needed.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

CALLED = f"ui / {mod.UI_JOB}"


class World:
    """`gh` and `git` for a linear main c0..cN, oldest first."""

    def __init__(self, commits):
        # [(sha, files changed in it, conclusion of the UI job or None)]
        self.commits = commits
        self.order = [c[0] for c in commits]

    def run(self, *cmd):
        if cmd[:2] == ("gh", "api") and "/workflows/" in cmd[2]:
            return json.dumps({"workflow_runs": [
                {"id": i, "head_sha": sha} for i, (sha, _f, _c) in reversed(list(enumerate(self.commits)))
            ]})
        if cmd[:2] == ("gh", "api"):
            conclusion = self.commits[int(re.search(r"/runs/(\d+)/jobs", cmd[2])[1])][2]
            return json.dumps({"jobs": [
                {"name": "pytest", "conclusion": "success"}, {"name": CALLED, "conclusion": conclusion},
            ]})
        if cmd[:3] == ("git", "merge-base", "--is-ancestor"):
            if cmd[3] not in self.order or self.order.index(cmd[3]) > self.order.index(cmd[4]):
                raise subprocess.CalledProcessError(1, cmd)
            return ""
        if cmd[:4] == ("git", "diff", "--name-only", "--no-renames"):
            a, b = self.order.index(cmd[4]), self.order.index(cmd[5])
            return "\n".join(f for c in self.commits[a + 1:b + 1] for f in c[1])
        raise AssertionError(cmd)

    def needed(self, sha, **env):
        return mod.needed({"GITHUB_SHA": sha, "GITHUB_REPOSITORY": "o/r", **env}, self.run)[0]


@pytest.mark.parametrize("lost", ["cancelled", "failure", "skipped", None])
def test_a_frontend_change_whose_run_did_not_pass_is_verified_by_the_next_push(lost):
    world = World([
        ("c0", [], "success"),
        ("c1", ["vts/static/js/app.js"], lost),
        ("c2", ["docs/x.md"], None),
    ])
    assert world.needed("c2") is True


def test_nothing_runs_when_the_frontend_is_unchanged_since_the_last_pass():
    world = World([
        ("c0", ["vts/static/js/app.js"], "success"),
        ("c1", ["vts/api/main.py"], "skipped"),
        ("c2", ["docs/x.md"], None),
    ])
    assert world.needed("c2") is False


def test_a_pass_on_a_newer_commit_does_not_vouch_for_an_older_tag():
    world = World([
        ("c0", [], "success"),
        ("c1", ["tests/ui/run.mjs"], "cancelled"),
        ("c2", [], "success"),
    ])
    assert world.needed("c1") is True


def test_a_pull_request_is_compared_with_its_base():
    world = World([("c0", [], None), ("c1", ["vts/mcp/ui/x.html"], None), ("c2", ["a.py"], None)])
    assert world.needed("c2", PR_BASE_SHA="c0") is True
    assert world.needed("c2", PR_BASE_SHA="c1") is False


def test_every_doubt_runs_the_suite():
    assert World([("c0", [], "cancelled")]).needed("c0") is True

    def broken(*cmd):
        raise subprocess.CalledProcessError(1, cmd)

    assert mod.needed({"GITHUB_SHA": "c0", "GITHUB_REPOSITORY": "o/r"}, broken)[0] is True


def test_the_job_the_script_looks_for_exists_and_both_workflows_use_it():
    workflows = ROOT / ".github" / "workflows"
    assert f"name: {mod.UI_JOB}\n" in (workflows / "ui-suite.yml").read_text(encoding="utf-8")
    for caller in ("tests.yml", "build-images.yml"):
        assert "uses: ./.github/workflows/ui-suite.yml" in (workflows / caller).read_text(encoding="utf-8")


def test_the_script_a_scenario_runs_counts_as_frontend():
    assert mod.touches_ui(["scripts/live_check_ui.mjs"]) is True
    assert mod.touches_ui(["scripts/ui_suite_needed.py"]) is False
