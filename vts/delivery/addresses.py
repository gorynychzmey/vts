"""Which addresses delivery adapters may connect to (vts-y2f6).

A user supplies the address of a delivery server, and the worker connects to it
from inside its own network. On a home installation that is the point; where
strangers have accounts it reaches services meant for nobody. The operator
decides, and an adapter asks through `contract.checked_addresses`. One that does
not ask is not held back: a third-party adapter is its author's responsibility.
"""
from __future__ import annotations

import asyncio
import socket

from vts.core.config import Settings
from vts.delivery import contract
from vts.services.egress_guard import is_blocked_address


async def _public_only(host: str, port: int) -> list[str]:
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except UnicodeError as exc:  # not a possible name, e.g. "wiki..example"
        raise socket.gaierror(socket.EAI_NONAME, f"{host} is not a host name") from exc
    addresses = list(dict.fromkeys(str(info[4][0]) for info in found))
    # One private address refuses the name: which of them a connection takes is
    # not for the name's owner to choose.
    if not addresses or any(is_blocked_address(address) for address in addresses):
        raise contract.AddressNotAllowed(f"{host} is not a public address")
    return addresses


def apply_address_policy(settings: Settings) -> None:
    contract.set_address_policy(
        None if settings.delivery_allow_private_addresses else _public_only
    )
