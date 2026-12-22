from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, HTTPException, status
from fastmcp.server.dependencies import get_access_token
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from vts.core.config import Settings, get_settings
from vts.db.models import User
from vts.db.repo import Repo
from vts.db.session import get_db_session


@dataclass(frozen=True)
class AuthenticatedUser:
    id: str
    username: str
    requested_by: str
    is_admin: bool
    acting_as: str


def _is_mcp_path(request: Request, settings: Settings) -> bool:
    """True if the request targets the MCP sub-app or one of its OAuth
    discovery routes mounted at host root by FastMCP.

    vts-rxy: cookie auth must not pass on these paths — only Bearer.
    """
    try:
        path = request.url.path or ""
    except (KeyError, AttributeError):
        # Test fixtures sometimes build minimal ASGI scopes without 'path'.
        # Failing safe = not-MCP = cookie auth continues to work as before.
        return False
    mcp_path = (settings.mcp_path or "/mcp").rstrip("/")
    if mcp_path and (path == mcp_path or path.startswith(mcp_path + "/")):
        return True
    # FastMCP publishes its OAuth metadata + /authorize, /token, /register,
    # /consent at host root (RFC 8414). These are read by MCP clients
    # before they have a token — they MUST NOT be classified as MCP-protected
    # for auth purposes, because the discovery itself is unauthenticated.
    # We therefore intentionally do NOT block them here; only mcp_path
    # (the JSON-RPC transport) is gated.
    return False


async def resolve_user_from_request(
    request: Request,
    session: AsyncSession,
    settings: Settings,
) -> AuthenticatedUser:
    """Single auth entrypoint. Branches:

    1. Authorization: Bearer vts_<...>  → personal API token (any oauth mode).
    2. oauth_enabled=False → trust X-Forwarded-User (dev only, no proxy check).
    3. oauth_enabled=True + Authorization: Bearer → FastMCP access token claims.
    4. oauth_enabled=True + signed session cookie → server-side session
       record in the database (vts-pa9, moved off Redis in vts-akf8),
       falling back to legacy email-only cookies.

    vts-rxy: branch 4 (cookie auth) is rejected for paths under
    `settings.mcp_path`. The MCP channel only accepts Bearer (API token
    or FastMCP OAuth token); cookies smuggled by the browser must not
    cross into it.
    """
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        from vts.services.api_tokens import looks_like_api_token
        raw = auth_header.split(" ", 1)[1].strip()
        if looks_like_api_token(raw):
            user = await check_api_token(raw, session, settings)
            return await _materialize_user(user.username, request, session, settings)

    if not settings.oauth_enabled:
        email = request.headers.get("x-forwarded-user", "").strip()
        if not email:
            raise HTTPException(status_code=401, detail="Missing X-Forwarded-User (dev mode)")
        return await _materialize_user(email, request, session, settings)

    if auth_header.lower().startswith("bearer "):
        token = get_access_token()
        if token is None:
            raise HTTPException(status_code=401, detail="Invalid bearer token")
        from vts.services.auth_providers import email_from_claims  # local: keep import graph flat

        email = email_from_claims(settings, token.claims or {})
        if not email:
            raise HTTPException(status_code=401, detail="Bearer token has no email claim")
        from vts.mcp.allowlist import is_email_allowed  # local to avoid circular import
        if not is_email_allowed(
            email,
            allowed_emails=settings.oauth_allowed_emails,
            allowed_domains=settings.oauth_allowed_domains,
        ):
            raise HTTPException(status_code=403, detail="Email not allowed")
        return await _materialize_user(email, request, session, settings)

    # vts-rxy: reject cookie auth on the MCP mount. Legitimate MCP clients
    # (Claude Desktop, claude.ai, ChatGPT) all speak Bearer; a cookie on
    # /mcp means a browser session is being smuggled into the MCP channel,
    # which would bypass the per-request Bearer allow-list. Once vts-tlw
    # introduces channel-specific allow-lists this becomes a real bug; we
    # tighten it now so the resolver shape is unambiguous.
    if _is_mcp_path(request, settings):
        raise HTTPException(
            status_code=401,
            detail="MCP requires Authorization: Bearer; cookie auth not accepted on /mcp",
        )

    # Browser path: session cookie via Starlette SessionMiddleware.
    starlette_session = getattr(request, "session", None) or {}
    if not isinstance(starlette_session, dict):
        starlette_session = {}

    email: str | None = None
    sid = (starlette_session.get("sid") or "").strip() if starlette_session else ""
    if sid:
        # vts-pa9: cookie carries opaque sid; the record holds the email. A
        # missing record means /auth/logout deleted it or it expired —
        # in both cases force re-login.
        #
        # vts-akf8: that record used to live in Redis, and this branch was
        # therefore conditional on a Redis handle being present. It is now a
        # database row, so the branch depends on the sid alone: a sid that
        # resolves to nothing must fail, never fall through to the legacy path
        # below, which would let an expired cookie keep working if it still
        # carried an email.
        from vts.services import session_store
        record = await session_store.lookup(session, sid)
        if record is None:
            raise HTTPException(status_code=401, detail="Session expired or revoked")
        email = record.email
    else:
        # Legacy fallback for cookies issued before vts-pa9. Safe because
        # vts-jo2's allow-list re-check still applies below.
        legacy_email = (starlette_session.get("email") or "").strip()
        if legacy_email:
            email = legacy_email

    if email:
        # vts-jo2: per-request allow-list re-check so an operator removing
        # someone from oauth_allowed_* takes effect on the next request.
        from vts.mcp.allowlist import is_email_allowed  # local to avoid circular import
        if not is_email_allowed(
            email,
            allowed_emails=settings.oauth_allowed_emails,
            allowed_domains=settings.oauth_allowed_domains,
        ):
            raise HTTPException(status_code=403, detail="Email no longer allowed")
        return await _materialize_user(email, request, session, settings)

    raise HTTPException(status_code=401, detail="Authentication required")


# Per-process throttle for last_used_at writes so a busy script doesn't
# generate one UPDATE per request. Maps token_id -> last write monotonic time.
_TOKEN_TOUCH_INTERVAL_SECONDS = 300  # 5 minutes
_token_last_touched: dict[str, float] = {}


def _prune_token_touches(now: float) -> None:
    """Drop entries older than the throttle interval.

    Otherwise the dict keeps one entry per distinct token id for the life of
    the process — unbounded in a long-lived worker with token churn (vts-1ec).
    An entry older than the interval can only ever produce a write on the next
    request, which is exactly what its absence does, so dropping it is free.
    """
    if len(_token_last_touched) < _TOKEN_TOUCH_CACHE_HIGH_WATER:
        return
    cutoff = now - _TOKEN_TOUCH_INTERVAL_SECONDS
    for key in [k for k, seen in _token_last_touched.items() if seen < cutoff]:
        del _token_last_touched[key]


# Only sweep once the dict is big enough to be worth it: the scan is O(n), and
# a handful of active tokens is the normal case.
_TOKEN_TOUCH_CACHE_HIGH_WATER = 256


async def check_api_token(raw_token: str, session: AsyncSession, settings: Settings) -> User:
    """The owner of a personal API token (vts_<...>), or HTTPException.

    The one check of these tokens: 401 for an unknown or revoked one, 403 for
    an owner the allow-list no longer admits. Works in any oauth mode: owning
    the token is the authentication, not a login session. With oauth on the
    allow-list is still re-checked, so removing the user from oauth_allowed_*
    also disables their tokens.

    The caller commits: the last_used_at write is part of the caller's
    transaction.
    """
    import time as _time

    from vts.services.api_tokens import hash_token

    repo = Repo(session)
    token_row = await repo.get_active_api_token_by_hash(hash_token(raw_token))
    if token_row is None:
        raise HTTPException(status_code=401, detail="Invalid or revoked API token")
    user = await session.get(User, token_row.user_id)
    if user is None:
        # Token outlived its user row (CASCADE should prevent this, but
        # defensively reject rather than silently materialise a new user).
        raise HTTPException(status_code=401, detail="API token has no owning user")

    if settings.oauth_enabled:
        from vts.mcp.allowlist import is_email_allowed  # local to avoid circular import
        if not is_email_allowed(
            user.username,
            allowed_emails=settings.oauth_allowed_emails,
            allowed_domains=settings.oauth_allowed_domains,
        ):
            raise HTTPException(status_code=403, detail="API token owner no longer allowed")

    # Throttled last_used_at update. First touch always writes (cold
    # cache); subsequent touches within the interval are skipped.
    # Note: cannot compare `now - last >= INTERVAL` with last=0.0 default,
    # because monotonic() can be smaller than INTERVAL on a freshly-started
    # process (e.g. CI runner) and the cold-cache write would be skipped.
    token_key = str(token_row.id)
    now = _time.monotonic()
    last = _token_last_touched.get(token_key)
    if last is None or (now - last) >= _TOKEN_TOUCH_INTERVAL_SECONDS:
        _prune_token_touches(now)
        _token_last_touched[token_key] = now
        await repo.touch_api_token_last_used(token_row.id)

    return user


async def _materialize_user(
    email: str,
    request: Request,
    session: AsyncSession,
    settings: Settings,
) -> AuthenticatedUser:
    requested_by = email.strip().lower()
    is_admin = settings.is_admin(requested_by)
    acting_as = requested_by
    requested_as = request.query_params.get("as_user")
    if requested_as:
        # vts-9kk: stored usernames are .strip().lower() emails (set by
        # /auth/callback). Normalise the admin's switch input the same
        # way so '?as_user=Alice@Example.com' matches the existing row.
        candidate = requested_as.strip().lower()
        if not candidate:
            raise HTTPException(status_code=400, detail="Empty as_user value")
        if not is_admin:
            raise HTTPException(status_code=403, detail="Only admin can switch user context")
        acting_as = candidate

    repo = Repo(session)
    if requested_as:
        user = await repo.get_user_by_username(acting_as)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Target user not found for admin switch",
            )
    else:
        user = await repo.get_or_create_user(acting_as)
    await session.commit()
    return AuthenticatedUser(
        id=str(user.id),
        username=user.username,
        requested_by=requested_by,
        is_admin=is_admin,
        acting_as=acting_as,
    )


# require_user — kept as a FastAPI dependency for OpenAPI docs.
async def require_user(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedUser:
    """FastAPI Depends wrapper kept for OpenAPI; delegates to resolve_user_from_request."""
    return await resolve_user_from_request(request, session, settings)
