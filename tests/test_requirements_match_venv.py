"""The running interpreter must agree with the locked versions (vts-7to).

A local venv that has drifted from the pins makes local runs lie. That is not
hypothetical: tests passed locally on cryptography 48.0.0 while requirements.txt
pinned 46.0.7, so the HIGH-severity GHSA-537c-gmf6-5ccf in the *pinned* version
was invisible to anyone running the suite. CI caught it only in a separate
workflow that the release path never triggered, and it shipped three times.

This checks the environment actually in use, so a stale venv is reported as a
test failure naming the package rather than as mysteriously-passing tests. It
runs inside the image as well (build.sh).

requirements.txt is compiled from requirements.in, and a lock that is out of
step with it lets pip choose a version by itself again (vts-12zk). That is
checked from the metadata of the installed packages, without the network.
"""
from __future__ import annotations

from importlib.metadata import PackageNotFoundError, requires, version
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
INSTALL = "Run: pip install -r requirements-dev.txt"

# The platform the lock is compiled for: that of CI and of the image.
LOCK_PLATFORM = {
    "os_name": "posix",
    "sys_platform": "linux",
    "platform_system": "Linux",
    "platform_machine": "x86_64",
}


def _read(filename: str) -> list[Requirement]:
    lines = (ROOT / filename).read_text(encoding="utf-8").splitlines()
    entries = (line.split("#", 1)[0].strip() for line in lines)
    return [Requirement(entry) for entry in entries if entry and not entry.startswith("-")]


def _pins(filename: str) -> dict[str, str]:
    pins: dict[str, str] = {}
    for req in _read(filename):
        specs = list(req.specifier)
        assert len(specs) == 1 and specs[0].operator == "==" and "*" not in specs[0].version, (
            f"{filename}: '{req}' is not an exact version"
        )
        name = canonicalize_name(req.name)
        assert name not in pins, f"{filename}: {name} is listed twice"
        pins[name] = specs[0].version
    return pins


def _closure(roots: list[Requirement]) -> set[str]:
    """Names of everything `roots` need, by the installed packages' metadata."""
    seen: set[tuple[str, str]] = set()
    queue = [(canonicalize_name(r.name), extra) for r in roots for extra in ("", *r.extras)]
    while queue:
        item = queue.pop()
        if item in seen:
            continue
        seen.add(item)
        name, extra = item
        for raw in requires(name) or []:
            req = Requirement(raw)
            if req.marker is None:
                wanted = not extra
            else:
                wanted = req.marker.evaluate({**LOCK_PLATFORM, "extra": extra})
            if wanted:
                queue += [(canonicalize_name(req.name), e) for e in ("", *req.extras)]
    return {name for name, _ in seen}


LOCK = _pins("requirements.txt")
DEV = _pins("requirements-dev.txt")


def test_requirements_file_actually_parses():
    """Guard the guard: a parser that silently matches nothing would make the
    drift check below vacuously green."""
    assert len(LOCK) > len(_read("requirements.in")) >= 20
    assert {"fastmcp", "starlette", "yt-dlp"} <= set(LOCK)


@pytest.mark.parametrize("name,pinned", [*LOCK.items(), *DEV.items()], ids=lambda v: str(v))
def test_installed_version_matches_the_pin(name: str, pinned: str):
    try:
        installed = version(name)
    except PackageNotFoundError:
        pytest.fail(f"{name}=={pinned} is locked but not installed in this environment. {INSTALL}")

    assert Version(installed) == Version(pinned), (
        f"{name}: the lock has {pinned}, but {installed} is installed.\n"
        f"Local results do not reflect the locked dependency — this is how a "
        f"vulnerable pinned version stayed invisible locally (vts-7to).\n{INSTALL}"
    )


@pytest.mark.parametrize("req", _read("requirements.in"), ids=str)
def test_the_lock_is_within_the_accepted_range(req: Requirement):
    locked = LOCK.get(canonicalize_name(req.name))
    assert locked is not None, f"{req.name} is in requirements.in but not in requirements.txt"
    assert req.specifier.contains(locked, prereleases=True), (
        f"requirements.in accepts '{req}', requirements.txt has {locked}. "
        f"Recompile it: CONTRIBUTING.md, 'Changing a dependency'"
    )


def test_the_lock_has_every_indirect_dependency_and_nothing_else():
    needed = _closure(_read("requirements.in"))
    assert needed == set(LOCK), (
        f"missing from requirements.txt: {sorted(needed - set(LOCK))}; "
        f"no longer needed: {sorted(set(LOCK) - needed)}. "
        f"Recompile it: CONTRIBUTING.md, 'Changing a dependency'"
    )


def test_the_test_tools_are_locked_too():
    assert _closure(_read("requirements-dev.txt")) - set(LOCK) == set(DEV), (
        "requirements-dev.txt must name the dependencies of the test tools too"
    )
