"""Recording media with the normal session (vts-0ze3).

The SPA recording page plays media from its own origin, so the endpoint also
works with the regular auth (session, bearer token, admin `as_user`). The MCP
signed link keeps its own path: any signed parameter present selects it, and
then no session is consulted.
"""
from __future__ import annotations

import pytest

from vts.services.media_urls import signed_media_path, media_signing_key

_BYTES = bytes(range(256)) * 4
_OWNER_EMAIL = "owner@example.com"
_ADMIN_EMAIL = "admin@example.com"


@pytest.fixture
async def session_app(authed_app, tmp_path):
    """Dev-mode auth (X-Forwarded-User) and one recording with media."""
    from vts.api.deps import get_settings_dep
    from vts.db.repo import Repo

    app, factory = authed_app
    settings = get_settings_dep().model_copy(update={
        "oauth_enabled": False,
        "session_secret": "test-session-secret",
        "admin_emails": [_ADMIN_EMAIL],
    })
    app.dependency_overrides[get_settings_dep] = lambda: settings

    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "audio.original.mp3").write_bytes(_BYTES)
    async with factory() as session:
        repo = Repo(session)
        owner = await repo.get_or_create_user(_OWNER_EMAIL)
        await repo.get_or_create_user(_ADMIN_EMAIL)
        task = await repo.create_task(
            user_id=owner.id, source_url="file://clip.mp3", options={},
            artifact_dir=str(tmp_path),
        )
        recording = await repo.upsert_recording_for_task(task)
        await session.commit()
    return app, recording, owner, settings


def _as(email: str) -> dict[str, str]:
    return {"X-Forwarded-User": email}


async def test_owner_session_plays_recording_media(session_app, client):
    _app, recording, _owner, _settings = session_app
    r = await client.get(f"/api/recordings/{recording.id}/media", headers=_as(_OWNER_EMAIL))
    assert r.status_code == 200
    assert r.content == _BYTES
    assert r.headers["content-type"].startswith("audio/")


async def test_matroska_audio_is_served_as_audio(session_app, client, tmp_path):
    """vts-r6wh: what earlier downloads stored as .mka."""
    _app, recording, _owner, _settings = session_app
    media = tmp_path / "media"
    (media / "audio.original.mp3").rename(media / "audio.original.mka")
    r = await client.get(f"/api/recordings/{recording.id}/media", headers=_as(_OWNER_EMAIL))
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/x-matroska"


async def test_session_media_is_not_stored_by_the_browser(session_app, client):
    """vts-omnn: the session URL is the same for every user, and a browser
    cache is not keyed by cookie; after a logout on a shared browser the next
    user must not replay the previous one's media from cache."""
    _app, recording, _owner, _settings = session_app
    r = await client.get(f"/api/recordings/{recording.id}/media", headers=_as(_OWNER_EMAIL))
    assert r.headers["cache-control"] == "private, no-store"


async def test_session_media_still_seeks_with_range(session_app, client):
    _app, recording, _owner, _settings = session_app
    r = await client.get(
        f"/api/recordings/{recording.id}/media",
        headers={**_as(_OWNER_EMAIL), "Range": "bytes=10-19"},
    )
    assert r.status_code == 206
    assert r.content == _BYTES[10:20]
    assert r.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("range_header, status", [(None, 200), ("bytes=10-19", 206)])
async def test_a_runs_media_is_not_stored_by_the_browser(session_app, client, range_header, status):
    """vts-o8u0: the same for the media of a run, seeking included."""
    from vts.services.auth import require_user

    app, recording, _owner, _settings = session_app
    # The fixture's fixed user does not own the run: the real login decides.
    app.dependency_overrides.pop(require_user)
    headers = _as(_OWNER_EMAIL)
    if range_header:
        headers["Range"] = range_header
    r = await client.get(f"/api/tasks/{recording.source_task_id}/media", headers=headers)
    assert r.status_code == status
    assert r.content == (_BYTES[10:20] if range_header else _BYTES)
    assert r.headers["cache-control"] == "private, no-store"


async def test_other_users_recording_is_404_with_session(session_app, client):
    _app, recording, _owner, _settings = session_app
    r = await client.get(f"/api/recordings/{recording.id}/media", headers=_as("stranger@example.com"))
    assert r.status_code == 404


async def test_admin_as_user_plays_impersonated_recording(session_app, client):
    _app, recording, _owner, _settings = session_app
    r = await client.get(
        f"/api/recordings/{recording.id}/media", params={"as_user": _OWNER_EMAIL},
        headers=_as(_ADMIN_EMAIL),
    )
    assert r.status_code == 200
    assert r.content == _BYTES


async def test_partial_signature_is_404_not_session(session_app, client):
    _app, recording, owner, _settings = session_app
    r = await client.get(
        f"/api/recordings/{recording.id}/media", params={"u": str(owner.id)},
        headers=_as(_OWNER_EMAIL),
    )
    assert r.status_code == 404
    assert r.json()["detail"] == "Media not available"


async def test_signed_link_still_works_without_session(session_app, client):
    _app, recording, owner, settings = session_app
    path, _ = signed_media_path(media_signing_key(settings), recording.id, owner.id)
    r = await client.get(path)
    assert r.status_code == 200
    assert r.content == _BYTES
    # A signed URL is unique per user and expiry, so it may stay cached.
    assert r.headers["cache-control"] == "private, max-age=600"


async def test_unauthenticated_without_signature_is_401(monkeypatch):
    """OAuth on, no cookie, no token, no signature: the normal 401."""
    import uuid

    from httpx import ASGITransport, AsyncClient

    from vts.core.config import get_settings

    monkeypatch.setenv("VTS_OAUTH_ENABLED", "true")
    monkeypatch.setenv("VTS_OAUTH_CLIENT_ID", "abc.apps")
    monkeypatch.setenv("VTS_OAUTH_CLIENT_SECRET", "secret-secret-secret")
    monkeypatch.setenv("VTS_PUBLIC_BASE_URL", "https://vts.test")
    monkeypatch.setenv("VTS_SESSION_SECRET", "the-cookie-key-xx")
    get_settings.cache_clear()
    try:
        from vts.api.main import create_app

        app = create_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="https://vts.test") as c:
            r = await c.get(f"/api/recordings/{uuid.uuid4()}/media")
        assert r.status_code == 401
    finally:
        get_settings.cache_clear()
