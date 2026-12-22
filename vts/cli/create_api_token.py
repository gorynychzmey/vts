"""Create (or rotate) an API token for a user who never signs in (vts-x3cs).

    python -m vts.cli.create_api_token --user robot@example.com --name live-check
    python -m vts.cli.create_api_token --user robot@example.com --name live-check --rotate

A token is normally made in the web app by its owner. An account that exists
only for a script has nobody to sign in with it. The user is created when
missing. The token goes to stdout, once, and nothing else does; messages go to
stderr. `--rotate` revokes the user's active tokens of the same name in the
same transaction. Refused, with exit code 2: an address the allow-list does
not admit (its token would not work), an administrator (a token carries every
right of its owner), and a name already in use without --rotate.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from vts.core.config import Settings, get_settings
from vts.db.repo import Repo
from vts.mcp.allowlist import is_email_allowed
from vts.services.api_tokens import generate_token, hash_token, token_prefix

_NAME_MAX = 255  # the column, and what the web app allows


class Refused(Exception):
    """The operator has to change something; the message says what."""


async def issue_token(
    session: AsyncSession, settings: Settings | Any, *, user: str, name: str, rotate: bool,
) -> tuple[str, int]:
    """The raw token and how many older ones it replaced. The caller commits."""
    # Stored usernames are lower-cased addresses (vts.services.auth).
    username, name = user.strip().lower(), name.strip()
    if not username:
        raise Refused("--user is empty")
    if not name or len(name) > _NAME_MAX:
        raise Refused(f"--name must be 1 to {_NAME_MAX} characters")
    if settings.oauth_enabled and not is_email_allowed(
        username,
        allowed_emails=settings.oauth_allowed_emails,
        allowed_domains=settings.oauth_allowed_domains,
    ):
        raise Refused(
            f"{username} is not admitted by oauth_allowed_emails or oauth_allowed_domains; "
            "a token for it would be refused on every request"
        )
    if settings.is_admin(username):
        raise Refused(f"{username} is an administrator; make a token for a separate user")

    repo = Repo(session)
    owner = await repo.get_or_create_user(username)
    same_name = [t for t in await repo.list_api_tokens(owner.id) if t.name == name]
    if same_name and not rotate:
        raise Refused(f"{username} already has a token named {name!r}; pass --rotate to replace it")
    for old in same_name:
        await repo.revoke_api_token(owner.id, old.id)
    raw = generate_token()
    await repo.create_api_token(owner.id, name, hash_token(raw), token_prefix(raw))
    return raw, len(same_name)


async def _run(args: argparse.Namespace) -> tuple[str, int]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            issued = await issue_token(
                session, settings, user=args.user, name=args.name, rotate=args.rotate,
            )
            await session.commit()
            return issued
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m vts.cli.create_api_token",
        description="Create or rotate an API token for a user who never signs in. "
        "The token is printed to stdout once.",
    )
    parser.add_argument("--user", required=True, help="address of the user; created when missing")
    parser.add_argument("--name", required=True, help="name of the token, as the web app lists it")
    parser.add_argument("--rotate", action="store_true",
                        help="revoke the user's active tokens of this name")
    args = parser.parse_args(argv)
    try:
        raw, replaced = asyncio.run(_run(args))
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    if replaced:
        print(f"revoked {replaced} older token(s) named {args.name.strip()!r}", file=sys.stderr)
    print(raw)
    return 0


if __name__ == "__main__":
    sys.exit(main())
