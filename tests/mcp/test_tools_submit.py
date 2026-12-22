from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException

from tests.mcp.conftest import FakeBus, FakeRepo, FakeUser
from vts.mcp.tools import submit_video


async def test_submit_video_creates_task_notifies_and_publishes(tmp_path: Path) -> None:
    user_id = uuid.uuid4()
    user = FakeUser(id=str(user_id), username="alice")
    repo = FakeRepo()
    bus = FakeBus()

    result = await submit_video(
        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        user=user,
        repo=repo,
        bus=bus,
        artifacts_root=tmp_path,
    )

    assert result.status == "queued"
    assert result.task_id in repo.tasks
    assert repo.tasks[result.task_id].source_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert bus.queued_notifications == 1
    # Exactly one task_status=queued event published, for this task and user
    assert len(bus.published) == 1
    evt = bus.published[0]
    assert evt["event"] == "task_status"
    assert evt["data"] == {
        "status": "queued", "recording_id": str(repo.tasks[result.task_id].recording_id),
    }
    assert repo.tasks[result.task_id].recording_id is not None
    assert evt["user_id"] == str(user_id)
    assert evt["task_id"] == str(result.task_id)
    # artifact_dir was created on disk
    assert Path(repo.tasks[result.task_id].artifact_dir).is_dir()


async def test_submit_video_strips_whitespace(tmp_path: Path) -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    bus = FakeBus()
    result = await submit_video(
        url="  https://example.com/abc  ",
        user=user,
        repo=repo,
        bus=bus,
        artifacts_root=tmp_path,
    )
    assert repo.tasks[result.task_id].source_url == "https://example.com/abc"


async def test_submit_video_rejects_blank_url(tmp_path: Path) -> None:
    from fastapi import HTTPException

    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    bus = FakeBus()
    with pytest.raises(HTTPException) as exc:
        await submit_video(
            url="   ",
            user=user,
            repo=repo,
            bus=bus,
            artifacts_root=tmp_path,
        )
    assert exc.value.status_code == 422


async def test_submit_video_defaults_match_web_pipeline(tmp_path: Path) -> None:
    """vts-08l: with no params besides url, MCP must produce the same
    task.options as web does on a bare /api/tasks POST — full pipeline."""
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    bus = FakeBus()
    result = await submit_video(
        url="https://example.com/abc",
        user=user,
        repo=repo,
        bus=bus,
        artifacts_root=tmp_path,
    )
    opts = repo.tasks[result.task_id].options
    assert opts == {
        "language": None,
        "audio_only": False,
        "transcript": True,
        "diarize": False,
        "speaker_no_manual_stop": False,
        "prompts": [{"source": "system", "id": "summary"}],
        "delivery": [],
    }
    assert "summary" not in opts
    assert repo.last_options == opts


async def test_submit_video_passes_through_explicit_options(tmp_path: Path) -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    bus = FakeBus()
    result = await submit_video(
        url="https://example.com/abc",
        user=user,
        repo=repo,
        bus=bus,
        artifacts_root=tmp_path,
        language="en",
        audio_only=True,
        transcript=True,
        prompts=[],
    )
    opts = repo.tasks[result.task_id].options
    assert opts == {
        "language": "en",
        "audio_only": True,
        "transcript": True,
        "diarize": False,
        "speaker_no_manual_stop": False,
        "prompts": [],
        "delivery": [],
    }
    assert "summary" not in opts


async def test_submit_video_diarize_true_reaches_options(tmp_path: Path) -> None:
    """submit_video(diarize=True) must put diarize: True into the options
    dict handed to create_task — this is the exact wiring Finding 1 was
    missing (submit_video had no diarize param at all)."""
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    bus = FakeBus()
    await submit_video(
        url="https://example.com/abc",
        user=user,
        repo=repo,
        bus=bus,
        artifacts_root=tmp_path,
        diarize=True,
    )
    assert repo.last_options["diarize"] is True


async def test_submit_video_diarize_defaults_false(tmp_path: Path) -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    bus = FakeBus()
    await submit_video(
        url="https://example.com/abc",
        user=user,
        repo=repo,
        bus=bus,
        artifacts_root=tmp_path,
    )
    assert repo.last_options["diarize"] is False


async def test_submit_video_rejects_diarize_without_transcript(tmp_path: Path) -> None:
    """Mirrors TaskCreateRequest.validate_stage_dependencies in web: diarize
    needs a transcript to attribute speakers to."""
    from fastapi import HTTPException

    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    bus = FakeBus()
    with pytest.raises(HTTPException) as exc:
        await submit_video(
            url="https://example.com/abc",
            user=user,
            repo=repo,
            bus=bus,
            artifacts_root=tmp_path,
            transcript=False,
            diarize=True,
            prompts=[],
        )
    assert exc.value.status_code == 422
    assert "transcript" in exc.value.detail.lower()


async def test_submit_video_rejects_prompts_without_transcript(tmp_path: Path) -> None:
    """Mirrors TaskCreateRequest.validate_stage_dependencies in web."""
    from fastapi import HTTPException

    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    bus = FakeBus()
    with pytest.raises(HTTPException) as exc:
        await submit_video(
            url="https://example.com/abc",
            user=user,
            repo=repo,
            bus=bus,
            artifacts_root=tmp_path,
            transcript=False,
            prompts=[{"source": "system", "id": "summary"}],
        )
    assert exc.value.status_code == 422
    assert "transcript" in exc.value.detail.lower()


async def test_submit_video_rejects_bad_prompt_ref(tmp_path: Path) -> None:
    from fastapi import HTTPException

    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    bus = FakeBus()
    with pytest.raises(HTTPException) as exc:
        await submit_video(
            url="https://example.com/abc",
            user=user,
            repo=repo,
            bus=bus,
            artifacts_root=tmp_path,
            prompts=[{"source": "bogus", "id": "x"}],
        )
    assert exc.value.status_code == 422


async def test_submit_video_dont_stop_for_review_reaches_options(tmp_path: Path) -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    await submit_video(
        url="https://example.com/abc", user=user, repo=repo, bus=FakeBus(),
        artifacts_root=tmp_path, diarize=True, speaker_no_manual_stop=True,
    )
    assert repo.last_options["speaker_no_manual_stop"] is True


async def test_submit_video_rejects_dont_stop_for_review_without_diarize(tmp_path: Path) -> None:
    user = FakeUser(id=str(uuid.uuid4()), username="alice")
    repo = FakeRepo()
    with pytest.raises(HTTPException) as refused:
        await submit_video(
            url="https://example.com/abc", user=user, repo=repo, bus=FakeBus(),
            artifacts_root=tmp_path, speaker_no_manual_stop=True,
        )
    assert (refused.value.status_code, refused.value.detail) == (
        422, "speaker_no_manual_stop requires diarize",
    )
    assert repo.tasks == {}


async def test_the_registered_tool_takes_dont_stop_for_review() -> None:
    from vts.mcp.server import build_mcp_server

    tool = await build_mcp_server().get_tool("submit_video")
    assert tool.parameters["properties"]["speaker_no_manual_stop"]["type"] == "boolean"
