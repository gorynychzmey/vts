"""The frontend's own scripts, found the way the browser finds them (vts-r07q).

Tests and scripts that read the frontend source used to open `app.js` by
path. Once the file is split, a reader left on the old path would read
nothing, or one fragment, and pass vacuously. The helper follows the
`<script>` tags of index.html instead, so it sees exactly what the page loads.
"""

from __future__ import annotations

from vts.frontend_sources import STATIC, frontend_js_source, frontend_script_paths


# The load order of the split app (vts-r07q). start.js calls bootstrap() and
# must stay last; everything else keeps the order it had inside app.js.
EXPECTED = [
    "core",
    "task-tabs",
    "task-runtime",
    "task-cards",
    "upload",
    "task-form",
    "tags",
    "task-submit",
    "task-actions",
    "live-updates",
    "session",
    "menus-focus",
    "file-staging",
    "tokens",
    "prompts-manager",
    "speaker-registry",
    "person-picker",
    "voice-resolution",
    "presets-manager",
    "library",
    "recording-about",
    "share",
    "restart-final",
    "push",
    "header-menu",
    "share-target",
    "bootstrap",
    "delivery",
    "task-filters",
    "start",
]


def test_paths_follow_index_order() -> None:
    paths = frontend_script_paths()
    assert paths, "no app scripts found in index.html"
    assert all(p.is_file() for p in paths)
    assert [p.relative_to(STATIC).as_posix() for p in paths] == [f"js/{n}.js" for n in EXPECTED]


def test_source_contains_known_functions() -> None:
    src = frontend_js_source()
    assert "async function refreshAll" in src
    assert "async function applyPendingSharedFileIfAny" in src


def test_app_script_tags_are_cache_busted() -> None:
    """Every app script carries ?v=__VTS_VERSION__, or a deploy serves stale code."""
    import re

    html = (STATIC / "index.html").read_text(encoding="utf-8")
    tags = re.findall(r'<script src="(/static/js/[^"]+)"', html)
    assert len(tags) == len(EXPECTED)
    assert all(t.endswith("?v=__VTS_VERSION__") for t in tags), tags
