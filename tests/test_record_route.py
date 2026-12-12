from __future__ import annotations

import urllib.parse
import uuid

from httpx import ASGITransport, AsyncClient

from tests.test_index_redirect import app_with_oauth  # noqa: F401  (fixture)
from vts import __version__


async def test_record_route_serves_index() -> None:
    from vts.api.main import create_app

    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get(f"/r/{uuid.uuid4()}")
    assert r.status_code == 200
    assert f"/static/js/core.js?v={__version__}" in r.text
    assert "no-store" in r.headers["cache-control"]


async def test_record_route_redirects_to_login_with_query(app_with_oauth) -> None:  # noqa: F811
    rid = uuid.uuid4()
    transport = ASGITransport(app=app_with_oauth)
    async with AsyncClient(transport=transport, base_url="https://vts.test") as client:
        r = await client.get(f"/r/{rid}?t=12&from=library", follow_redirects=False)
    assert r.status_code == 302
    assert urllib.parse.unquote(r.headers["location"]) == (
        f"/auth/login?next=/r/{rid}?t=12&from=library"
    )


def test_safe_next_keeps_record_query() -> None:
    from vts.api.auth_routes import _safe_next

    value = f"/r/{uuid.uuid4()}?t=12&as_user=a@b.c"
    assert _safe_next(value) == value
