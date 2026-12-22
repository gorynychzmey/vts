"""The browser part of the live check sends its token to one origin only.

Playwright repeats a header it was told to add when the request is redirected,
to whatever host the redirect names (seen with 1.61). The browser is therefore
started unable to resolve anything but the server under test. Skipped where the
UI verifier's Playwright is not installed.
"""
from __future__ import annotations

import http.server
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "vts_secret-of-the-test-user"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not (ROOT / "tests/ui/node_modules/playwright").exists(),
    reason="node or the Playwright of tests/ui is not installed",
)


@pytest.fixture
def servers():
    """A VTS stand-in whose page is redirected to a stranger in every way, and
    two strangers: another port of the same host, and another name."""
    seen: dict[str, list[tuple[str, str | None]]] = {"base": [], "stranger": []}
    stranger_port = 0

    class Handler(http.server.BaseHTTPRequestHandler):
        name = ""

        def do_GET(self):  # noqa: N802
            seen[self.name].append((self.path, self.headers.get("Authorization")))
            if self.name == "stranger" or self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    b"<button>Create task</button><input id=url><img src=/same-host><img src=/other-name>"
                    b"<script>new EventSource('/same-host-events')</script>"
                    + f"<img src=http://localhost:{stranger_port}/direct>".encode()
                )
                return
            host = "localhost" if self.path == "/other-name" else "127.0.0.1"
            self.send_response(302)
            self.send_header("Location", f"http://{host}:{stranger_port}{self.path}")
            self.end_headers()

        def log_message(self, *_):
            pass

    running = {}
    for name in ("stranger", "base"):
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), type(name, (Handler,), {"name": name}))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running[name] = server
        stranger_port = stranger_port or server.server_address[1]
    yield f"http://127.0.0.1:{running['base'].server_address[1]}", seen
    for server in running.values():
        server.shutdown()
        server.server_close()


def test_the_token_reaches_the_server_and_nobody_else(servers):
    base, seen = servers
    order = {"base": base, "token": TOKEN, "marker": "m", "label": "UI", "link": "https://example.com/v",
             "file": None, "timeoutMs": 1000, "outputDir": None}
    child = subprocess.Popen(
        ["node", str(ROOT / "scripts/live_check_ui.mjs")], text=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    child.stdin.write(json.dumps(order))
    child.stdin.close()
    child.stdin = None  # communicate() below must not touch it again
    ways_out = {"/same-host", "/other-name", "/same-host-events"}
    until = time.monotonic() + 30
    while not ways_out <= {path for path, _ in seen["base"]} and time.monotonic() < until:
        time.sleep(0.1)
    time.sleep(2)  # the redirects would be followed within milliseconds
    child.terminate()
    out, err = child.communicate(timeout=30)

    # The page was opened with the token, and tried every way out.
    assert ("/", f"Bearer {TOKEN}") in seen["base"], out + err
    assert ways_out <= {path for path, _ in seen["base"]}
    assert seen["stranger"] == []
    assert TOKEN not in out + err
