# Live check

`scripts/live_check.py` answers one question about a running VTS server: can a
person still get their transcript? Run it after a release and once a week. It
works from the outside, as a dedicated test user, and removes what it created.

The scenarios in `tests/ui` run against stubs. This one goes through the real
browser, login check, queue, download, speech recognition, language model and
MCP endpoint of the server you point it at.

## What it does

1. Checks that the server answers and that the token belongs to the expected
   test user. It refuses to go on for any other user, and for an administrator.
2. Deletes recordings that a killed earlier run of this script left behind.
3. In a browser: pastes the link into the new-task form, watches the row in
   Processing, opens the recording from the Library, reads the transcript,
   presses Copy, Save and Share, and repeats these on the Summary tab. The
   copied and saved texts must equal the text the API returns.
4. The same with a file, when `VTS_LIVE_CHECK_FILE` is set.
5. Over MCP: `submit_video`, `wait_for_task`, `get_transcript`,
   `get_recording_transcript`, `search_transcripts`, `show_summary`.
6. Deletes the recordings of this run, also after a failure, a timeout, Ctrl+C
   or SIGTERM.

A failed part does not stop the others. A run therefore processes the link
twice, or three times with a file. Choose a short clip (10 to 60 seconds) with
clear speech.

What it does not check: a login through your identity provider (the token
replaces it), the system share sheet (Chromium on Linux has none, so Share is
checked up to its download fallback), and mobile browsers.

## The test user

The user needs an address of its own that nobody signs in with, for example
`live-check@example.com`. Never use a person's account: the script deletes
recordings. With OAuth on, the address has to be admitted by
`oauth_allowed_emails` or `oauth_allowed_domains`; it must not be in
`admin_emails`.

Create the user and its token on the server, with the server's own
configuration, for example inside the application container:

```bash
podman exec <container> python -m vts.cli.create_api_token \
    --user live-check@example.com --name live-check
```

The token is printed once, to stdout, and nothing else is. Put it into a file
only the operator can read. `--rotate` replaces it: the old token of that name
stops working at once. The command refuses an address the allow-list does not
admit, and an administrator.

## Running it

On any machine that reaches the server, from a checkout of this repository:

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
(cd tests/ui && npm ci && npx playwright install chromium)

set -a; . ~/.config/vts-live-check.env; set +a
.venv/bin/python scripts/live_check.py
```

| Variable | |
|---|---|
| `VTS_LIVE_CHECK_URL` | Address of the server: scheme, host and port, no path. Use https: over plain http the token travels unencrypted, and the clipboard cannot be read back. |
| `VTS_LIVE_CHECK_TOKEN` | The test user's API token (`vts_…`). |
| `VTS_LIVE_CHECK_USER` | The address the token must belong to. |
| `VTS_LIVE_CHECK_LINK` | A public link to a short clip with speech. |
| `VTS_LIVE_CHECK_FILE` | Optional: a small audio or video file with speech, uploaded through the form. |
| `VTS_LIVE_CHECK_TIMEOUT` | Optional: seconds for the whole run without the cleanup, 60 to 86400, default 3600. |
| `VTS_LIVE_CHECK_OUTPUT_DIR` | Optional: directory for a screenshot of each failed browser step. Without it none is taken. |
| `VTS_LIVE_CHECK_MCP_PATH` | Optional: the server's `mcp_path`, default `/mcp`. |

If the server runs with `features_donor_clone`, pick a link that no other user
of it has submitted. Such a server copies the finished result instead of
processing the link again; the script notices and exits with 2.

The token is sent to the configured origin only, redirects are not followed
with it, and proxies from the environment are not used. The browser cannot
reach any other host at all. The token does not appear in the output, the
screenshots or the arguments of any process.

## Result

One line per step with its duration. A failed step also says what was expected
and what was seen, and names its screenshot.

| Exit code | Meaning |
|---|---|
| 0 | Everything works. |
| 1 | Broken: a person would not get their transcript, or a recording of the run could not be deleted. |
| 2 | Misconfigured: a variable, the token, the user, the link, Node or Playwright. Nothing is known about the server. |
| 3 | Not finished in time, or interrupted. |

Exit code 3 is not a defect by itself. The step says whether the task was
"still in the queue at position N", "still in the queue behind another
recording", or already running: long recordings of other people may simply be
ahead of it. Run it again later or raise the timeout. The
same answer on an idle server means that the worker is not taking tasks.

Every recording of a run carries a tag `vts-live-check-<random>`. If the script
is killed before its cleanup, the next run deletes that recording once it is
older than the timeout plus ten minutes. Recordings without such a tag are
never touched.

## Once a week

A systemd user timer, for example `~/.config/systemd/user/vts-live-check.service`:

```ini
[Unit]
Description=VTS live check

[Service]
Type=oneshot
WorkingDirectory=%h/vts
EnvironmentFile=%h/.config/vts-live-check.env
ExecStart=%h/vts/.venv/bin/python scripts/live_check.py
TimeoutStartSec=2h
# The cleanup needs up to two minutes after SIGTERM, and Python has to receive
# it: the browser is its child and is stopped by it.
TimeoutStopSec=180
KillMode=mixed
```

and `~/.config/systemd/user/vts-live-check.timer`:

```ini
[Unit]
Description=VTS live check, weekly

[Timer]
OnCalendar=Sun 04:20
RandomizedDelaySec=30min
Persistent=true

[Install]
WantedBy=timers.target
```

```bash
chmod 600 ~/.config/vts-live-check.env
systemctl --user daemon-reload
systemctl --user enable --now vts-live-check.timer
loginctl enable-linger            # so that it runs while you are signed out
journalctl --user -u vts-live-check
```

The scripts have to match the server: an old checkout looks for buttons that a
new release may have moved. If nobody updates the checkout by hand, give the
check one of its own and move it before each run. With
`ExecStartPre=-%h/.local/bin/vts-live-check-checkout` in the unit (the `-` lets
the check run from the last checkout when this step fails):

```bash
#!/bin/bash
set -euo pipefail
cd "$HOME/vts"
version=$(curl -fsS --max-time 20 "${VTS_LIVE_CHECK_URL%/}/api/version" | jq -er .version)
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
git fetch -q --tags origin
git checkout -q --detach "build-$version"
```

A failed unit is what to alert on. Exit code 3 also makes the unit fail, and
that is meant: it needs a look too, because it is either a long queue or a
worker that takes nothing, and a unit that treated it as success would stay
green every week with a dead worker.
