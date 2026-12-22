"""The deliveries shown beside each run of a recording (vts-zhg6)."""
from __future__ import annotations

import uuid

from vts.api.schemas import RunDeliveryOut
from vts.db.repo import Repo
from vts.services.delivery_status import error_code, view_state


async def deliveries_by_run(
    repo: Repo, user_id: uuid.UUID, task_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[RunDeliveryOut]]:
    """Every delivery of the given runs, oldest first, keyed by run."""
    rows = await repo.list_deliveries_for_tasks(task_ids)
    if not rows:
        return {}
    names = {target.id: target.name for target in await repo.list_delivery_targets(user_id)}
    found: dict[uuid.UUID, list[RunDeliveryOut]] = {}
    for row in rows:
        name = names.get(row.target_id)
        state = view_state(row.status, row.last_error)
        found.setdefault(row.task_id, []).append(RunDeliveryOut(
            id=str(row.id),
            target_id=str(row.target_id) if row.target_id else None,
            target_name=name,
            variant=row.variant,
            state=state,
            # A parked row may still hold the error of an earlier try.
            error_code=error_code(row.last_error) if state in ("failed", "retrying") else None,
            external_url=row.external_url,
            retryable=state == "failed" and name is not None,
        ))
    return found
