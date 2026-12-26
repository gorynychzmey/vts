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
    "list-rows",
    "upload",
    "task-form",
    "tags",
    "person-filter",
    "task-submit",
    "task-actions",
    "recording-actions",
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
    "share",
    "push",
    "header-menu",
    "share-target",
    "bootstrap",
    "delivery",
    "task-form-summary",
    "task-filters",
    "start",
    "record",
]

# Loaded by import from the record.js module, not by a tag of their own.
MODULE_IMPORTS = [
    "record/load", "record/task-state", "record/header", "record/media", "record/deeplink", "record/side",
    "record/tabs", "record/runs", "record/deliveries",
    "record/actions", "record/reprocess-dialog", "record/tools", "record/live", "record/notice",
]


def test_paths_follow_index_order() -> None:
    paths = frontend_script_paths()
    assert paths, "no app scripts found in index.html"
    assert all(p.is_file() for p in paths)
    assert [p.relative_to(STATIC).as_posix() for p in paths] == [
        f"js/{n}.js" for n in EXPECTED + MODULE_IMPORTS
    ]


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


def test_module_imports_are_cache_busted() -> None:
    """Every module a module imports gets a versioned URL from the import map.

    Static files are served as immutable, and an import specifier cannot carry
    the version (only index.html is rendered with it), so without the map a
    deploy would keep serving last release's record/*.js to every browser.
    """
    import json
    import re

    html = re.sub(r"<!--.*?-->", "", (STATIC / "index.html").read_text(encoding="utf-8"), flags=re.S)
    maps = re.findall(r'<script type="importmap">(.*?)</script>', html, flags=re.S)
    assert len(maps) == 1, "index.html needs exactly one import map"
    imports = json.loads(maps[0])["imports"]
    tagged = set(re.findall(r'<script\b[^>]*\bsrc="/static/([^"?]+)', html))
    imported = [
        p.relative_to(STATIC).as_posix()
        for p in frontend_script_paths()
        if p.relative_to(STATIC).as_posix() not in tagged
    ]
    assert imported, "no module imports found; has record.js stopped importing?"
    assert imports == {f"/static/{rel}": f"/static/{rel}?v=__VTS_VERSION__" for rel in imported}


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
    """A file in js/ that index.html does not load is dead code or a forgotten tag.

    Recursive: the recording page is an ES module whose imports live in a
    subdirectory, so a flat glob would not see a forgotten file there.
    """
    js = STATIC / "js"
    on_disk = sorted(p.relative_to(js).as_posix() for p in js.rglob("*.js"))
    loaded = sorted(p.relative_to(js).as_posix() for p in frontend_script_paths())
    assert on_disk == loaded


def test_module_imports_are_followed(tmp_path) -> None:
    """A module's static relative imports are app code too, loaded after it.

    The browser fetches what a `type="module"` script imports; a reader that
    only followed `<script>` tags would skip every imported file. Each file is
    listed once, right after the first importer that reaches it.
    """
    js = tmp_path / "js"
    (js / "record").mkdir(parents=True)
    (js / "core.js").write_text("// classic\n", encoding="utf-8")
    (js / "record.js").write_text(
        'import { a } from "./record/dep.js";\n'
        "import './record/side.js';\n"
        'import { b } from "./record/dep.js";\n'
        'import x from "https://example.invalid/x.js";\n'
        '// import "./record/commented.js";\n'
        "export const c = a + b;\n",
        encoding="utf-8",
    )
    (js / "record" / "dep.js").write_text(
        'import "./leaf.js";\nexport { z } from "../shared.js";\nexport const a = 1, b = 2;\n',
        encoding="utf-8",
    )
    (js / "record" / "leaf.js").write_text("export {};\n", encoding="utf-8")
    (js / "record" / "side.js").write_text("export {};\n", encoding="utf-8")
    (js / "shared.js").write_text("export const z = 0;\n", encoding="utf-8")
    html = (
        '<script src="/static/js/core.js?v=1"></script>\n'
        '<script type="module" src="/static/js/record.js?v=1"></script>\n'
    )
    paths = frontend_script_paths(html, static=tmp_path)
    assert [p.relative_to(tmp_path).as_posix() for p in paths] == [
        "js/core.js",
        "js/record.js",
        "js/record/dep.js",
        "js/record/leaf.js",
        "js/shared.js",
        "js/record/side.js",
    ]


def test_missing_module_import_is_an_error(tmp_path) -> None:
    """An import of a file that does not exist fails loudly, like a missing tag."""
    import pytest

    js = tmp_path / "js"
    js.mkdir()
    (js / "record.js").write_text('import "./gone.js";\n', encoding="utf-8")
    with pytest.raises(RuntimeError, match="gone.js"):
        frontend_script_paths('<script type="module" src="/static/js/record.js"></script>', static=tmp_path)
