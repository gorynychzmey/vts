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
    tags = re.findall(r'<script\b[^>]*\bsrc="(/static/js/[^"]+)"', re.sub(r"<!--.*?-->", "", html, flags=re.S))
    assert len(tags) == len(EXPECTED)
    assert all(t.endswith("?v=__VTS_VERSION__") for t in tags), tags


def test_any_script_tag_form_is_seen() -> None:
    """A tag with other attributes (type="module", defer) is still app code.

    The first matcher wanted exactly `<script src="/static/...">`, so the
    planned record.js module would have been skipped and every reader would
    have passed without looking at it. A commented-out tag is not loaded and
    must not count.
    """
    html = (
        '<script src="/static/status-predicates.js?v=1"></script>\n'
        '<script src="/static/js/core.js?v=1"></script>\n'
        '<!-- <script src="/static/js/old.js"></script> -->\n'
        '<script type="module" src="/static/js/start.js?v=1"></script>\n'
        '<script defer src="/static/js/share.js"></script>\n'
        '<script src="/static/webmcp.js?v=1"></script>\n'
    )
    paths = frontend_script_paths(html)
    assert [p.relative_to(STATIC).as_posix() for p in paths] == [
        "js/core.js", "js/start.js", "js/share.js",
    ]


def test_every_app_file_is_loaded() -> None:
    """A file in js/ that index.html does not load is dead code or a forgotten tag."""
    on_disk = sorted(p.name for p in (STATIC / "js").glob("*.js"))
    loaded = sorted(p.name for p in frontend_script_paths())
    assert on_disk == loaded
