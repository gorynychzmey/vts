"""Push notifications go to public https addresses only (vts-ktsy)."""
from __future__ import annotations

import logging
import socket
import threading
import time
import types
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
import requests

from vts.core.config import Settings
from vts.services import public_http, push
from vts.services.egress_guard import is_blocked_address
from vts.services.public_http import is_public_https_url, public_session


@pytest.mark.parametrize("url", [
    "http://push.example/x", "https://127.0.0.1/x", "https://10.0.0.5:4000/x", "https://[::1]/x", "https://[::]/x",
    "https://[::ffff:10.0.0.1]/x", "https://169.254.169.254/x", "https://localhost/x", "https://localhost./x",
    "https://a.localhost/x", "https://2130706433/x", "https://127.1/x", "https://0x7f000001/x",
    "https://user@push.example/x", "https:///xxxxxxxx", "https://push.example:bad/x", "file:///etc/passwd",
])
def test_an_address_that_is_not_public_https_is_refused(url):
    assert is_public_https_url(url) is False


@pytest.mark.parametrize("url", [
    "https://fcm.googleapis.com/fcm/send/abc:DEF", "https://updates.push.services.mozilla.com/wpush/v2/x",
    "https://web.push.apple.com/abc", "https://wns2-par02p.notify.windows.com/w/?token=x", "https://8.8.8.8/x",
])
def test_the_push_services_of_the_browsers_are_accepted(url):
    assert is_public_https_url(url) is True


@pytest.mark.parametrize("address, blocked", [
    ("64:ff9b::a00:1", True), ("64:ff9b::808:808", False), ("::", True), ("255.255.255.255", True),
    ("224.0.0.1", True), ("ff02::1", True), ("::1", True), ("::7f00:1", True),
    ("2002:7f00:1::", True), ("64:ff9b:1::a00:1", True), ("fec0::1", True), ("::ffff:8.8.8.8", False),
    ("::ffff:0:10.0.0.1", True), ("2001:0:4136:e378::1", True), ("2001:4860:4860::8888", False),
    ("2a00:1450:4001:81b::200a", False),
])
def test_addresses_that_lead_inside_by_another_spelling(address, blocked):
    assert is_blocked_address(address) is blocked


@pytest.fixture
def listener():
    """A neighbour on loopback that notes every connection."""
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(0.5)
    yield server
    server.close()


def _reached(server: socket.socket) -> bool:
    try:
        server.accept()[0].close()
        return True
    except TimeoutError:
        return False


def _resolve_to(monkeypatch, *addresses: str) -> None:
    def _lookup(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

    monkeypatch.setattr(public_http.socket, "getaddrinfo", _lookup)


@pytest.mark.parametrize("addresses", [["127.0.0.1"], ["93.184.216.34", "127.0.0.1"]])
def test_a_name_that_leads_inside_is_not_connected_to(monkeypatch, listener, addresses):
    _resolve_to(monkeypatch, *addresses)
    with pytest.raises(requests.ConnectionError) as caught:
        public_session().post(f"https://push.example:{listener.getsockname()[1]}/x", timeout=2)
    assert "not a public address" in str(caught.value)
    assert not _reached(listener)


def test_plain_http_is_refused(listener):
    with pytest.raises(requests.exceptions.InvalidSchema):
        public_session().post(f"http://127.0.0.1:{listener.getsockname()[1]}/x", timeout=2)
    assert not _reached(listener)


def test_a_public_name_is_reached_by_the_checked_address_under_its_own_name(monkeypatch):
    """The lookup is made once, and TLS still names the host."""
    lookups, used, names = [], [], []
    _resolve_to(monkeypatch, "93.184.216.34")
    once = public_http.socket.getaddrinfo
    monkeypatch.setattr(public_http.socket, "getaddrinfo", lambda *a, **k: lookups.append(a[0]) or once(*a, **k))

    def _connect(address, *args, **kwargs):
        used.append(address[0])
        return MagicMock()

    def _wrap(sock, *args, **kwargs):
        names.append(kwargs.get("server_hostname"))
        raise OSError("far enough")

    monkeypatch.setattr("urllib3.util.connection.create_connection", _connect)
    monkeypatch.setattr("urllib3.connection._ssl_wrap_socket_and_match_hostname", _wrap)
    with pytest.raises(requests.ConnectionError):
        public_session().post("https://push.example/x", timeout=2)
    assert (lookups, used, names) == (["push.example"], ["93.184.216.34"], ["push.example"])


def test_the_push_sender_uses_that_session(monkeypatch):
    sent = {}
    monkeypatch.setattr(push, "webpush", lambda **kwargs: sent.update(kwargs) or types.SimpleNamespace(status_code=201))
    push._send_sync({"endpoint": "https://push.example/x"}, "{}", "k", "mailto:a@b.c")
    assert isinstance(sent["requests_session"].get_adapter("https://push.example"), public_http._PublicAdapter)
    assert sent["timeout"] <= 60


@pytest.mark.asyncio
async def test_the_secret_address_stays_out_of_the_log(monkeypatch, caplog):
    endpoint = "https://push.example/send/SECRET"
    monkeypatch.setattr(push, "list_subscriptions", AsyncMock(
        return_value=[types.SimpleNamespace(endpoint=endpoint, p256dh="k", auth="a")]))
    session = MagicMock(execute=AsyncMock(), commit=AsyncMock())
    settings = Settings(vapid_public_key="p", vapid_private_key="k", vapid_subject="mailto:a@b.c")

    for failure in (
        requests.ConnectionError(f"Max retries exceeded with url: {endpoint}"),
        push.WebPushException(f"gone {endpoint}", response=types.SimpleNamespace(status_code=410, text="")),
        push.WebPushException(f"no {endpoint}", response=types.SimpleNamespace(status_code=500, text="")),
    ):
        monkeypatch.setattr(push, "_send_sync", MagicMock(side_effect=failure))
        with caplog.at_level(logging.INFO):
            await push.notify_user(session, settings, uuid.uuid4(), {})
    assert caplog.text.count("push.example") == 3
    assert "SECRET" not in caplog.text


@pytest.mark.asyncio
async def test_subscribing_an_inner_address_is_refused(authed_app, client):
    body = {"endpoint": "https://10.0.0.5:4000/x", "p256dh": "k", "auth": "a"}
    assert (await client.post("/api/push/subscribe", json=body)).status_code == 422


def _subscriptions(monkeypatch, *endpoints):
    monkeypatch.setattr(push, "list_subscriptions", AsyncMock(
        return_value=[types.SimpleNamespace(endpoint=e, p256dh="k", auth="a") for e in endpoints]))
    session = MagicMock(execute=AsyncMock(), commit=AsyncMock())
    return session, Settings(vapid_public_key="p", vapid_private_key="k", vapid_subject="mailto:a@b.c")


@pytest.mark.asyncio
async def test_a_stored_address_that_cannot_be_used_is_dropped_and_the_others_get_theirs(monkeypatch):
    bad, inner, good = "https://[bad/xxxx", "http://10.0.0.5/x", "https://push.example/x"
    session, settings = _subscriptions(monkeypatch, bad, inner, good)
    sent = []
    monkeypatch.setattr(push, "_send_sync", lambda info, *rest: sent.append(info["endpoint"]))
    await push.notify_user(session, settings, uuid.uuid4(), {})
    assert sent == [good]
    dropped = session.execute.await_args.args[0].compile().params
    assert list(dropped.values()) == [[bad, inner]]


@pytest.mark.asyncio
async def test_a_push_server_that_never_finishes_does_not_hold_the_run(monkeypatch):
    session, settings = _subscriptions(
        monkeypatch, *(f"https://slow.example/{n}" for n in range(6)), "https://push.example/x")
    done, sent = threading.Event(), []

    def _send(info, *rest):
        if "slow" in info["endpoint"]:
            done.wait(20)
        else:
            sent.append(info["endpoint"])

    monkeypatch.setattr(push, "_send_sync", _send)
    monkeypatch.setattr(push, "_SEND_DEADLINE_S", 0.2)
    try:
        started = time.monotonic()
        await push.notify_user(session, settings, uuid.uuid4(), {})
        # One deadline for all, and the threads of the worker's other work are free.
        assert time.monotonic() - started < 1
        assert not [t for t in threading.enumerate() if t.name.startswith("asyncio_")]
    finally:
        done.set()
    assert sent == ["https://push.example/x"]


def test_unreadable_headers_do_not_put_the_address_into_the_log():
    assert not logging.getLogger("urllib3.connection").isEnabledFor(logging.WARNING)
