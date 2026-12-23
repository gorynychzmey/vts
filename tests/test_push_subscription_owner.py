"""A browser's push subscription belongs to who is signed in there (vts-4rz8)."""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from vts.api.deps import get_settings_dep
from vts.core.config import Settings
from vts.db.models import PushSubscription, User
from vts.services.auth import AuthenticatedUser, require_user

ENDPOINT = "https://push.example/send/secret-address"
KEYS = {"p256dh": "browser-key", "auth": "browser-auth"}


@pytest.fixture
async def as_user(authed_app):
    """`await as_user(name)` signs that user in, creating it when new."""
    app, factory = authed_app
    app.dependency_overrides[get_settings_dep] = lambda: Settings(
        vapid_public_key="pub", vapid_private_key="priv", vapid_subject="mailto:a@b.c",
    )
    ids: dict[str, uuid.UUID] = {}

    async def _sign_in(name: str) -> uuid.UUID:
        if name not in ids:
            ids[name] = uuid.uuid4()
            async with factory() as session:
                session.add(User(id=ids[name], username=name))
                await session.commit()
        user = AuthenticatedUser(
            id=str(ids[name]), username=name, requested_by=name, is_admin=False, acting_as=name,
        )
        app.dependency_overrides[require_user] = lambda: user
        return ids[name]

    return _sign_in


async def _owner(factory) -> uuid.UUID | None:
    async with factory() as session:
        return (await session.scalars(select(PushSubscription.user_id))).one_or_none()


async def _subscribe(client, **over):
    return await client.post("/api/push/subscribe", json={"endpoint": ENDPOINT, **KEYS, **over})


async def _subscribed(client) -> bool:
    resp = await client.post("/api/push/status", json={"endpoint": ENDPOINT})
    assert resp.status_code == 200, resp.text
    return resp.json()["subscribed"]


@pytest.mark.asyncio
async def test_the_address_alone_neither_ends_nor_takes_over_a_subscription(
    authed_app, client, as_user,
):
    _app, factory = authed_app
    alice = await as_user("alice")
    assert (await _subscribe(client)).status_code == 200

    await as_user("mallory")
    resp = await client.post("/api/push/unsubscribe", json={"endpoint": ENDPOINT})
    assert resp.status_code == 200
    assert await _owner(factory) == alice
    for over in ({"p256dh": "other"}, {"auth": "other"}):
        assert (await _subscribe(client, **over)).status_code == 409
    assert await _owner(factory) == alice
    assert await _subscribed(client) is False

    await as_user("alice")
    assert await _subscribed(client) is True
    assert (await client.post("/api/push/unsubscribe", json={"endpoint": ENDPOINT})).status_code == 200
    assert await _owner(factory) is None


@pytest.mark.asyncio
async def test_the_next_user_of_the_same_browser_takes_the_subscription_over(
    authed_app, client, as_user,
):
    _app, factory = authed_app
    await as_user("alice")
    assert (await _subscribe(client)).status_code == 200
    bob = await as_user("bob")
    assert await _subscribed(client) is False
    assert (await _subscribe(client)).status_code == 200
    assert await _owner(factory) == bob
    await as_user("alice")
    assert await _subscribed(client) is False


@pytest.mark.asyncio
async def test_a_user_can_renew_the_keys_of_their_own_subscription(authed_app, client, as_user):
    _app, factory = authed_app
    alice = await as_user("alice")
    assert (await _subscribe(client)).status_code == 200
    assert (await _subscribe(client, p256dh="new", auth="new")).status_code == 200
    assert await _owner(factory) == alice
