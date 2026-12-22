"""The web pages open for a personal API token when OAuth is on.

The page shell looked only at the session cookie, so a scripted browser that
authenticates with an API token was sent to the login page, although every API
call the page then makes accepts that token.
"""
from __future__ import annotations

import uuid

import pytest

from vts.services.api_tokens import generate_token, hash_token, token_prefix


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


@pytest.fixture
def oauth_on(monkeypatch):
    """Before the app is built: the session middleware is added at build time."""
    from vts.core.config import get_settings

    for key, value in {
        "VTS_OAUTH_ENABLED": "true",
        "VTS_OAUTH_ALLOWED_EMAILS": "robot@example.com",
        "VTS_OAUTH_CLIENT_ID": "test.apps.googleusercontent.com",
        "VTS_OAUTH_CLIENT_SECRET": "super-secret-value",
        "VTS_PUBLIC_BASE_URL": "https://vts.example",
        "VTS_SESSION_SECRET": "s" * 48,
        "VTS_MCP_ENABLED": "false",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


@pytest.mark.parametrize("path", ["/", f"/r/{uuid.UUID(int=7)}"])
async def test_the_page_opens_for_a_valid_api_token_only(oauth_on, authed_app, client, path):
    from sqlalchemy import select

    from vts.db.models import ApiToken

    _app, factory = authed_app

    async def get(token: str | None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return await client.get(path, headers=headers)

    valid = await _token(factory, "robot@example.com")
    opened = await get(valid)
    assert opened.status_code == 200
    assert 'id="task-form"' in opened.text
    async with factory() as session:
        row = await session.scalar(select(ApiToken).where(ApiToken.token_hash == hash_token(valid)))
        assert row.last_used_at is not None

    for why, token in {
        "no credentials": None,
        "unknown": generate_token(),
        "revoked": await _token(factory, "robot@example.com", revoked=True),
        "disallowed owner": await _token(factory, "former@example.com"),
        "not an API token": "something-else",
    }.items():
        refused = await get(token)
        assert refused.status_code == 302, why
        assert refused.headers["location"].startswith("/auth/login?next="), why
