"""Single source of delivery-status semantics. Pure functions over DeliveryStatus.

Mirrors vts/services/task_status.py for DeliveryAttempt rows. Each set encodes
EXACTLY one question asked elsewhere; sets that look alike but answer different
questions are kept apart deliberately (see comments) so they cannot be "unified"
into a bug later — the drift that bit TERMINAL_FOR_WAIT_STATUSES in vts-hdl.

The pivotal distinction here is `waiting_adapter` vs the error states: a plugin
that did not load is a TRANSIENT condition, not a failure. It must never be
rendered as an error, never count against max_attempts, and never be what
retry_delivery revives (it revives itself).
"""
from __future__ import annotations

import re

from vts.db.models import DeliveryStatus

# Nothing further will happen on its own. `waiting_adapter` is NOT here: it
# leaves by itself once the plugin returns.
TERMINAL_STATUSES = {DeliveryStatus.delivered, DeliveryStatus.dead}
# Delivery is still going to happen without anyone intervening.
IN_FLIGHT_STATUSES = {
    DeliveryStatus.pending,
    DeliveryStatus.delivering,
    DeliveryStatus.waiting_adapter,
}
# What the consumer picks up on a tick. Parked rows are claimable so they wake
# up and retry once their adapter is back — see repo.claim_due_deliveries.
CLAIMABLE_STATUSES = {DeliveryStatus.pending, DeliveryStatus.waiting_adapter}
# What retry_delivery revives. Excludes `waiting_adapter` on purpose: it is not
# stuck, it is waiting, and forcing it to `pending` would only burn attempts
# against an adapter that is still missing.
RETRYABLE_STATUSES = {DeliveryStatus.dead}
# Something actually went wrong and a human may need to look. Identical members
# to RETRYABLE_STATUSES today, but a DIFFERENT question ("is this an error?" vs
# "can this be retried?") — keep them separate so either can evolve alone.
ERROR_STATUSES = {DeliveryStatus.dead}


def is_terminal(status: DeliveryStatus) -> bool:
    return status in TERMINAL_STATUSES


def is_in_flight(status: DeliveryStatus) -> bool:
    return status in IN_FLIGHT_STATUSES


def is_claimable(status: DeliveryStatus) -> bool:
    return status in CLAIMABLE_STATUSES


def can_retry(status: DeliveryStatus) -> bool:
    return status in RETRYABLE_STATUSES


def is_error(status: DeliveryStatus) -> bool:
    return status in ERROR_STATUSES


def is_waiting_for_adapter(status: DeliveryStatus) -> bool:
    """True when the delivery is parked because its plugin is not loaded.

    Distinct from is_error: surfaces as "waiting for plugin", not "failed".
    """
    return status is DeliveryStatus.waiting_adapter


def view_state(status: DeliveryStatus, last_error: str | None) -> str:
    """What a person is told about a delivery: "delivered", "failed",
    "waiting" (for its plugin), "retrying" (a try failed, another follows) or
    "sending"."""
    if status is DeliveryStatus.delivered:
        return "delivered"
    if is_error(status):
        return "failed"
    if is_waiting_for_adapter(status):
        return "waiting"
    return "retrying" if last_error else "sending"


# A status code standing on its own: not part of an address or an id.
def _says_status(message: str, codes: str) -> bool:
    return re.search(rf"(?<![\w/.:-])(?:{codes})(?![\w/.-])", message) is not None


def error_code(last_error: str | None) -> str | None:
    """Why a delivery failed, as a code the UI says in the reader's language.

    `last_error` is the consumer's "ExceptionType: message". It can carry
    addresses, tokens or whatever an adapter put there, so pages get this code
    and never the text.
    """
    if not last_error:
        return None
    kind, _, message = last_error.partition(":")
    message = re.sub(r"\b[a-z][a-z0-9+.-]*://\S+", " ", message, flags=re.IGNORECASE)
    if kind == "VariantUnavailable":
        return "no_content"
    if kind in ("SecretsKeyMissing", "InvalidToken"):
        return "secrets"
    if kind == "AddressNotAllowed":
        return "not_allowed"
    if "Timeout" in kind:
        return "timeout"
    if kind.startswith(("Connect", "gaierror", "ClientConnector")):
        return "unreachable"
    if _says_status(message, "401|403"):
        return "unauthorized"
    if _says_status(message, "404"):
        return "not_found"
    if _says_status(message, "5\\d\\d"):
        return "server"
    return "unknown"
