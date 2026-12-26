"""Tell open pages that what a run's deliveries say has changed (vts-zhg6).

The event names no delivery: a page reads the run's deliveries again.
"""
from __future__ import annotations

import logging

from vts.services.redis_bus import AnnouncedRun, RedisBus
from vts.services.redis_outage import ask

logger = logging.getLogger("vts.delivery")


async def announce_delivery(bus, run: AnnouncedRun) -> None:
    """Publish a run's `delivery` event. Call it after the commit. Best-effort:
    what is announced is committed, and an unreachable Redis must not turn it
    into an error."""
    try:
        await bus.publish_event(
            user_id=run.owner_id,
            task_id=run.run_id,
            event="delivery",
            data={"recording_id": str(run.recording_id) if run.recording_id else None},
        )
    except Exception:  # noqa: BLE001 - logged
        logger.warning("could not announce a delivery of task_id=%s", run.run_id, exc_info=True)


async def after_retry(redis, settings, run: AnnouncedRun, reset: int) -> None:
    """What follows a committed retry, from the web as from MCP: wake the
    consumer and tell open pages."""
    # Redis is only a hint: the rows are already due, so a dropped message
    # merely delays them to the next timed tick.
    try:
        await ask(redis.publish(f"{settings.redis_prefix}delivery:notify", "1"))
    except Exception:  # noqa: BLE001 - logged; the retry is committed
        logger.warning("could not wake the delivery consumer for task_id=%s", run.run_id, exc_info=True)
    if reset:
        await announce_delivery(RedisBus(redis, settings), run)
