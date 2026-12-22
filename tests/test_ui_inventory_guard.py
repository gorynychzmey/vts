"""A capability must not vanish from the inventory without a recorded decision
(vts-6ybt).

Copy and Save on a finished transcript disappeared in 1.15.0: the commit that
removed the buttons also removed their tests and their row in the capability
table, so nothing noticed. The guard keeps a committed list of capability ids
(scripts/ui_inventory_ids.txt). An id that was ever in that list, in any
commit, must still be a row of the table or be listed in REMOVED with the
decision that removed it. Deleting the line in the same commit does not help,
because the history still has it.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("gen_ui_inventory", ROOT / "scripts" / "gen_ui_inventory.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["gen_ui_inventory"] = module
    spec.loader.exec_module(module)
    return module


gen = _load()

COPY = {"entity": "Task artefact", "action": "Copy / save open tab"}
SHARE = {"entity": "Task artefact", "action": "Share a result"}
COPY_ID = "Task artefact / Copy / save open tab"


def _removed(id_, **over):
    return {"id": id_, "removed_in": "abc1234", "reason": "r", "decided_by": "owner", **over}


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root, check=True, capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    if shutil.which("git") is None:
        # The release build runs this suite inside the application image, which
        # has no git. The CI job that has the history must never skip.
        if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
            pytest.fail("git is not installed in CI: the history cannot be checked")
        pytest.skip("git is not installed")
    _git(tmp_path, "init", "-q")
    return tmp_path


def _commit_ids(root: Path, ids: list[str], message: str) -> Path:
    path = root / "ids.txt"
    path.write_text("".join(f"{i}\n" for i in sorted(ids)), encoding="utf-8")
    _git(root, "add", "ids.txt")
    _git(root, "commit", "-q", "-m", message)
    return path


# --- the rule ----------------------------------------------------------------


def test_a_known_capability_missing_from_the_table_fails_and_says_whose_decision_it_is():
    problems = gen.guard_problems([SHARE], [], known=[COPY_ID, "Task artefact / Share a result"], history=set())
    assert len(problems) == 1
    assert COPY_ID in problems[0]
    assert "owner" in problems[0] and "REMOVED" in problems[0]


def test_a_removed_capability_with_a_recorded_decision_passes():
    assert gen.guard_problems([SHARE], [_removed(COPY_ID)], known=[COPY_ID], history=set()) == []


def test_a_removal_without_a_decision_is_not_a_record():
    for field in ("removed_in", "reason", "decided_by"):
        problems = gen.guard_problems([SHARE], [_removed(COPY_ID, **{field: " "})], known=[COPY_ID], history=set())
        assert problems and field in problems[0]


def test_an_id_in_both_the_table_and_the_removed_list_is_a_contradiction():
    problems = gen.guard_problems([COPY], [_removed(COPY_ID)], known=[COPY_ID], history=set())
    assert problems and "both" in problems[0]


def test_an_id_only_in_the_history_still_counts():
    problems = gen.guard_problems([SHARE], [], known=[], history={COPY_ID})
    assert problems and COPY_ID in problems[0]


# --- the original loss, replayed ---------------------------------------------


def test_deleting_the_row_and_its_list_line_together_is_caught_by_the_history(repo):
    path = _commit_ids(repo, [COPY_ID, "Task artefact / Share a result"], "add rows")
    # The loss: the row leaves the table and the line leaves the list, in one commit.
    path.write_text("Task artefact / Share a result\n", encoding="utf-8")
    _git(repo, "add", "ids.txt")
    _git(repo, "commit", "-q", "-m", "remove copy and save")

    known = gen.read_ids(path)
    history, problem = gen.history_ids(path, repo, ci=True)
    assert problem is None
    assert COPY_ID not in known and COPY_ID in history
    problems = gen.guard_problems([SHARE], [], known=known, history=history)
    assert problems and COPY_ID in problems[0]


def test_a_row_lost_while_resolving_a_merge_is_caught_by_the_history(repo):
    # `git log -- file` simplifies history: a merge whose file equals one
    # parent's hides the other parent's commits, so a row added on main and
    # dropped in the resolution on a branch was never seen.
    _commit_ids(repo, ["Task artefact / Share a result"], "base")
    _git(repo, "branch", "main-line")
    _git(repo, "checkout", "-q", "-b", "side")
    _commit_ids(repo, ["Task artefact / Share a result", "Other / Side row"], "side adds its row")
    _git(repo, "checkout", "-q", "main-line")
    path = _commit_ids(repo, [COPY_ID, "Task artefact / Share a result"], "main adds copy and save")
    _git(repo, "checkout", "-q", "side")
    _git(repo, "merge", "-q", "-s", "ours", "main-line", "-m", "merge main, dropping its row")
    assert COPY_ID not in gen.read_ids(path)

    history, problem = gen.history_ids(path, repo, ci=True)
    assert problem is None
    assert COPY_ID in history


# --- history that is not there -----------------------------------------------


def test_a_shallow_clone_fails_in_ci_and_only_warns_elsewhere(repo, tmp_path_factory):
    _commit_ids(repo, [COPY_ID], "one")
    path = _commit_ids(repo, [COPY_ID, "Task artefact / Share a result"], "two")
    shallow = tmp_path_factory.mktemp("shallow") / "clone"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)],
                   check=True, capture_output=True)

    _ids, problem = gen.history_ids(shallow / path.name, shallow, ci=True)
    assert problem and "fetch-depth: 0" in problem
    _ids, problem = gen.history_ids(shallow / path.name, shallow, ci=False)
    assert problem is None


def test_no_git_at_all_fails_in_ci(tmp_path):
    (tmp_path / "ids.txt").write_text("", encoding="utf-8")
    _ids, problem = gen.history_ids(tmp_path / "ids.txt", tmp_path, ci=True)
    assert problem and "history" in problem
    _ids, problem = gen.history_ids(tmp_path / "ids.txt", tmp_path, ci=False)
    assert problem is None


# --- the real table ----------------------------------------------------------


def test_the_committed_list_is_sorted_unique_and_covers_the_table():
    lines = gen.IDS_FILE.read_text(encoding="utf-8").splitlines()
    assert lines == sorted(set(lines)), "scripts/ui_inventory_ids.txt must be sorted, no duplicates (make ui-inventory)"
    assert {gen.cap_id(c) for c in gen.CAPABILITIES} <= set(lines), "a table row is not in the list: run make ui-inventory"


def test_the_real_table_passes_the_guard_against_the_real_history():
    in_ci = bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))
    history, problem = gen.history_ids(gen.IDS_FILE, ROOT, ci=in_ci)
    problems = ([problem] if problem else []) + gen.guard_problems(
        gen.CAPABILITIES, gen.REMOVED, known=gen.read_ids(gen.IDS_FILE), history=history,
    )
    assert problems == []


def test_the_removed_capabilities_found_in_the_history_are_all_recorded():
    removed = {r["id"] for r in gen.REMOVED}
    assert {
        "Task / Inspect one task",
        "Task artefact / Copy / download open tab",
        "Task / Restart summary (full / final only)",
    } <= removed
