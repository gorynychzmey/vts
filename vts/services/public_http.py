"""An HTTP session for addresses a user supplied: https and public hosts only.

`egress_guard` closes private space for a whole process, which the worker and
the web app cannot do: they talk to neighbours there. This closes it for one
`requests` session (vts-ktsy). The check is made on the address the connection
is about to use, so neither a name that resolves differently a moment later nor
a redirect gets past it.

The server is not trusted either (vts-sgen). Its answer is the status and the
headers: the body is not read, and may be of any size once unpacked. And the
session as a whole has a time limit; `timeout=` limits a single read, which a
server that sends byte by byte never meets.

An HTTPS proxy from the environment is honoured; what may be reached through it
is then the proxy's decision.
"""
from __future__ import annotations

import contextlib
import ipaddress
import socket
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import requests
from requests.adapters import BaseAdapter, HTTPAdapter
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool

from vts.services.egress_guard import BlockedAddress, is_blocked_address


class _TimeLimit:
    """Breaks the connections of a session once its time is up, whatever the
    thread using them waits for. It holds a second descriptor of each socket:
    the first one moves into the TLS layer."""

    def __init__(self, seconds: float) -> None:
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self._over = False
        self._deadline = time.monotonic() + seconds
        self._timer = threading.Timer(seconds, self._end)
        self._timer.daemon = True
        self._timer.start()

    def for_connecting(self, wanted: Any) -> float:
        """The timeout for a connection about to be made: `wanted`, or what is
        left. `watch` gets the socket only once it is connected."""
        left = self._deadline - time.monotonic()
        if self._over or left <= 0:
            raise TimeoutError("the time for this session is over")
        return min(wanted, left) if isinstance(wanted, int | float) else left

    def watch(self, sock: socket.socket) -> socket.socket:
        with self._lock:
            if not self._over:
                self._sockets.append(sock.dup())
                return sock
        sock.close()
        raise TimeoutError("the time for this session is over")

    def _end(self) -> None:
        with self._lock:
            self._over = True
            for sock in self._sockets:
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        self._timer.cancel()
        with self._lock:
            self._over = True
            for sock in self._sockets:
                sock.close()
            self._sockets.clear()


class _LimitedConnection(HTTPSConnection):
    limit: _TimeLimit

    def _new_conn(self) -> socket.socket:
        self.timeout = self.limit.for_connecting(self.timeout)
        return self.limit.watch(super()._new_conn())


class _PublicConnection(_LimitedConnection):
    def _new_conn(self) -> socket.socket:
        name = self._dns_host
        found = socket.getaddrinfo(name, self.port, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(str(info[4][0]) for info in found))
        if not addresses or any(is_blocked_address(address) for address in addresses):
            raise BlockedAddress(f"{name} is not a public address")
        failure: Exception | None = None
        try:
            for address in addresses:
                # The checked address itself, not a second lookup of the name.
                # The certificate is checked against the name, put back below.
                self._dns_host = address
                try:
                    return super()._new_conn()
                except Exception as exc:  # noqa: BLE001 - try the next address
                    failure = exc
        finally:
            self._dns_host = name
        assert failure is not None
        raise failure


def _pool_of(
    connection: type[_LimitedConnection], limit: _TimeLimit,
    base: type[HTTPSConnectionPool] = HTTPSConnectionPool,
) -> type[HTTPSConnectionPool]:
    """`base` with its connections made by `connection`; what a SOCKS pool's
    own connections do stays."""
    kinds = (connection,) if issubclass(connection, base.ConnectionCls) else (connection, base.ConnectionCls)
    limited = type(connection.__name__, kinds, {"limit": limit})
    return type("_Pool", (base,), {"ConnectionCls": limited})


class _PublicAdapter(HTTPAdapter):
    def __init__(self, limit: _TimeLimit) -> None:
        self._limit = limit
        super().__init__()

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            "https": _pool_of(_PublicConnection, self._limit),
        }

    def proxy_manager_for(self, proxy: str, **kwargs: Any) -> Any:
        known = proxy in self.proxy_manager
        manager = super().proxy_manager_for(proxy, **kwargs)
        if not known:
            pool = manager.pool_classes_by_scheme["https"]
            manager.pool_classes_by_scheme = {"https": _pool_of(_LimitedConnection, self._limit, pool)}
        return manager

    def send(self, request: Any, stream: bool = False, *args: Any, **kwargs: Any) -> requests.Response:
        response = super().send(request, True, *args, **kwargs)
        # Read by nobody from here on, requests' own redirect handling included.
        response.raw.close()
        response._content = b""
        response._content_consumed = True  # type: ignore[attr-defined]
        return response

    def close(self) -> None:
        self._limit.close()
        super().close()


class _Refuse(BaseAdapter):
    def send(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        raise requests.exceptions.InvalidSchema("only https is allowed", request=request)

    def close(self) -> None:
        return None


def public_session(*, total_s: float) -> requests.Session:
    """Usable for `total_s` seconds from now. Not cut short: the lookup of a
    name, and connecting to a proxy, which its operator chose and which may
    have several addresses. Close it."""
    session = requests.Session()
    session.mount("https://", _PublicAdapter(_TimeLimit(total_s)))
    session.mount("http://", _Refuse())
    return session


def is_public_https_url(url: str) -> bool:
    """What can be said without a lookup: https, a host, and not a private
    address or this machine's own name. The session checks the rest."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
        parts.port  # noqa: B018 - raises on a bad port
    except ValueError:
        return False
    if parts.scheme != "https" or not host or parts.username is not None:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        # "2130706433" and "127.1" are addresses to the resolver, though not
        # to ipaddress; no real name ends in a number.
        return not host.rsplit(".", 1)[-1].isdigit() and not host.lower().startswith("0x")
    return not is_blocked_address(host)
