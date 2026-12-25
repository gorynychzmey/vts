# Initial Deployment Guide

This guide describes first-time production deployment of `vts` on a clean Linux server with `podman` and `systemd`.

## 1. Server prerequisites

Install:

- `git`
- `podman`
- `podman-compose` (or `podman compose` plugin)
- `python3`
- `systemd`

Create directories:

```bash
sudo mkdir -p /opt/vts /opt/vts/config /opt/vts/state /srv/vts-data /opt/vts/prompts
sudo chown -R "$USER":"$USER" /opt/vts /srv/vts-data
sudo chmod 700 /opt/vts/state
```

`/opt/vts/state/` holds container-managed secrets the operator should
not edit by hand (HMAC key for the session cookie, auto-generated on
first start). It is mounted read-write into the webapi container; back
it up alongside `/opt/vts/config/vts.env`. Deleting
`/opt/vts/state/session_secret` and restarting the webapi logs out all
users (intended rotation path).

## 1.1 External AI services (required)

Deploy these services separately (they are not built in this repository):

- Whisper ASR webservice
  - image: `ghcr.io/ahmetoner/whisper-asr-webservice:latest`
  - docs: `https://github.com/ahmetoner/whisper-asr-webservice`
- An OpenAI-compatible LLM server. The shipped prompts are tuned for Qwen 3.6
  35B behind a proxy such as LiteLLM; llama.cpp is the API vts was implemented
  against (image `ghcr.io/ggml-org/llama.cpp:server`).
  See [docs/LLM_BACKENDS.md](LLM_BACKENDS.md) for the trade-offs.

`vts` worker calls llama via OpenAI-compatible API and includes a `prepare_llama_model` DAG step to warm up the configured model before summarization.

## 2. Clone and prepare production config

```bash
cd /opt/vts
git clone <YOUR_GITHUB_REPO_URL> .
cp config.yaml /opt/vts/config/config.yaml
cp systemd/vts.env.example /opt/vts/config/vts.env
```

Edit:

- `/opt/vts/config/config.yaml` as the primary runtime config
- `/opt/vts/prompts/*.md` as prompt sources
- `/opt/vts/config/vts.env` only for container image tags and optional explicit overrides

Production note:

- `.env` / `.env.example` are for local `docker/podman compose` usage only and are not required by systemd deployment.

## 3. Bring up Postgres/Redis and initialize DB

```bash
cd /opt/vts
podman compose up -d postgres redis
CONTAINER_ENGINE=podman ./scripts/setup_postgres.sh
```

`scripts/setup_postgres.sh` is idempotent and creates/updates role/database (defaults: `vts` / `vts`),
and installs the `vector` extension.

The Postgres image must ship pgvector 0.7 or newer (`halfvec` is used) — e.g.
`pgvector/pgvector:pg17`, the default in `docker-compose.yml`. Any image that
bundles pgvector works (VectorChord images do too; VTS needs only `vector`). A
stock `postgres:17` image does not have it and the extension step will fail.

**The `vector` extension must be created by a superuser.** Migration
`0014_pgvector_extension` runs `CREATE EXTENSION IF NOT EXISTS vector`, but it
connects as the application role (`vts`), which is not a superuser. If the
extension is missing, every startup fails with:

```
asyncpg.exceptions.InsufficientPrivilegeError: permission denied to create extension "vector"
HINT:  Must be superuser to create this extension.
```

The webapi then crash-loops and a reverse proxy in front of it (Traefik) returns
`502 Bad gateway`, since there is no healthy backend.

`setup_postgres.sh` avoids this by creating the extension as the admin user, so
the migration finds it already present. If you provision the database by other
means (managed Postgres, an existing server, a shared instance), run this once
as a superuser before the first start:

```bash
psql -U postgres -d vts -c 'CREATE EXTENSION IF NOT EXISTS vector'
```

Verify with `\dx` — `vector` should be listed alongside `plpgsql`.

## 4. Image source

Published tags (replace `OWNER` with your GitHub user/org or container registry namespace):

- `ghcr.io/OWNER/vts:<version>`
- `ghcr.io/OWNER/vts:latest`

Set `/opt/vts/config/vts.env`:

```bash
VTS_IMAGE=ghcr.io/OWNER/vts:<version>
```

To enable login (Google, Microsoft Entra ID or a generic OIDC provider such as
Keycloak or Authentik), follow [AUTH.md](AUTH.md); the provider's variables go
into the same `vts.env`.

If you need to rebuild and push images from a build host:

```bash
python -m pytest -q tests
docker login ghcr.io
export CONTAINER_ENGINE=docker
export IMAGE_REPO=ghcr.io/OWNER/vts
export USE_BUILDX=auto
export BUILDX_CACHE_REPO=ghcr.io/OWNER/vts
export BUILDX_CACHE_MODE=max
export APT_MIRROR=http://deb.debian.org/debian
export APT_SECURITY_MIRROR=http://deb.debian.org/debian-security
./build.sh
```

Windows build host note:

- prefer running this from WSL2 with repository located in Linux filesystem (`/home/<user>/...`) for faster Docker build I/O.

If local host cannot run tests because of platform-specific dependency builds (for example Windows + `asyncpg`), run checks inside Linux container:

```bash
docker compose run --rm -v "$(pwd)":/app webapi sh -lc "pip install -r requirements-dev.txt && python -m pytest -q tests"
```

## 5. DB migrations on webapi startup

`webapi` service uses the common image with `VTS_ROLE=webapi` and runs `alembic upgrade head` before starting `uvicorn`.
No separate migration container is required.

Migrations run as the application role (`vts`), not as a superuser, so anything
needing superuser rights must be done out of band — see section 8 for the
versions where that applies. A failing migration aborts startup, and systemd
restarts the unit, so a migration that cannot succeed turns into a crash loop
(and `502 Bad gateway` behind a reverse proxy) rather than a one-off error. In
the pod topology the failure surfaces earlier and more clearly: migrations run
in the `migrate` init container, and a non-zero exit there stops the pod from
starting webapi or worker at all — check it with `sudo podman logs vts-migrate`.

## 6. Install and start systemd units

VTS runs as ONE podman pod (webapi + worker + a run-once migrate init
container), played by a single unit. The manifest and the ConfigMap renderer
live on the host next to the env file:

```bash
sudo cp deploy/vts.yaml /opt/vts/vts.yaml
sudo cp scripts/render-configmap.sh /opt/vts/render-configmap.sh
sudo chmod 755 /opt/vts/render-configmap.sh

sudo cp systemd/vts.service /etc/systemd/system/
sudo cp systemd/vts-webapi-restart.service /etc/systemd/system/
sudo cp systemd/vts-worker-restart.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vts.service
```

`vts.service` re-renders `/opt/vts/vts-configmap.yaml` from `vts.env` on every
start — `podman kube play` has no `--env-file`, only `--configmap`. That
rendered file holds secrets, is written mode 600, and must never be committed.

The two `*-restart.service` units are optional conveniences: they restart a
single container (`sudo systemctl start vts-worker-restart`) without cycling
the whole pod. See `docs/deploy-pod.md`.

### Diarization sidecar (optional)

Only needed if you use the `diarize` option. It is released on its own
`diar-build-X.Y.Z` tag, independently of VTS, so install it whenever you first
need it:

```bash
sudo cp systemd/vts-diarization.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now vts-diarization.service
```

Requires `DIARIZATION_IMAGE` in `/opt/vts/config/vts.env` (see
`systemd/vts.env.example`). `deploy-after-diarization.yml` pulls that exact
reference and restarts this unit, so the unit must exist before the first
diarization deploy — otherwise the deploy fails fast on a missing unit.

**Speaker registry requires sidecar 1.1.0+.** The voice registry (matching
a diarized fragment to a known speaker) calls the sidecar's `POST /embed`
endpoint and reads `embedding_model` off its responses; both were added in
`diar-build-1.1.0`. Against an older sidecar, matching has no signal to
work with — deploy at least `diar-build-1.1.0` before relying on the
speaker registry in production.

## 7. Verify deployment

```bash
sudo systemctl status vts.service --no-pager
sudo podman ps --format "{{.Names}}\t{{.Status}}" | grep '^vts-'
curl -fsS http://127.0.0.1:8080/healthz
curl -fsS http://127.0.0.1:8080/api/version
```

If you installed the diarization sidecar:

```bash
sudo systemctl status vts-diarization.service --no-pager
curl -fsS http://127.0.0.1:9100/health
```

`/healthz` only says that the web API runs. To see which part of the
installation does not work, run the status command in either container:

```bash
sudo podman exec vts-webapi python -m vts.status
```

It prints one JSON object on one line; formatted, with example values:

```json
{"schema": 1, "version": "1.15.9", "at": "2026-01-15T12:00:00+00:00",
 "checks": {
   "database": {"state": "ok", "ms": 21},
   "redis": {"state": "ok", "ms": 2},
   "worker": {"state": "ok", "last_seen": "2026-01-15T11:59:55+00:00",
              "started_at": "2026-01-15T08:00:00+00:00", "phase": "running",
              "version": "1.15.9", "active": 1},
   "asr": {"state": "slow", "ms": 5000},
   "diarization": {"state": "down", "error": "ConnectError", "ms": 3},
   "llm": {"state": "ok", "ms": 9}},
 "queue": {"queued": 3, "running": 1,
           "oldest_queued_at": "2026-01-15T11:40:00+00:00"},
 "runs": {"last_success_at": "2026-01-15T11:30:00+00:00",
          "failed_since_success": 0,
          "active": [{"task": "00000000-0000-0000-0000-000000000001",
                      "status": "running", "step": "transcribe_segments",
                      "step_started_at": "2026-01-15T11:50:00+00:00",
                      "progress": "9f2c51d0a4be"}]},
 "failures": [{"task": "00000000-0000-0000-0000-000000000002",
               "step": "transcribe_segments",
               "at": "2026-01-14T09:00:00+00:00"}],
 "runs_error": null}
```

| State | Meaning |
|---|---|
| `ok` | It answers. For the worker: its last sign of life is at most 60 s old. |
| `starting` | Worker only: it puts interrupted runs right before it takes new ones. After 30 minutes this reads `down`. |
| `slow` | `asr`, `diarization` and `llm` only: no answer within 5 s. Usually the service is busy. |
| `down` | No connection, or an answer that is an error; `error` names its kind. A database or Redis without an answer within 5 s is `down` too. For the worker: no sign of life, or an old one. |
| `unknown` | Cannot be told, for example the worker while Redis is down. |

- `worker` can read `down` during one very long turn of its loop, for example on
  a slow disk; `diarization` reads `down` on an installation without the
  optional diarization sidecar.
- A `started_at` of the worker that is new at every call means that it keeps
  restarting, whatever `state` says. While its starts fail one after another,
  `started_at` stays at the first of them, and `state` becomes `down` after 30
  minutes.
- `queue`, `runs` and `failures` are `null` when `database` is not `ok`. They are
  `null` too when it is `ok` but reading them failed or took more than 5 s;
  `runs_error` then names the kind of error and is `null` otherwise. Take
  `TimeoutError` as slow and any other value as "does not work", for example
  `ProgrammingError` when the tables are missing.
- `oldest_queued_at` is the time of the last change of the queued run whose last
  change is the furthest back. Runs held by the reprocess dialog are left out, so
  it may be `null` while `queued` is above 0.
- `failed_since_success` counts recordings that failed after the last success.
  Failed downloads do not count: usually the link was wrong.
- `progress` changes whenever the run gets on: a step begins or ends, a segment
  is transcribed, a window is summarized. Steps such as the download, the audio
  extraction and the diarization leave it as it is while they run, so take a
  run for stuck only after longer than the longest of them. A run whose `status`
  is `waiting` waits for its turn and does not get on.
- `failures` lists the failed runs of the last 7 days, at most 50.
- The exit code is 0 whatever the states are, so read the object. It is 1, with
  nothing on stdout, when the command itself could not run, for example because
  the settings are invalid or its time was over.
- The checks take at most 15 s, and after 17 s the command ends itself. Set a
  limit in the calling program all the same: a container that does not start
  the command, or a system that stands still, is beyond its reach.
- It transcribes and generates nothing, and it prints no titles, file names,
  addresses or error texts.

Open UI via reverse proxy that injects `X-Forwarded-User`.

## 8. Upgrade notes (manual steps)

Most releases need nothing beyond a new image tag — migrations run at startup.
The versions below are exceptions that require a manual step first.

### 1.3 → 1.4 — pgvector extension (speaker registry)

1.4 introduces the speaker registry (`vts-80i`), which stores voice embeddings
in `vector` columns. Migration `0014_pgvector_extension` enables the extension,
but it runs as the application role (`vts`), which is not a superuser, so on an
existing 1.3 database it fails and **the webapi crash-loops on every start**:

```
asyncpg.exceptions.InsufficientPrivilegeError: permission denied to create extension "vector"
HINT:  Must be superuser to create this extension.
```

While it crash-loops there is no healthy backend, so Traefik answers
`502 Bad gateway` for every request.

**Before deploying 1.4, run once as a superuser against the vts database:**

```bash
# Containerised Postgres (peer auth inside the container):
podman exec -u postgres <postgres-container> psql -d vts \
  -c 'CREATE EXTENSION IF NOT EXISTS vector'

# Or over the network as a superuser role:
psql -h <db-host> -U postgres -d vts -c 'CREATE EXTENSION IF NOT EXISTS vector'
```

Verify, then deploy — the migration becomes a no-op via `IF NOT EXISTS`:

```bash
psql -h <db-host> -U vts -d vts -c '\dx'   # expect: vector
```

Two related prerequisites:

- The Postgres image must ship pgvector ≥ 0.7 (e.g. `pgvector/pgvector:pg17`);
  a stock `postgres:17` cannot install it at all.
- The diarization sidecar must be `diar-build-1.1.0`+ (see section 6).

Fresh installs are not affected: `scripts/setup_postgres.sh` already creates the
extension as the admin user.

If the services are already crash-looping, create the extension and restart:

```bash
sudo systemctl restart vts.service
```

### 1.15.0 → 1.15.1 — kept versions are removed after 60 days

Since 1.15.0 every reprocessing keeps the previous results as a version. From
1.15.1 the worker removes a version 60 days after it was made, and it cannot be
brought back. To keep them longer, set `versions.retention_days` in
`config.yaml` (or `VTS_VERSIONS_RETENTION_DAYS`) **before** the upgrade; `0`
keeps them forever.

The working audio inside these versions is removed whatever the setting, as
soon as the recording has no unfinished run. It is made again from the source
when it is needed.

## 9. Next releases

For commit/deploy rules and release sequence, follow:

- `PROJECT_RULES.md`
- `docs/ARCHITECTURE.md` (build, release, and configuration reference)
