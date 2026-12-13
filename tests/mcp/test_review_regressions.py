"""Regressions from the 2026-09-01 review of 1.7.86 (vts-dp8d, hg1k, ohl4, mlvt).

Every one of these shipped. They share a shape worth naming: the code was
verified by *building the server* and by tests that never called the failing
path, so a wrong constructor and a missing import both passed CI.
"""
from __future__ import annotations

import uuid

import pytest


def test_prompt_result_is_built_with_the_fields_the_schema_has():
    """vts-dp8d: get_recording_prompt_result could not return on ANY path.

    It passed ref/title/text; PromptResult declares task_id/source/id/content.
    Constructing it raised ValidationError every time.
    """
    from vts.mcp.schemas import PromptResult

    import ast

    # Assert against the CALL SITE, not just the schema: the bug was that the
    # tool named fields the schema does not have, and a schema-only test
    # passes right through that.
    src = open("vts/mcp/tools_registry/recordings.py").read()
    declared = set(PromptResult.model_fields)
    for node in ast.walk(ast.parse(src)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "PromptResult"
        ):
            passed = {kw.arg for kw in node.keywords if kw.arg}
            unknown = passed - declared
            missing = declared - passed
            assert not unknown, f"PromptResult(...) passes unknown fields: {unknown}"
            assert not missing, f"PromptResult(...) omits required fields: {missing}"


def test_tasks_registry_imports_every_name_it_raises():
    """vts-hg1k: HTTPException was used but never imported -> NameError, not 404."""
    import ast

    src = open("vts/mcp/tools_registry/tasks.py").read()
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.update(a.asname or a.name for a in node.names)
        elif isinstance(node, ast.Import):
            imported.update((a.asname or a.name).split(".")[0] for a in node.names)
    raised = {
        node.exc.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Raise)
        and isinstance(node.exc, ast.Call)          # not a bare `raise`
        and isinstance(node.exc.func, ast.Name)     # not `mod.Error(...)`
    }
    builtins = {"ValueError", "RuntimeError", "TypeError", "KeyError"}
    missing = raised - imported - builtins
    assert not missing, f"raised but not imported: {missing}"


@pytest.mark.asyncio
async def test_task_page_reports_a_real_total(fake_repo_with_tasks):
    """vts-ohl4: TaskPage.total stayed 0 on a non-empty page.

    The field exists so a client can tell a first page from the whole answer.
    Left at 0 it says "nothing here" while handing over rows — worse than
    absent, because it looks authoritative.
    """
    from vts.mcp.tools import list_tasks

    repo, user = fake_repo_with_tasks
    page = await list_tasks(user=user, repo=repo, limit=2)
    assert len(page.tasks) == 2
    assert page.total == 5, f"total={page.total} with 5 tasks in the repo"


@pytest.mark.asyncio
async def test_offset_beyond_the_candidate_ceiling_is_reported_honestly():
    """vts-mlvt: past _MAX_FETCH candidates every page is empty.

    `total` promises more while `offset` can never reach it, which is the same
    silent lie `total` was introduced to remove — just moved one step along.
    """
    from vts.services import corpus_search

    assert corpus_search._MAX_FETCH == 500
    # An offset the fetch budget cannot serve must not be accepted quietly.
    with pytest.raises(ValueError, match="offset"):
        corpus_search._check_offset_reachable(offset=600, limit=10)
    corpus_search._check_offset_reachable(offset=100, limit=10)  # fine


@pytest.mark.asyncio
async def test_delete_task_asks_before_removing_shared_artifacts(monkeypatch):
    """vts-lyii: the MCP delete removed the directory unconditionally.

    Another recording can still own the same directory. The HTTP path checks;
    the tool did not, so going through MCP was the cheaper way to lose
    someone's files.

    Since vts-6ybt the decision lives in ONE place, the delete helpers the
    HTTP routes use too: the tool must go through them, and each helper must
    consult its guard BEFORE the rows go, or the claims it inspects are
    already deleted. (Behaviour: tests/test_delete_run_vs_recording.py.)
    """
    import ast
    import inspect

    import vts.api._helpers.recordings as helpers
    import vts.mcp.tools_registry.tasks as mod

    tree = ast.parse(open(mod.__file__).read())
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_delete_task":
            src = ast.unparse(node)
            assert "delete_recording_and_files" in src, "the tool bypasses the recording delete"
            assert "delete_run" in src, "the tool bypasses the run delete"
            assert "rmtree" not in src.split("delete_run")[0], (
                "files removed before the helper decided they may go"
            )
            break
    else:
        raise AssertionError("_delete_task not found")

    for fn, guard, rows in (
        (helpers.delete_recording, "artifacts_removable_for_recording", "delete(Recording)"),
        (helpers.delete_task, "artifacts_removable_for_task", "delete(Task)"),
    ):
        src = inspect.getsource(fn)
        assert src.index(guard) < src.index(rows), f"{fn.__name__}: guard runs after the rows go"


def test_mcp_delete_logs_who_deleted_what():
    """vts-wnwy: the most destructive tool left no trace at all.

    HTTP logs actor and ids because a 2026-08-24 incident could not be
    reconstructed from `"DELETE /api/tasks" 200 OK`. Through MCP it is worse:
    there is not even an access-log line, and the caller is an agent.
    """
    import ast

    src = open("vts/mcp/tools_registry/tasks.py").read()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_delete_task":
            body = ast.unparse(node)
            assert "logger.info" in body or "logger.warning" in body, (
                "delete_task writes no audit line"
            )
            # Both identities: acting_as alone cannot tell a user deleting
            # their own task from an admin impersonating them.
            assert "requested_by" in body and "acting_as" in body, (
                "the audit line must name both identities"
            )
            assert "request_cancel" in body, (
                "delete_task does not cancel a running task before removing "
                "its files from under the worker"
            )
            return
    raise AssertionError("_delete_task not found")


@pytest.mark.asyncio
async def test_recording_prompt_result_reads_the_file_not_a_missing_text_field(tmp_path):
    """The fix for vts-dp8d stopped the crash but returned EMPTY content.

    Production entries look like this — there is no `text` and no `result`:

        {"source": "user", "id": "<uuid>", "name": "Summary",
         "path": "<artifact-dir>/summary/results/<file>.md",
         "status": "completed"}

    So `entry.get("text") or entry.get("result") or ""` yields "" for every
    real recording. The tool answered 200 with nothing in it, which is worse
    than the ValidationError it replaced: a caller cannot tell an empty
    summary from a broken reader.
    """
    # Behaviour, not layout: feed the reader a real entry shape and check the
    # content comes back. Asserting where read_text lives would break the
    # moment it moved into a helper — which is exactly what happened.
    from vts.services.recording_artifacts import (
        RecordingArtifactMissing,
        read_recording_result,
    )

    root = tmp_path / "artifacts"
    root.mkdir()
    result = root / "summary.md"
    result.write_text("итог встречи", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("not yours", encoding="utf-8")

    class _Rec:
        artifact_dir = str(root)
        summary_path = None
        prompt_results = [
            {"source": "user", "id": "ok", "path": str(result)},
            # The path comes from the database and outlives the task that
            # wrote it: outside the recording it must be refused, not read.
            {"source": "user", "id": "out", "path": str(outside)},
            # A row can outlive its artifact.
            {"source": "user", "id": "gone", "path": str(root / "gone.md")},
        ]

    assert read_recording_result(_Rec(), "user", "ok") == "итог встречи"
    for ref in ("out", "gone"):
        with pytest.raises(RecordingArtifactMissing):
            read_recording_result(_Rec(), "user", ref)


# ---------------------------------------------------------------------------
# vts-z09b / vts-vp4u: the same tool, called through the front door.
#
# Three rounds of fixes to get_recording_prompt_result (vts-dp8d, vts-f0,
# vts-z09b) were each verified by READING — an AST check on the call site and a
# unit test on the `_read_result_file` helper, both above. Neither could see
# round three, and not by accident: that defect is in a VALUE (task_id=None),
# and a static check of kwarg NAMES cannot express it. No test in the tree
# invoked the tool itself (`grep -rn get_recording_prompt_result tests/` found
# only a name in a list and a docstring).
#
# So this one goes through the registered tool, over an in-process MCP client,
# on the state the tool exists for: a recording whose task has been deleted.
# It would have failed on all three rounds.

@pytest.mark.asyncio
async def test_calling_the_tool_on_a_detached_recording_returns_its_summary(
    monkeypatch, tmp_path,
):
    """A recording whose task is gone still has to hand over its summary.

    `source_task_id` is SET NULL, so a detached recording carries None — and
    PromptResult declared `task_id: uuid.UUID`, which rejects it. The tool's
    own docstring recommends itself for exactly this case ("they survive the
    deletion of the job that produced them"), so the recommendation led
    straight into a ValidationError.
    """
    from contextlib import asynccontextmanager

    from fastmcp import Client

    from tests.mcp.conftest import FakeRecording, FakeRepo, FakeUser
    from vts.core.config import Settings
    import vts.mcp.server as server_mod
    import vts.mcp.tools_registry.recordings as recordings_mod

    artifact_dir = tmp_path / "recording"
    (artifact_dir / "summary").mkdir(parents=True)
    result_file = artifact_dir / "summary" / "final.md"
    result_file.write_text("## Итог\n\nдоговорились о переносе", encoding="utf-8")

    user = FakeUser(id=str(uuid.uuid4()))
    repo = FakeRepo()
    recording = FakeRecording(
        id=uuid.uuid4(),
        user_id=uuid.UUID(user.id),
        # The whole point: the job that produced this is deleted.
        source_task_id=None,
        artifact_dir=str(artifact_dir),
        prompt_results=[
            {
                "source": "system",
                "id": "summary",
                "name": "Summary",
                "path": str(result_file),
                "status": "completed",
            }
        ],
    )
    repo.recordings[recording.id] = recording

    @asynccontextmanager
    async def _session_cm():
        yield object()  # never inspected — Repo is patched too

    async def _authenticate(_session):
        return user, Settings()

    # Patched on the recordings module, not on vts.mcp.server: that is where
    # these names resolve now that the tool bodies live in tools_registry.
    monkeypatch.setattr(recordings_mod, "mcp_authenticate", _authenticate)
    monkeypatch.setattr(recordings_mod, "get_db_session_factory", lambda: _session_cm)
    monkeypatch.setattr(recordings_mod, "Repo", lambda _session: repo)

    async with Client(server_mod.build_mcp_server()) as client:
        result = await client.call_tool(
            "get_recording_prompt_result", {"recording_id": str(recording.id)}
        )

    assert result.is_error is False, "the tool failed on the state it exists for"
    assert result.data.content == "## Итог\n\nдоговорились о переносе"
    assert result.data.source == "system"
    assert result.data.id == "summary"
    # Reference material, and absent by design here — not a reason to refuse.
    assert result.data.task_id is None
