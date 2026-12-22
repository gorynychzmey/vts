from __future__ import annotations

from fastapi import HTTPException
from fastmcp.server.auth import AccessToken, AuthProvider, MultiAuth, TokenVerifier
from fastmcp.server.dependencies import get_http_request
from sqlalchemy.ext.asyncio import AsyncSession

from vts.core.config import Settings, get_settings
from vts.services.api_tokens import looks_like_api_token
from vts.services.auth import AuthenticatedUser, check_api_token, resolve_user_from_request


async def mcp_authenticate(
    session: AsyncSession,
) -> tuple[AuthenticatedUser, Settings]:
    """Resolve the calling user for an MCP tool — delegates to the
    single resolve_user_from_request used by REST as well."""
    settings = get_settings()
    request = get_http_request()
    user = await resolve_user_from_request(request, session, settings)
    return user, settings


class ApiTokenVerifier(TokenVerifier):
    """Lets a personal API token (vts_...) through FastMCP's bearer middleware.

    It only says whether the token is good; who is calling is still resolved
    per tool by `mcp_authenticate`, from the same header.
    """

    async def verify_token(self, token: str) -> AccessToken | None:
        # Looked up at call time, like every other user of the session factory.
        from vts.db.session import get_db_session_factory

        async with get_db_session_factory()() as session:
            try:
                user = await check_api_token(token, session, get_settings())
            except HTTPException:
                # Unknown, revoked, or an owner the allow-list refuses: the
                # middleware answers 401 for all of them.
                return None
            await session.commit()
        return AccessToken(
            token=token,
            client_id="vts-api-token",
            # The middleware asks every token for the login provider's scopes.
            # An API token carries all of its owner's rights, so it has them.
            scopes=list(self.required_scopes or []),
            claims={"sub": str(user.id)},
        )


class OAuthOrApiTokenAuth(MultiAuth):
    """The login provider, plus personal API tokens.

    Routes, metadata and token storage stay the provider's own: MultiAuth only
    delegates to it. `verify_token` is overridden because MultiAuth turns an
    exception inside the provider into "bad token", and a 401 makes a client
    throw its login away.
    """

    def __init__(self, provider: AuthProvider) -> None:
        self._api_tokens = ApiTokenVerifier(required_scopes=provider.required_scopes)
        super().__init__(server=provider, verifiers=[self._api_tokens])

    async def verify_token(self, token: str) -> AccessToken | None:
        source = self._api_tokens if looks_like_api_token(token) else self.server
        return await source.verify_token(token)
