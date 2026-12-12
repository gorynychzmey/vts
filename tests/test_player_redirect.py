"""Old player links open the recording page (vts-0ze3).

`/player/{id}` was the server-rendered player. The recording page at `/r/{id}`
replaced it and resolves the same ids (a task id first, then a recording id),
so the old address only has to send the browser there, query and all: a
citation's `?t=` still lands on its sentence, and `as_user` keeps an admin
acting as the same user. The fragment (`#t=`) never reaches the server; the
browser carries it across the redirect by itself.

The redirect looks nothing up. The page resolves the id and shows "not found"
for an unknown one, so a second, server-side lookup would only be a second
place to disagree.
"""
from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from tests.test_index_redirect import app_with_oauth  # noqa: F401  (fixture)


@pytest.mark.asyncio
async def test_player_redirects_to_record_page_keeping_query(client):
    item = uuid.uuid4()
    r = await client.get(f"/player/{item}?t=12.5&as_user=a%40b.c", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == f"/r/{item}?t=12.5&as_user=a%40b.c"


@pytest.mark.asyncio
async def test_player_redirect_without_a_query_adds_none(client):
    item = uuid.uuid4()
    r = await client.get(f"/player/{item}", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == f"/r/{item}"


@pytest.mark.asyncio
async def test_player_redirect_needs_no_task(client):
    # A random id names no task and no recording; the page says so itself.
    item = uuid.uuid4()
    r = await client.get(f"/player/{item}?t=3", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == f"/r/{item}?t=3"


@pytest.mark.asyncio
async def test_player_redirect_works_without_a_session(app_with_oauth):  # noqa: F811
    # A logged-out old link reaches /r/{id}, whose login redirect keeps the
    # whole address, instead of ending on a 401.
    item = uuid.uuid4()
    transport = ASGITransport(app=app_with_oauth)
    async with AsyncClient(transport=transport, base_url="https://vts.test") as c:
        r = await c.get(f"/player/{item}?t=5", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == f"/r/{item}?t=5"


def test_search_tool_links_the_record_page():
    from vts.mcp.tools_registry.search import hit_links

    links = hit_links(
        recording_id="11111111-1111-1111-1111-111111111111",
        start_sec=754.0,
        base_url="https://vts.example",
    )
    assert links["player_url"] == (
        "https://vts.example/r/11111111-1111-1111-1111-111111111111?t=754"
    )
