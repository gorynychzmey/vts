"""Push notifications go to public https addresses only (vts-ktsy)."""
from __future__ import annotations

import contextlib
import logging
import socket
import ssl
import threading
import time
import types
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID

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
        public_session(total_s=5).post(f"https://push.example:{listener.getsockname()[1]}/x", timeout=2)
    assert "not a public address" in str(caught.value)
    assert not _reached(listener)


def test_plain_http_is_refused(listener):
    with pytest.raises(requests.exceptions.InvalidSchema):
        public_session(total_s=5).post(f"http://127.0.0.1:{listener.getsockname()[1]}/x", timeout=2)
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
        public_session(total_s=5).post("https://push.example/x", timeout=2)
    assert (lookups, used, names) == (["push.example"], ["93.184.216.34"], ["push.example"])


@pytest.fixture
def push_server(monkeypatch, tmp_path):
    """A real https server on loopback, taken for a public one. `answer` is
    called with each connection once its request has come in."""
    now = datetime.now(timezone.utc)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "push.example")])
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("push.example")]), False)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "server.pem"
    pem.write_bytes(cert.public_bytes(Encoding.PEM) + key.private_bytes(
        Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    listening = socket.create_server(("127.0.0.1", 0))
    over = threading.Event()
    state = types.SimpleNamespace(
        url=f"https://push.example:{listening.getsockname()[1]}/x", cert=str(pem), over=over,
        answer=None, handshake=True)

    def _serve(conn) -> None:
        with contextlib.suppress(OSError), conn:
            if state.handshake:
                conn = context.wrap_socket(conn, server_side=True)
                while b"\r\n\r\n" not in conn.recv(65536):
                    pass
            state.answer(conn)

    def _accept() -> None:
        with contextlib.suppress(OSError):
            while True:
                threading.Thread(target=_serve, args=(listening.accept()[0],), daemon=True).start()

    threading.Thread(target=_accept, daemon=True).start()
    _resolve_to(monkeypatch, "127.0.0.1")
    monkeypatch.setattr(public_http, "is_blocked_address", lambda _address: False)
    for proxy in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(proxy, raising=False)
    yield state
    over.set()
    listening.close()


def _drip(server, start: bytes, piece: bytes):
    """Sends `start`, then `piece` again and again until the test is over."""
    def _answer(conn) -> None:
        conn.sendall(start)
        while not server.over.wait(0.05):
            conn.sendall(piece)
    return _answer


@pytest.mark.parametrize("answer", [
    b"HTTP/1.1 201 Created\r\nContent-Encoding: gzip\r\nContent-Length: 100000000\r\n\r\n\x1f\x8b",
    b"HTTP/1.1 201 Created\r\nTransfer-Encoding: chunked\r\n\r\n",
])
def test_the_body_of_an_answer_is_not_read(push_server, answer):
    """It could unpack to any size, or never end (vts-sgen)."""
    push_server.answer = _drip(push_server, answer, b"1\r\nx\r\n")
    started = time.monotonic()
    with public_session(total_s=20) as session:
        response = session.post(push_server.url, timeout=10, verify=push_server.cert)
    assert (response.status_code, response.content) == (201, b"")
    assert time.monotonic() - started < 5


def test_a_redirect_is_followed_without_reading_its_body(push_server):
    bodies = iter([
        b"HTTP/1.1 307 Moved\r\nLocation: /y\r\nTransfer-Encoding: chunked\r\n\r\n",
        b"HTTP/1.1 201 Created\r\nContent-Length: 0\r\n\r\n",
    ])
    push_server.answer = lambda conn: _drip(push_server, next(bodies), b"1\r\nx\r\n")(conn)
    with public_session(total_s=20) as session:
        assert session.post(push_server.url, timeout=10, verify=push_server.cert).status_code == 201


@pytest.mark.parametrize("handshake, start, piece", [
    (True, b"HTTP/1.1 201 Created\r\nX: ", b"x"),
    (True, b"", b"HTTP/1.1 100 Continue\r\n\r\n"),
    # A TLS record that announces 16 KB and never gets there.
    (False, b"\x16\x03\x03\x40\x00", b"x"),
])
def test_an_answer_that_never_ends_does_not_keep_the_thread(push_server, handshake, start, piece):
    """Every read gets its byte in time, so only the limit for all of it ends
    this (vts-sgen)."""
    push_server.handshake = handshake
    push_server.answer = _drip(push_server, start, piece)
    started = time.monotonic()
    with public_session(total_s=1) as session, pytest.raises(requests.RequestException):
        session.post(push_server.url, timeout=10, verify=push_server.cert)
    assert 0.9 < time.monotonic() - started < 5


def test_a_connection_nobody_accepts_ends_with_the_time_limit(monkeypatch):
    """The socket is not there yet for the limit to close, and there may be
    several addresses to wait for (vts-sgen)."""
    _resolve_to(monkeypatch, "127.0.0.1", "127.0.0.2")
    monkeypatch.setattr(public_http, "is_blocked_address", lambda _address: False)
    waited = []

    def _connect(_address, timeout, **_kwargs):
        waited.append(timeout)
        time.sleep(min(timeout, 3))
        raise TimeoutError("nobody there")

    monkeypatch.setattr("urllib3.util.connection.create_connection", _connect)
    started = time.monotonic()
    with public_session(total_s=0.5) as session, pytest.raises(requests.RequestException):
        session.post("https://push.example/x", timeout=30)
    assert time.monotonic() - started < 2
    assert len(waited) == 1 and waited[0] <= 0.5


def test_a_proxy_that_never_finishes_its_answer_is_left(push_server, monkeypatch):
    push_server.handshake = False
    push_server.answer = _drip(push_server, b"HTTP/1.1 200 OK\r\nX: ", b"x")
    port = push_server.url.rsplit(":", 1)[1].removesuffix("/x")
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{port}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    started = time.monotonic()
    with public_session(total_s=1) as session, pytest.raises(requests.RequestException):
        session.post("https://push.example/x", timeout=10)
    assert 0.9 < time.monotonic() - started < 5


def test_the_limit_keeps_the_way_a_proxy_pool_connects():
    """A SOCKS pool brings its own connection class (it needs PySocks, which is
    not installed here)."""
    class _Socks(public_http.HTTPSConnection):
        def _new_conn(self):
            return "through the proxy"

    class _SocksPool(public_http.HTTPSConnectionPool):
        ConnectionCls = _Socks

    limit = MagicMock(watch=lambda sock: f"limited {sock}")
    pool = public_http._pool_of(public_http._LimitedConnection, limit, _SocksPool)
    assert issubclass(pool, _SocksPool)
    assert pool.ConnectionCls("push.example")._new_conn() == "limited through the proxy"


def test_a_session_whose_time_is_up_connects_to_nothing(listener, monkeypatch):
    _resolve_to(monkeypatch, "127.0.0.1")
    monkeypatch.setattr(public_http, "is_blocked_address", lambda _address: False)
    with public_session(total_s=0.01) as session:
        time.sleep(0.2)
        with pytest.raises(requests.RequestException):
            session.post(f"https://push.example:{listener.getsockname()[1]}/x", timeout=2)
    assert not _reached(listener)


def test_a_closed_session_leaves_no_thread_and_no_socket(push_server):
    push_server.answer = lambda conn: conn.sendall(b"HTTP/1.1 201 Created\r\n\r\n")
    before = {t for t in threading.enumerate() if isinstance(t, threading.Timer)}
    with public_session(total_s=60) as session:
        session.post(push_server.url, timeout=10, verify=push_server.cert)
        assert [t for t in threading.enumerate() if isinstance(t, threading.Timer) and t not in before]
        [watched] = session.get_adapter(push_server.url)._limit._sockets
    assert watched.fileno() == -1
    time.sleep(0.2)
    assert not [t for t in threading.enumerate() if isinstance(t, threading.Timer) and t not in before]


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
