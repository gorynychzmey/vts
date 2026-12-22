"""Delivery queueing: backoff schedule + enqueue-on-completion.

`enqueue_deliveries` is called once a task completes successfully; it reads
the task's `options["delivery"]` spec, resolves each named delivery target
for the task owner, and creates a `DeliveryAttempt` row per resolved target.
Unknown target names are skipped (with a warning) rather than raised —
submit-time validation should have already caught these, so hitting one here
is defensive and must not fail the task, which is already `completed`.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

logger = logging.getLogger("vts.delivery")


def backoff_seconds(attempts: int, base: int, cap: int) -> int:
    """Exponential backoff, capped: base * 2**(attempts-1), never above cap."""
    return min(base * (2 ** (attempts - 1)), cap)


def _target_key(ref: object) -> str | None:
    try:
        return str(uuid.UUID(str(ref)))
    except ValueError:
        return None


# `enqueue_deliveries` reads the previous version itself.
_READ_NOW: Any = object()


async def already_delivered(repo, task) -> set[str] | None:
    """The targets not to deliver `task` to again: none, unless it is a
    reprocessing run with "Send again" unchecked. None when that cannot be told.

    For the worker, before it commits the run's completion: until then the
    unfinished run keeps its base version from the retention sweep
    (`versions_retention`), afterwards nothing does. Never raises: a finished
    run must not fail over its delivery.
    """
    options = task.options or {}
    if options.get("resend") is not False or not options.get("base_version"):
        return set()
    try:
        return await _already_delivered(repo, task)
    except Exception:  # noqa: BLE001 - logged; nothing is sent again
        logger.exception("task %s: could not read its previous version", task.id)
        return None


async def _already_delivered(repo, task) -> set[str] | None:
    """The targets the recording's previous version was delivered to.

    For a reprocessing run with "Send again" unchecked (`resend` False): the
    `delivery` of its base version's options. Read from the version rather than
    from delivery attempts, which go with a deleted run. None when it cannot be
    read.
    """
    from vts.services.recording_versions import version_manifest

    recording = await repo.recording_for_task(task.id)
    if recording is None:
        return None
    try:
        manifest = version_manifest(recording, task.options["base_version"])
    except (OSError, ValueError, KeyError):
        return None
    if not isinstance(manifest, dict):
        return None
    options = manifest.get("options") if isinstance(manifest.get("options"), dict) else {}
    delivery = options.get("delivery") if isinstance(options.get("delivery"), list) else []
    keys = {_target_key(item.get("deliver_to")) for item in delivery if isinstance(item, dict)}
    return {key for key in keys if key is not None}


async def enqueue_deliveries(
    repo, task, *, max_attempts: int, now: datetime, delivered: set[str] | None = _READ_NOW,
) -> int:
    """Create one DeliveryAttempt per resolved delivery target on `task`.

    Reads `task.options["delivery"]`, a list of `{deliver_to, variant?}`.
    Returns the number of attempts enqueued.

    A reprocessing run with "Send again" unchecked (`resend` False) delivers
    only to targets its recording's previous version was not delivered to: a
    target added in the dialog still gets its first delivery. When the
    previous version cannot be read, nothing is delivered: the user asked not
    to send again, and a duplicate cannot be taken back. `delivered` is
    `already_delivered` read earlier; without it, it is read here.
    """
    options = task.options or {}
    spec = options.get("delivery") or []
    if not isinstance(spec, list):
        return 0
    skip = await already_delivered(repo, task) if delivered is _READ_NOW else delivered
    if skip is None:
        logger.warning("task %s: previous version unreadable; not sending again", task.id)
        return 0
    count = 0
    for item in spec:
        if not isinstance(item, dict):
            continue
        ref = item.get("deliver_to")
        if not ref:
            continue
        # `deliver_to` holds the target's id, not its name (vts-929), so a
        # rename between submit and completion cannot orphan this delivery.
        try:
            target_id = uuid.UUID(str(ref))
        except ValueError:
            logger.warning(
                "delivery ref %r on task %s is not a target id; skipping", ref, task.id
            )
            continue
        if str(target_id) in skip:
            continue
        target = await repo.get_delivery_target(task.user_id, target_id)
        if target is None:
            logger.warning("delivery target %r not found for task %s; skipping", ref, task.id)
            continue
        variant = item.get("variant") or (target.config_json or {}).get("default_variant", "summary")
        await repo.create_delivery_attempt(
            task_id=task.id, target_id=target.id, adapter=target.adapter,
            variant=variant, max_attempts=max_attempts, next_attempt_at=now)
        count += 1
    return count
