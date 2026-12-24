"""Web Push (VAPID) notification service."""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pywebpush import WebPushException, webpush
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from vts.core.config import Settings
from vts.db.models import PushSubscription
from vts.services.public_http import is_public_https_url, public_session

logger = logging.getLogger(__name__)
# Its one warning quotes the whole address when a server answers with headers it
# cannot read, and a push address is a secret.
logging.getLogger("urllib3.connection").setLevel(logging.ERROR)


@dataclass(frozen=True)
class SubscriptionPayload:
    endpoint: str
    p256dh: str
    auth: str
    user_agent: str | None = None


def is_push_enabled(settings: Settings) -> bool:
    return bool(settings.vapid_public_key and settings.vapid_private_key)


async def upsert_subscription(
    session: AsyncSession,
    user_id: uuid.UUID,
    payload: SubscriptionPayload,
) -> bool:
    """Send the user's notifications to this browser subscription. False when
    it is another user's and the caller has not shown to be that browser.

    A browser has one subscription, whoever is signed in, so a second person
    signing in there takes it over. What proves that it is the same browser is
    the subscription's keys: the push endpoint alone may have leaked, for
    instance into a log (vts-4rz8)."""
    stmt = (
        pg_insert(PushSubscription)
        .values(
            user_id=user_id,
            endpoint=payload.endpoint,
            p256dh=payload.p256dh,
            auth=payload.auth,
            user_agent=payload.user_agent,
        )
        .on_conflict_do_update(
            index_elements=[PushSubscription.endpoint],
            set_={
                "user_id": user_id,
                "p256dh": payload.p256dh,
                "auth": payload.auth,
                "user_agent": payload.user_agent,
            },
            where=or_(
                PushSubscription.user_id == user_id,
                and_(
                    PushSubscription.p256dh == payload.p256dh,
                    PushSubscription.auth == payload.auth,
                ),
            ),
        )
        .returning(PushSubscription.id)
    )
    stored = (await session.execute(stmt)).scalar_one_or_none()
    await session.commit()
    return stored is not None


async def delete_subscription(session: AsyncSession, user_id: uuid.UUID, endpoint: str) -> None:
    """Forget the user's own subscription. Another user's stays: the browser
    drops it itself, and the push service then reports it gone."""
    await session.execute(
        delete(PushSubscription).where(
            PushSubscription.endpoint == endpoint, PushSubscription.user_id == user_id,
        )
    )
    await session.commit()


async def list_subscriptions(session: AsyncSession, user_id: uuid.UUID) -> list[PushSubscription]:
    result = await session.execute(
        select(PushSubscription).where(PushSubscription.user_id == user_id)
    )
    return list(result.scalars().all())


_SEND_TIMEOUT_S = 30
# The one above is for each read, so a server that sends byte by byte never
# meets it. This one is for the whole sending and frees the thread.
_SEND_TOTAL_S = 45
# The caller waits no longer than this, a wait for a free thread included.
_SEND_DEADLINE_S = 60
# Threads of their own: those a slow server holds must not be missing where the
# worker runs ffmpeg.
_SENDERS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="push")


def _send_sync(
    subscription_info: dict[str, Any],
    data: str,
    vapid_private_key: str,
    vapid_subject: str,
) -> int:
    # Returns the HTTP status code from the push service; raises WebPushException
    # on 4xx/5xx with response attached.
    # The address came from a user, so it must not lead to our neighbours
    # (vts-ktsy), nor its server hold us up or fill the memory (vts-sgen).
    with public_session(total_s=_SEND_TOTAL_S) as requests_session:
        response = webpush(
            subscription_info=subscription_info,
            data=data,
            vapid_private_key=vapid_private_key,
            vapid_claims={"sub": vapid_subject},
            requests_session=requests_session,
            # pywebpush waits hours by default.
            timeout=_SEND_TIMEOUT_S,
        )
    return getattr(response, "status_code", 201)


async def notify_user(
    session: AsyncSession,
    settings: Settings,
    user_id: uuid.UUID,
    payload: dict[str, Any],
) -> None:
    """Send a push payload to every subscription for `user_id`.

    Subscriptions that the push service rejects as gone (404/410) are deleted
    so they don't pile up forever. So are those stored before the address was
    checked that nothing can be sent to.
    """
    if not is_push_enabled(settings):
        return
    subs = await list_subscriptions(session, user_id)
    if not subs:
        return

    body = json.dumps(payload)
    stale_endpoints: list[str] = []

    async def _send(sub: PushSubscription) -> None:
        if not is_public_https_url(sub.endpoint):
            stale_endpoints.append(sub.endpoint)
            logger.info("push: dropping a subscription without a public https address")
            return
        host = urlsplit(sub.endpoint).hostname
        info = {
            "endpoint": sub.endpoint,
            "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
        }
        try:
            await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    _SENDERS,
                    _send_sync,
                    info,
                    body,
                    settings.vapid_private_key,  # type: ignore[arg-type]
                    settings.vapid_subject,
                ),
                _SEND_DEADLINE_S,
            )
        except WebPushException as exc:
            status = getattr(exc.response, "status_code", None) if exc.response is not None else None
            if status in (404, 410):
                stale_endpoints.append(sub.endpoint)
                logger.info("push: dropping stale subscription at %s (status=%s)", host, status)
            else:
                logger.warning("push: send to %s failed (status=%s)", host, status)
        except Exception as exc:  # noqa: BLE001 - network/unknown
            # Not the message: it quotes the address, which is a secret.
            logger.warning("push: send to %s failed: %s", host, type(exc).__name__)

    await asyncio.gather(*(_send(sub) for sub in subs))

    if stale_endpoints:
        await session.execute(
            delete(PushSubscription).where(PushSubscription.endpoint.in_(stale_endpoints))
        )
        await session.commit()
