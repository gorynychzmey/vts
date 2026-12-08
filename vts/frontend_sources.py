"""Where the web frontend's own JavaScript lives, in the order the page loads it.

Used by tests and dev scripts that inspect the frontend source (i18n key
checks, the UI inventory generator). It reads the `<script>` tags of
index.html rather than a fixed file name: the app's code is split into
several classic scripts (vts-r07q), and a reader pinned to one path would
silently inspect a fragment. Not used at runtime.
"""

from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent / "static"

# Loaded by index.html but not the app's own code: a shared helper, the
# WebMCP bridge and the locale dictionaries have their own checks.
_NOT_APP = {"status-predicates.js", "webmcp.js"}

_SCRIPT_SRC = re.compile(r'<script\s+src="/static/([^"?]+)(?:\?[^"]*)?"\s*>\s*</script>')


def frontend_script_paths() -> list[Path]:
    """The app's scripts under vts/static, in index.html load order."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    paths: list[Path] = []
    for rel in _SCRIPT_SRC.findall(html):
        if rel in _NOT_APP or rel.startswith("i18n/"):
            continue
        path = STATIC / rel
        if not path.is_file():
            raise RuntimeError(f"index.html loads /static/{rel}, which does not exist")
        paths.append(path)
    if not paths:
        raise RuntimeError("index.html loads no app scripts — has the script tag format changed?")
    return paths


def frontend_js_source() -> str:
    """The app's JavaScript, every script joined in load order."""
    return "\n".join(p.read_text(encoding="utf-8") for p in frontend_script_paths())
