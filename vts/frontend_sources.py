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

# Loaded by index.html but not the app's own code: a shared helper and the
# WebMCP bridge have their own checks. (Locale dictionaries are fetched at run
# time, not tagged.)
_NOT_APP = {
    "status-predicates.js",
    "webmcp.js",
    "shared/player_core.js",
    "shared/markdown.js",
}

# Any <script> tag with a /static/ src, whatever other attributes it carries
# (type="module", defer): matching only the bare `<script src=...>` form would
# skip such a file silently and let every reader pass without looking at it.
_SCRIPT_TAG = re.compile(r"<script\b[^>]*>", re.I)
_SRC_ATTR = re.compile(r'\bsrc="/static/([^"?]+)(?:\?[^"]*)?"', re.I)
_COMMENT = re.compile(r"<!--.*?-->", re.S)


def frontend_script_paths(html: str | None = None) -> list[Path]:
    """The app's scripts under vts/static, in index.html load order.

    `html` overrides index.html (for tests). Commented-out tags are not loaded
    by the browser and are ignored here too.
    """
    if html is None:
        html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = _COMMENT.sub("", html)
    paths: list[Path] = []
    for tag in _SCRIPT_TAG.findall(html):
        src = _SRC_ATTR.search(tag)
        if not src:
            continue  # an inline <script>
        rel = src.group(1)
        if rel in _NOT_APP:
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
