"""A trial build must not write to a registry (vts-12zk).

build.sh runs here against stand-ins for docker and podman that only record how
they were called.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

IMAGE = "registry.example.invalid/vts:1.2.3"
LATEST = "registry.example.invalid/vts:latest"


def _calls(tmp_path: Path, engine: str, **env: str) -> list[list[str]]:
    log = tmp_path / "calls"
    for name in ("docker", "podman"):
        fake = tmp_path / name
        fake.write_text(f'#!/bin/sh\n(printf "%s\\037" "$@"; echo) >> "{log}"\n', encoding="utf-8")
        fake.chmod(0o755)
    subprocess.run(
        ["bash", "build.sh"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CONTAINER_ENGINE": engine,
            "IMAGE_REPO": "registry.example.invalid/vts",
            "VERSION_OVERRIDE": "1.2.3",
            **env,
        },
    )
    # Not splitlines(): an argument may contain line breaks.
    return [call.split("\x1f") for call in log.read_text().split("\x1f\n") if call]


@pytest.mark.parametrize("engine", ["docker", "podman"])
def test_a_trial_build_is_tested_but_writes_nothing(tmp_path: Path, engine: str):
    calls = _calls(tmp_path, engine, PUSH_IMAGES="false")
    assert any("pytest -q tests" in arg for call in calls for arg in call)
    assert [c for c in calls if "push" in c or "--push" in c or "--cache-to" in c or LATEST in c] == []


@pytest.mark.parametrize("engine", ["docker", "podman"])
def test_a_release_build_pushes_both_tags_after_the_tests(tmp_path: Path, engine: str):
    calls = _calls(tmp_path, engine)
    pushes = [i for i, c in enumerate(calls) if c[0] == "push"]
    tests = next(i for i, c in enumerate(calls) if any("pytest -q tests" in arg for arg in c))
    assert [calls[i] for i in pushes] == [["push", IMAGE], ["push", LATEST]]
    assert tests < min(pushes)
    assert any("--cache-to" in c for c in calls) is (engine == "docker")


def test_the_trial_workflow_has_nothing_to_publish_with():
    path = ROOT / ".github" / "workflows" / "trial-image-build.yml"
    text = path.read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert workflow["permissions"] == {"contents": "read"}
    assert all("permissions" not in job for job in workflow["jobs"].values())
    assert "secrets." not in text and "github.token" not in text
    # YAML 1.1 reads the key `on` as true.
    assert set(workflow[True]) == {"push", "workflow_dispatch"}
    # A renamed file would silently stop starting the trial.
    paths = workflow[True]["push"]["paths"]
    assert paths == [
        "vts/__init__.py",
        "docker/vts.Dockerfile",
        ".dockerignore",
        "build.sh",
        "requirements.txt",
        "requirements-dev.txt",
    ]
    assert [p for p in paths if not (ROOT / p).is_file()] == []
    steps = workflow["jobs"]["build"]["steps"]
    assert steps[-1]["env"]["PUSH_IMAGES"] == "false"
