"""Decide in CI whether the browser UI suite has to run (vts-lbww).

    python scripts/ui_suite_needed.py >> "$GITHUB_OUTPUT"     # ui=true | ui=false

A pull request is compared with its base. Anything else (a push to main, a
release build) is compared with the last commit on which the suite really
passed. Comparing with the previous push is not enough: when a push that
changed the frontend is cancelled by the next one, or fails, the push after it
sees no frontend change, skips the suite and turns green with an unverified UI.

Every doubt ends in `ui=true`: a needless run is cheaper than a frontend
regression that CI skipped silently. The reasoning goes to stderr.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable

# tests/ui/** is included so that a change to the harness or a scenario is
# verified too. The MCP Apps views (vts/mcp/ui/) are assembled outside
# vts/static/ but share the player core and are driven by the same suite.
# The workflow decides how the suite runs, so changing it needs a run as well.
# One scenario runs scripts/live_check_ui.mjs itself.
UI_PATHS = re.compile(
    r"^(vts/static/|tests/ui/|vts/mcp/ui/|scripts/live_check_ui\.mjs$|\.github/workflows/ui-suite\.yml$)"
)
# In a called workflow GitHub names the job "<caller job> / Browser UI verifier".
UI_JOB = "Browser UI verifier"
RUNS_TO_SEARCH = 40


def _run(*cmd: str) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60).stdout


def touches_ui(paths: Iterable[str]) -> bool:
    return any(UI_PATHS.match(p) for p in paths)


def suite_passed(jobs: Iterable[dict]) -> bool:
    return any(
        job["name"].split(" / ")[-1] == UI_JOB and job["conclusion"] == "success" for job in jobs
    )


def last_verified(repo: str, sha: str, run: Callable[..., str] = _run) -> str | None:
    """The newest ancestor of `sha` (or `sha`) on which the suite passed."""
    runs = json.loads(run(
        "gh", "api", f"repos/{repo}/actions/workflows/tests.yml/runs"
                     f"?branch=main&event=push&per_page={RUNS_TO_SEARCH}",
    ))["workflow_runs"]
    for item in runs:
        head = item["head_sha"]
        try:
            run("git", "merge-base", "--is-ancestor", head, sha)
        except subprocess.CalledProcessError:
            continue  # newer than this commit, or no longer in the history
        jobs = json.loads(run("gh", "api", f"repos/{repo}/actions/runs/{item['id']}/jobs?per_page=100"))
        if suite_passed(jobs["jobs"]):
            return head
    return None


def needed(env: dict[str, str], run: Callable[..., str] = _run) -> tuple[bool, str]:
    sha = env["GITHUB_SHA"]
    try:
        base = env.get("PR_BASE_SHA") or last_verified(env["GITHUB_REPOSITORY"], sha, run)
        if not base:
            return True, f"no commit with a passed UI suite in the last {RUNS_TO_SEARCH} runs"
        # --no-renames: a file moved out of vts/static/ is a UI change too.
        changed = run("git", "diff", "--name-only", "--no-renames", base, sha).splitlines()
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as exc:
        return True, f"could not find out what changed: {exc!r}"
    ui = [p for p in changed if touches_ui([p])]
    if ui:
        return True, f"{len(ui)} UI file(s) changed since {base}: {', '.join(ui[:10])}"
    return False, f"no UI file changed since {base}"


def main() -> int:
    ui, why = needed(dict(os.environ))
    print(f"UI suite {'runs' if ui else 'is not needed'}: {why}", file=sys.stderr)
    print(f"ui={'true' if ui else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
