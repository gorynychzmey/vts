"""Weekly version updates are for yt-dlp alone, security updates for everything."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]

ALL_VERSION_UPDATES = {
    "version-update:semver-major",
    "version-update:semver-minor",
    "version-update:semver-patch",
}


def _pip_entry() -> dict:
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    [entry] = config["updates"]
    return entry


def _pinned() -> set[str]:
    names: set[str] = set()
    for file in ("requirements.txt", "requirements-dev.txt"):
        text = (ROOT / file).read_text(encoding="utf-8")
        names |= {name.lower() for name in re.findall(r"^([A-Za-z0-9._-]+)(?:\[[^\]]*\])?==", text, re.M)}
    return names


def test_only_yt_dlp_gets_weekly_updates():
    patterns = [rule["dependency-name"] for rule in _pip_entry()["ignore"]]
    pinned = _pinned()
    assert "yt-dlp" in pinned and len(pinned) > 50
    followed = {name for name in pinned if not any(fnmatchcase(name, p) for p in patterns)}
    assert followed == {"yt-dlp"}


def test_no_rule_stops_security_updates():
    entry = _pip_entry()
    # An allow list filters security updates as well.
    assert "allow" not in entry
    for rule in entry["ignore"]:
        # So do ignored versions, and a rule without update types.
        assert set(rule) == {"dependency-name", "update-types"}
        assert set(rule["update-types"]) == ALL_VERSION_UPDATES
