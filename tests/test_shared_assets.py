"""The player core and the markdown renderer live once, under vts/static/shared/.

The SPA loads them as classic scripts and the MCP views inline the same
files, so there is a single source.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from vts.mcp.ui import player_view_html, summary_view_html

_ROOT = Path(__file__).resolve().parent.parent / "vts"
_SHARED = _ROOT / "static" / "shared"


def test_shared_assets_live_in_static_only():
    assert (_SHARED / "player_core.js").is_file()
    assert (_SHARED / "markdown.js").is_file()
    # The server-rendered player and its template copies are gone (vts-0ze3).
    assert not (_ROOT / "api" / "_templates").exists()
    assert not (_ROOT / "mcp" / "ui" / "markdown.js").exists()


def test_mcp_views_inline_the_shared_files():
    assert "var VtsPlayerCore" in player_view_html()
    assert "var VtsMarkdown" in summary_view_html()


def test_index_loads_shared_files_before_app_scripts():
    html = (_ROOT / "static" / "index.html").read_text(encoding="utf-8")
    first_app = html.index("/static/js/core.js")
    for name in ("player_core.js", "markdown.js"):
        tag = f'<script src="/static/shared/{name}?v=__VTS_VERSION__"></script>'
        assert html.count(tag) == 1, name
        assert html.index(tag) < first_app, name


@pytest.mark.asyncio
async def test_shared_files_are_served(client):
    r = await client.get("/static/shared/player_core.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
