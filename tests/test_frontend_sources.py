"""The frontend's own scripts, found the way the browser finds them (vts-r07q).

Tests and scripts that read the frontend source used to open `app.js` by
path. Once the file is split, a reader left on the old path would read
nothing, or one fragment, and pass vacuously. The helper follows the
`<script>` tags of index.html instead, so it sees exactly what the page loads.
"""

from __future__ import annotations

from vts.frontend_sources import STATIC, frontend_js_source, frontend_script_paths


def test_paths_follow_index_order() -> None:
    paths = frontend_script_paths()
    assert paths, "no app scripts found in index.html"
    assert all(p.is_file() for p in paths)
    assert [p.relative_to(STATIC).as_posix() for p in paths] == ["app.js"]


def test_source_contains_known_functions() -> None:
    src = frontend_js_source()
    assert "async function refreshAll" in src
    assert "async function applyPendingSharedFileIfAny" in src
