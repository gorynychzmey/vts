"""A personal API token on an OAuth-enabled server, over HTTP.

Every other API-token test runs the resolver directly or with OAuth off, where
nothing stands in front of it. With OAuth on, FastMCP's bearer middleware does:
it knew only OAuth tokens and answered 401 on /mcp to a valid `vts_` token,
while docs/AUTH.md said it is accepted.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from _db import ensure_pgvector, make_test_engine
from vts.services.api_tokens import generate_token, hash_token, token_prefix

BASE = "https://vts.example"
RPC = {"Accept": "application/json, text/event-stream"}
OAUTH_TOKEN = "an-oauth-access-token"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def oauth_server(monkeypatch, tmp_path):
    """The built app with OAuth on, its lifespan running, on the test database."""
    from vts.db.base import Base
    import vts.db.session as db_session
    import vts.services.auth as auth_mod
    from vts.core.config import get_settings

    for key, value in {
        "VTS_OAUTH_ENABLED": "true",
        "VTS_OAUTH_CLIENT_ID": "test.apps.googleusercontent.com",
        "VTS_OAUTH_CLIENT_SECRET": "super-secret-value",
        "VTS_PUBLIC_BASE_URL": BASE,
        "VTS_SESSION_SECRET": "s" * 48,
        "VTS_OAUTH_ALLOWED_EMAILS": "robot@example.com,person@example.com",
        "VTS_MCP_OAUTH_STATE_DIR": str(tmp_path / "oauth"),
        "VTS_REDIS_URL": "redis://127.0.0.1:1/0",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    auth_mod._token_last_touched.clear()

    engine = make_test_engine()
    await ensure_pgvector(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    # Every caller, the MCP tools and the FastAPI dependency alike, reads this
    # one module global when it opens a session.
    monkeypatch.setattr(db_session, "SessionLocal", factory)

    # The upstream login provider is not reachable from a test: its verdict on
    # one known token is stubbed, everything around it is real.
    from fastmcp.server.auth import AccessToken
    from fastmcp.server.auth.providers.google import GoogleProvider

    async def verify(self, token):
        if token != OAUTH_TOKEN:
            return None
        return AccessToken(
            token=token, client_id="c", scopes=list(self.required_scopes),
            claims={"email": "person@example.com", "email_verified": True},
        )

    monkeypatch.setattr(GoogleProvider, "verify_token", verify)

    from vts.api.main import create_app

    app = create_app()
    # The lifespan runs in a task of its own: it holds a cancel scope, which
    # must be left by the task that entered it, and a fixture's teardown is not.
    started, stop = asyncio.Event(), asyncio.Event()

    async def serve():
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    serving = asyncio.create_task(serve())
    try:
        await asyncio.wait({serving, asyncio.create_task(started.wait())},
                           return_when=asyncio.FIRST_COMPLETED)
        if serving.done():
            await serving
        async with AsyncClient(transport=ASGITransport(app=app), base_url=BASE) as http:
            yield http, factory, app
    finally:
        stop.set()
        await serving
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()
        get_settings.cache_clear()


async def _token(factory, email: str, *, revoked: bool = False) -> str:
    from vts.db.repo import Repo

    raw = generate_token()
    async with factory() as session:
        repo = Repo(session)
        user = await repo.get_or_create_user(email)
        row = await repo.create_api_token(user.id, "t", hash_token(raw), token_prefix(raw))
        if revoked:
            assert await repo.revoke_api_token(user.id, row.id)
        await session.commit()
    return raw


async def _initialize(http, headers):
    return await http.post("/mcp/", headers={**RPC, **headers}, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "t", "version": "1"}},
    })


async def _call_tool(app, token: str, name: str, args: dict):
    """A tool call the way a client makes it: through the HTTP transport."""
    import httpx
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    def http_client(headers=None, timeout=None, auth=None, **_):
        return httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url=BASE, headers=headers,
            timeout=timeout, auth=auth,
        )

    transport = StreamableHttpTransport(
        f"{BASE}/mcp/", headers=_bearer(token), httpx_client_factory=http_client,
    )
    async with Client(transport) as client:
        return (await client.call_tool(name, args)).structured_content


# ---------------------------------------------------------------- /mcp


async def test_mcp_tool_runs_as_the_owner_of_the_api_token(oauth_server):
    from vts.db.models import ApiToken
    from vts.db.repo import Repo

    http, factory, app = oauth_server
    token = await _token(factory, "robot@example.com")
    async with factory() as session:
        repo = Repo(session)
        for email in ("robot@example.com", "person@example.com"):
            user = await repo.get_or_create_user(email)
            await repo.create_prompt(user.id, f"prompt of {email}", "text")
        await session.commit()

    listed = await _call_tool(app, token, "list_prompts", {})
    names = {p["name"] for p in listed["result"]}
    assert "prompt of robot@example.com" in names
    assert "prompt of person@example.com" not in names

    async with factory() as session:
        row = await session.scalar(select(ApiToken).where(ApiToken.token_hash == hash_token(token)))
        assert row.last_used_at is not None


async def test_mcp_refuses_unknown_revoked_and_disallowed_api_tokens(oauth_server):
    http, factory, _app = oauth_server
    refused = {
        "unknown": generate_token(),
        "revoked": await _token(factory, "robot@example.com", revoked=True),
        # Same user, same moment, a live token: only the allow-list says no.
        "disallowed": await _token(factory, "former@example.com"),
        "not a token": "vts_",
    }
    for why, token in refused.items():
        response = await _initialize(http, _bearer(token))
        assert response.status_code == 401, why
        assert 'error="invalid_token"' in response.headers["www-authenticate"], why


async def test_mcp_checks_the_allow_list_again_on_every_request(oauth_server, monkeypatch):
    from vts.core.config import get_settings

    http, factory, _app = oauth_server
    token = await _token(factory, "robot@example.com")
    assert (await _initialize(http, _bearer(token))).status_code == 200
    monkeypatch.setenv("VTS_OAUTH_ALLOWED_EMAILS", "person@example.com")
    get_settings.cache_clear()
    assert (await _initialize(http, _bearer(token))).status_code == 401


async def test_mcp_still_accepts_an_oauth_token(oauth_server):
    _http, factory, app = oauth_server
    from vts.db.repo import Repo

    async with factory() as session:
        user = await Repo(session).get_or_create_user("person@example.com")
        await Repo(session).create_prompt(user.id, "hers", "text")
        await session.commit()
    listed = await _call_tool(app, OAUTH_TOKEN, "list_prompts", {})
    assert "hers" in {p["name"] for p in listed["result"]}


async def test_mcp_without_credentials_answers_the_same_challenge(oauth_server):
    http, _factory, _app = oauth_server
    response = await _initialize(http, {})
    assert response.status_code == 401
    # Taken from the server before API tokens were accepted here: this header
    # is what starts a client's OAuth flow.
    assert response.headers["www-authenticate"] == (
        'Bearer error="invalid_token", error_description="Authentication failed. The provided '
        "bearer token is invalid, expired, or no longer recognized by the server. To resolve: "
        "clear authentication tokens in your MCP client and reconnect. Your client should "
        'automatically re-register and obtain new tokens.", '
        f'resource_metadata="{BASE}/.well-known/oauth-protected-resource"'
    )


async def test_mcp_refuses_the_session_cookie(oauth_server):
    from vts.services import session_store

    http, factory, app = oauth_server
    cookie = await _session_cookie(factory, session_store)
    # The same cookie is a working login elsewhere, so the refusal is /mcp's.
    assert (await http.get("/api/me", headers=cookie)).json()["requested_by"] == "person@example.com"
    assert (await _initialize(http, cookie)).status_code == 401


async def _session_cookie(factory, session_store) -> dict[str, str]:
    import base64
    import json
    import time

    from itsdangerous import TimestampSigner

    from vts.db.repo import Repo

    async with factory() as session:
        await Repo(session).get_or_create_user("person@example.com")
        sid = await session_store.create(
            session, email="person@example.com", ttl_seconds=3600, issued_at=int(time.time()),
        )
        await session.commit()
    payload = base64.b64encode(json.dumps({"sid": sid}).encode())
    return {"Cookie": "vts_session=" + TimestampSigner("s" * 48).sign(payload).decode()}


def _routes(routes) -> list[tuple]:
    return sorted((r.path, tuple(sorted(getattr(r, "methods", None) or ()))) for r in routes)


async def test_the_oauth_routes_are_exactly_the_login_providers_own(oauth_server):
    from vts.core.config import get_settings
    from vts.mcp.server import build_mcp_app_with_wellknown
    from vts.services.auth_providers import build_mcp_auth_provider

    alone = build_mcp_auth_provider(get_settings(), None)
    alone.set_mcp_path("/")
    _app, routes = build_mcp_app_with_wellknown("/mcp")
    assert _routes(routes) == _routes(alone.get_routes(mcp_path="/mcp"))
    assert {"/authorize", "/token", "/register", "/mcp/auth/callback"} <= {r.path for r in routes}


async def test_a_failing_login_provider_is_not_reported_as_a_bad_token(oauth_server, monkeypatch):
    """A 401 makes an MCP client throw its login away and start over. An error
    inside the provider must stay an error, as it was."""
    from fastmcp.server.auth.providers.google import GoogleProvider

    async def broken(self, token):
        raise RuntimeError("storage unavailable")

    monkeypatch.setattr(GoogleProvider, "verify_token", broken)
    http, _factory, _app = oauth_server
    with pytest.raises(RuntimeError, match="storage unavailable"):
        await _initialize(http, _bearer(OAUTH_TOKEN))
