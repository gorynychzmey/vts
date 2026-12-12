from __future__ import annotations

import logging
import time
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.responses import RedirectResponse, Response

from vts.api.csrf import require_same_site
from vts.core.config import Settings, get_settings
from vts.db.repo import Repo
from vts.db.session import get_db_session_factory
from vts.mcp.allowlist import is_email_allowed
from vts.services import session_store
from vts.services.auth_providers import client_credentials, email_from_claims
from vts.services.web_oauth import build_oauth_client


logger = logging.getLogger(__name__)

router = APIRouter()
_oauth_client_cache: dict[str, object] = {}


def _get_oauth(settings: Settings):
    client_id, client_secret = client_credentials(settings)
    # Tenant / discovery URL are part of the key: they change which issuer the
    # cached client talks to even when the credentials stay the same.
    issuer = (
        settings.entra_tenant_id
        if settings.auth_provider == "entra"
        else settings.oidc_discovery_url
        if settings.auth_provider == "oidc"
        else ""
    )
    key = f"{settings.auth_provider}:{issuer}:{client_id}:{client_secret}"
    if key not in _oauth_client_cache:
        _oauth_client_cache[key] = build_oauth_client(settings)
    return _oauth_client_cache[key]


def _safe_next(value: str | None) -> str:
    if not value:
        return "/"
    if not value.startswith("/"):
        return "/"
    if value.startswith("//"):
        return "/"
    # vts-le1: browsers normalise '\' -> '/' in Location headers, so
    # '/\evil.com' becomes '//evil.com' cross-origin. urlparse does NOT
    # treat backslash as a separator, so this slips past the netloc
    # check below — block it explicitly. Same for percent-encoded
    # slash/backslash (%2F, %5C), which some browsers historically
    # decoded before redirecting.
    lowered = value.lower()
    if "\\" in value or "%2f" in lowered or "%5c" in lowered:
        return "/"
    parsed = urlparse(value)
    if parsed.scheme or parsed.netloc:
        return "/"
    return value


async def _identity_claims(settings: Settings, client, token) -> dict:
    """The claims to read the user's email from after the code exchange.

    authlib puts the verified ID-token claims in token["userinfo"]; the
    top-level token fields are OAuth response metadata, not identity claims.
    authlib never calls the userinfo endpoint, and some generic OIDC providers
    (Okta, parts of ADFS / Azure AD B2C) put `email` / `email_verified` only
    there (vts-1hr7). So for `oidc`, when the ID token alone does not yield an
    email, ask userinfo to fill the claims it lacks — but only when its `sub` is the ID token's,
    so the answer is bound to the person who just signed in. Google and Entra
    always carry the email in the ID token and keep reading it alone.
    """
    claims = dict(token.get("userinfo") or {})
    if settings.auth_provider != "oidc" or email_from_claims(settings, claims):
        return claims
    id_sub = claims.get("sub")
    if not isinstance(id_sub, str) or not id_sub:
        # No ID token (or one without sub): nothing to bind userinfo to.
        logger.warning("OIDC login: the ID token has no sub; userinfo not consulted")
        return claims
    try:
        fetched = dict(await client.userinfo(token=token))
    except Exception as exc:
        logger.warning("OIDC userinfo request failed: %s", exc)
        return claims
    if fetched.get("sub") != id_sub:
        logger.warning(
            "OIDC login refused: the userinfo sub does not match the ID token sub"
        )
        raise HTTPException(
            status_code=400, detail="The identity provider returned inconsistent identities"
        )
    # ID-token claims win: userinfo only fills the claims the signed token lacks.
    return {**fetched, **claims}


@router.get("/auth/login", include_in_schema=False)
async def auth_login(request: Request):
    settings = get_settings()
    if not settings.oauth_enabled:
        raise HTTPException(status_code=404, detail="OAuth not enabled")
    next_path = _safe_next(request.query_params.get("next"))
    request.session["next_after_login"] = next_path
    oauth = _get_oauth(settings)
    redirect_uri = f"{settings.public_base_url}/auth/callback"
    client = oauth.create_client(settings.auth_provider)
    return await client.authorize_redirect(request, redirect_uri)


@router.get("/auth/callback", include_in_schema=False)
async def auth_callback(request: Request):
    settings = get_settings()
    if not settings.oauth_enabled:
        raise HTTPException(status_code=404, detail="OAuth not enabled")
    oauth = _get_oauth(settings)
    client = oauth.create_client(settings.auth_provider)
    try:
        token = await client.authorize_access_token(request)
    except Exception as exc:
        # Log the reason, return a generic one: authlib's text is usually
        # harmless ("mismatching_state", "invalid_grant"), but echoing library
        # internals to an unauthenticated caller is a needless leak (vts-1ec).
        logger.warning("OAuth exchange failed: %s", exc)
        raise HTTPException(status_code=400, detail="OAuth exchange failed") from exc
    claims = await _identity_claims(settings, client, token)
    email = email_from_claims(settings, claims)
    if not email:
        raise HTTPException(status_code=400, detail="The identity provider did not return an email")
    if not is_email_allowed(
        email,
        allowed_emails=settings.oauth_allowed_emails,
        allowed_domains=settings.oauth_allowed_domains,
    ):
        raise HTTPException(status_code=403, detail=f"Email {email} is not allowed for this vts instance")

    # vts-pa9: store {sid -> email} server-side so /auth/logout can truly
    # revoke the session. Cookie holds only the opaque sid; legacy
    # `email`-only cookies still work via the resolver's fallback path.
    #
    # vts-akf8: the record is a database row now, so it is written in the same
    # transaction that creates the user — the session can no longer outlive a
    # Redis restart, nor be created for a user whose row failed to commit.
    session_factory = get_db_session_factory()
    async with session_factory() as db:
        repo = Repo(db)
        await repo.get_or_create_user(email)
        sid = await session_store.create(
            db,
            email=email,
            ttl_seconds=settings.session_max_age_days * 86_400,
            issued_at=int(time.time()),
        )
        await db.commit()

    if sid is None:
        # create() only returns None when no user owns the email, and
        # get_or_create_user just made sure one does.
        raise HTTPException(status_code=500, detail="Could not establish a session")
    request.session["sid"] = sid
    # Belt-and-braces: scrub any pre-vts-pa9 email left in the session.
    request.session.pop("email", None)

    next_path = _safe_next(request.session.pop("next_after_login", "/"))
    return RedirectResponse(url=next_path, status_code=302)


@router.post("/auth/logout", dependencies=[Depends(require_same_site)], include_in_schema=False)
async def auth_logout(request: Request):
    sid = (request.session.get("sid") or "").strip()
    if sid:
        session_factory = get_db_session_factory()
        async with session_factory() as db:
            await session_store.delete(db, sid)
            await db.commit()
    request.session.pop("sid", None)
    request.session.pop("email", None)
    return Response(status_code=204)
