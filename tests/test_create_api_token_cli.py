"""`python -m vts.cli.create_api_token`, on the real database."""
from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from vts.cli import create_api_token as cli
from vts.core.config import get_settings
from vts.db.models import ApiToken, User
from vts.services.api_tokens import hash_token

USER = "robot@example.com"


@pytest.fixture
def env(monkeypatch, authed_app):
    from _db import TEST_DATABASE_URL

    monkeypatch.setenv("VTS_DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("VTS_OAUTH_ENABLED", "true")
    monkeypatch.setenv("VTS_OAUTH_ALLOWED_EMAILS", USER + ",boss@example.com")
    monkeypatch.setenv("VTS_ADMIN_EMAILS", '["boss@example.com"]')
    get_settings.cache_clear()
    return authed_app[1]


async def _main(capsys, *args: str) -> tuple[int, str, str]:
    """main() starts a loop of its own, so it runs in a thread."""
    code = await asyncio.to_thread(cli.main, list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


async def _state(factory) -> tuple[set[str], list[ApiToken]]:
    async with factory() as session:
        users = set((await session.scalars(select(User.username))).all())
        return users, list((await session.scalars(select(ApiToken))).all())


async def test_prints_a_working_token_and_nothing_else(env, capsys):
    code, out, err = await _main(capsys, "--user", " Robot@Example.com ", "--name", "live-check")
    assert (code, err) == (0, "")
    token = out.removesuffix("\n")
    assert out.count("\n") == 1 and token.startswith("vts_")

    from vts.services.auth import check_api_token

    async with env() as session:
        owner = await check_api_token(token, session, get_settings())
    assert owner.username == USER


async def test_rotate_revokes_only_the_tokens_of_that_name(env, capsys):
    _, first, _ = await _main(capsys, "--user", USER, "--name", "live-check")
    _, other, _ = await _main(capsys, "--user", USER, "--name", "backup")

    code, out, err = await _main(capsys, "--user", USER, "--name", "live-check")
    assert (code, out) == (2, "")
    assert "--rotate" in err

    code, second, err = await _main(capsys, "--user", USER, "--name", "live-check", "--rotate")
    assert code == 0 and second.strip() not in err
    _users, tokens = await _state(env)
    active = {t.token_hash for t in tokens if t.revoked_at is None}
    assert active == {hash_token(second.strip()), hash_token(other.strip())}
    assert hash_token(first.strip()) not in active


@pytest.mark.parametrize("user, why", [
    ("stranger@example.org", "not admitted"),
    ("boss@example.com", "administrator"),
])
async def test_refuses_and_creates_nothing(env, capsys, user, why):
    code, out, err = await _main(capsys, "--user", user, "--name", "live-check")
    assert (code, out) == (2, "")
    assert why in err
    users, tokens = await _state(env)
    assert user not in users and tokens == []
