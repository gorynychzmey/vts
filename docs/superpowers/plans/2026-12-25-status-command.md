# Worker heartbeat and status command Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `python -m vts.status` prints which part of an installation does not work.

**Architecture:** The worker leaves a heartbeat in Redis. A new package-level module `vts/status.py` runs independent checks at the same time and merges them into one JSON object. Queries and probes live in `vts/services/system_status.py`, the heartbeat in `vts/services/worker_heartbeat.py`.

**Tech Stack:** asyncio, redis-py, SQLAlchemy async, httpx. No new dependency, no migration.

**Spec:** `docs/superpowers/specs/2026-12-25-status-command-design.md`

## Global Constraints

- Times and limits, verbatim from the spec: heartbeat at most every 10 s; worker `down` after 60 s; `starting` at most 30 minutes; 5 s per check; 15 s for the command; failures 7 days, at most 50.
- Key: `{settings.redis_prefix}worker:heartbeat`, no expiry.
- The output never holds an exception text, title, file name, URL or user name.
- `/healthz` and the logic of `WorkerPool` do not change.
- stdout holds the JSON object only; everything else goes to stderr.
- All times are ISO 8601 in UTC.
- Tests run on a database of their own: `VTS_TEST_DATABASE_URL`, never `vts_test` of another session.
- Version 1.15.9 in the same commit as the last code change.

## Review Focus

- Redis away: `redis` is `down`, `worker` is `unknown`, not `down`. (Task 2)
- A heartbeat that is no JSON or lacks fields, e.g. after a downgrade: `worker` is `unknown`, the command still prints. (Task 2)
- A host name that does not resolve, or DNS that hangs: the command still ends within 15 s. (Task 4)
- A database password in the exception of a failed connection: not in stdout or stderr. (Task 4)
- An empty installation without a single run: `last_success_at` null, counts 0, no error. (Task 3)

---

### Task 1: Worker heartbeat

**Files:**
- Create: `vts/services/worker_heartbeat.py`
- Modify: `vts/worker/main.py` (`worker_loop` only)
- Test: `tests/test_worker_heartbeat.py`

**Interfaces:**
- Produces:
  - `HEARTBEAT_EVERY_S = 10.0`, `def heartbeat_key(prefix: str) -> str`
  - `class WorkerHeartbeat: def __init__(self, redis, prefix: str, *, clock=time.monotonic)`
  - `async def beat(self, phase: str, active: int) -> None`
  - `async def starting(self) -> None` (beats `starting` until cancelled)

- [ ] **Step 1: Write the failing tests** (fake Redis with an async `set` that records calls; `clock` injected)

```python
await hb.beat("running", 2)
key, raw = redis.sets[-1]
value = json.loads(raw)
assert key == "vts:worker:heartbeat"
assert set(value) == {"at", "started_at", "phase", "version", "active"}
assert (value["phase"], value["active"], value["version"]) == ("running", 2, __version__)
```

  - `test_beats_at_most_every_ten_seconds`: beats at clock 0, 9.9, 10 → 2 writes.
  - `test_a_new_phase_is_written_at_once`: `starting` at 0, `running` at 1 → 2 writes.
  - `test_started_at_stays_the_same`: equal in both writes.
  - `test_an_error_of_redis_is_not_raised`: `set` raises `RedisConnectionError`, then `ResponseError`; `beat` returns, and the next beat after 10 s writes again.

- [ ] **Step 2: Run them, expect** `ModuleNotFoundError: vts.services.worker_heartbeat`

Run: `python -m pytest tests/test_worker_heartbeat.py -v`

- [ ] **Step 3: Implement `vts/services/worker_heartbeat.py`**

Write through `ask()` of `vts/services/redis_outage.py` (it waits 2 s at most and reports outages once). Errors other than `OUTAGE_ERRORS` are caught here and logged once per process at WARNING. `CancelledError` is not caught.

- [ ] **Step 4: Write the failing tests of the loop**, with the real `worker_loop` as in `tests/test_worker_redis_outage.py` (`_worker`, `_Redis`)

  - `test_the_loop_beats_starting_during_recovery`: `recover_pending_tasks` patched to wait on an event; the key reads `starting`, and after the event `running`.
  - `test_a_stuck_loop_goes_silent`: `WorkerPool.tick` patched to block after the first turn; with `HEARTBEAT_EVERY_S` patched to 0.05, the number of writes does not grow during 0.5 s.
  - `test_the_heartbeat_comes_back_after_an_outage`.
  - The existing test on the number of warnings during an outage passes unchanged.

- [ ] **Step 5: Wire it into `worker_loop`**

`starting()` runs as a task from before `recover_pending_tasks` until just before `while True`, is cancelled and awaited there, and also in `finally`. Inside the loop, `await heartbeat.beat("running", pool.active_count)` right after `wakeup.clear()`.

- [ ] **Step 6: Run** `python -m pytest tests/test_worker_heartbeat.py tests/test_worker_redis_outage.py tests/test_worker_shutdown.py tests/test_worker_pool.py -q`, expect all to pass

- [ ] **Step 7: Commit** `feat: the worker leaves a heartbeat in Redis (vts-sf93.11)`

### Task 2: Checks of the services

**Files:**
- Create: `vts/services/system_status.py`
- Test: `tests/test_system_status_checks.py`

**Interfaces:**
- Consumes: `heartbeat_key` from Task 1
- Produces:
  - `CHECK_TIMEOUT_S = 5.0`, `WORKER_SILENT_S = 60`, `WORKER_STARTING_S = 1800`
  - `async def check_http(url: str, *, headers: dict[str, str] | None = None) -> dict`
  - `def backend_probes(settings) -> dict[str, tuple[str, dict[str, str]]]` (name → URL, headers)
  - `async def check_redis_and_worker(redis, prefix: str, *, now: datetime) -> tuple[dict, dict]`

- [ ] **Step 1: Write the failing tests** (HTTP against a real local `asyncio.start_server`)

| Test | Situation | Expected |
|---|---|---|
| `test_http_ok` | 200, and 404 | `state` `ok`, integer `ms` |
| `test_http_refused` | closed port | `down`, `error` `ConnectError` |
| `test_http_silent` | accepts, never answers (timeout patched to 0.2) | `slow` |
| `test_http_error_answers` | 500, 503, 401, 403 | `down`, `error` `HTTP 500` etc. |
| `test_http_no_route_in_time` | connection itself times out | `down`, `ConnectTimeout` |
| `test_backend_probes` | default settings, `llm_api_key="k"` | asr `<whisper_url>/`, diarization `<diarization_url>/health`, llm `<llm_url>/models` with `Authorization: Bearer k` |
| `test_worker_ok` / `_silent` | heartbeat 59 s / 61 s old | `ok` / `down`, both with `last_seen` |
| `test_worker_starting` / `_too_long` | phase `starting`, started 29 / 31 min ago, fresh beat | `starting` / `down` |
| `test_worker_never_seen` | no key | `down`, `last_seen` null |
| `test_worker_unreadable` | `b"x"`, `b"[]"`, `b"{}"` | `unknown` |
| `test_redis_away` | `get` raises `RedisConnectionError` | redis `down`, worker `unknown` |

Redirects are not followed and count as an answer (`ok`). Trailing slashes of the configured URLs do not double.

- [ ] **Step 2: Run, expect** `ModuleNotFoundError`
- [ ] **Step 3: Implement.** Use `make_redis` without its retry for this one-shot use only if the 5 s limit cannot be kept otherwise.
- [ ] **Step 4: Run, expect all to pass**
- [ ] **Step 5: Commit** `feat: checks of Redis, the worker and the backends (vts-sf93.11)`

### Task 3: Queue, runs and failures

**Files:**
- Modify: `vts/services/system_status.py`
- Test: `tests/test_system_status_runs.py`

**Interfaces:**
- Produces: `async def read_runs(session: AsyncSession, *, now: datetime) -> dict` with exactly the keys `queue`, `runs`, `failures` in the shape of the spec

- [ ] **Step 1: Write the failing tests** on the test database

  - `test_empty_installation`: `queue == {"queued": 0, "running": 0, "oldest_queued_at": None}`, `runs == {"last_success_at": None, "failed_since_success": 0, "active": []}`, `failures == []`.
  - `test_failed_since_success`: recording A failed before the last success, B failed twice after it, C once after it, D after it in the step `download` → 2.
  - `test_a_failure_without_a_failed_step_counts`: time from `tasks.updated_at`, `step` null.
  - `test_failures_are_limited`: 51 failures now and one 8 days old → 50, newest first, the old one missing.
  - `test_progress_changes_when_the_run_gets_on`: the value differs after a new `AsrSegment`, after `summary_progress` changes, after a step completes; it is equal when nothing changed.
  - `test_nothing_of_the_content_is_in_the_answer`: `source_title`, `source_url`, `error_message`, step `message`, segment `text` and `username` all hold `MARKER`; `"MARKER" not in json.dumps(answer)`.

- [ ] **Step 2: Run, expect** `ImportError: read_runs`
- [ ] **Step 3: Implement `read_runs`**

  - Success: status `completed` or `archived`; its time is the newest `steps.finished_at` of the run.
  - Failure: status `failed`; its step is the failed step with the newest `finished_at`; time from there, else `tasks.updated_at`.
  - Recordings are told apart by `coalesce(recording_id, tasks.id)`.
  - Active: status `running` or `waiting`; step is the one that reads `running`, else null.
  - `progress`: the first 12 hex digits of SHA-256 over the names, statuses and attempts of the steps, the number of segments of the run, and `summary_progress`.
  - Only columns are selected, no whole rows. The number of queries does not depend on the number of runs.

- [ ] **Step 4: Run, expect all to pass**
- [ ] **Step 5: Commit** `feat: queue, progress and failures for the status command (vts-sf93.11)`

### Task 4: The command

**Files:**
- Create: `vts/status.py`
- Modify: `vts/__init__.py` (1.15.9), `docs/INITIAL_DEPLOYMENT.md` (section 7, "Verify deployment"), `docs/ARCHITECTURE.md` (heartbeat key, one paragraph)
- Test: `tests/test_status_command.py`

**Interfaces:**
- Consumes: everything produced by Tasks 2 and 3
- Produces: `async def collect(settings) -> dict`, `def main() -> None`, `COMMAND_TIMEOUT_S = 15.0`

- [ ] **Step 1: Write the failing tests**

  - `test_the_command_prints_one_object`: subprocess `python -m vts.status` against the test database, all other addresses closed ports: exit code 0, `json.loads(stdout)`, `schema == 1`, `set(checks) == {"database","redis","worker","asr","diarization","llm"}`, database `ok`, asr `down`.
  - `test_database_away`: closed port and password `s3cretpw` in the URL: exit code 0, database `down`, `queue`, `runs` and `failures` null, `s3cretpw` in neither stdout nor stderr.
  - `test_one_broken_check_does_not_stop_the_others`: `read_runs` raises `RuntimeError("MARKER")`: database `ok`, the three parts null, no `MARKER`.
  - `test_checks_run_at_the_same_time`: four silent services with the limit patched to 0.5 → `collect` takes less than 1.5 s.
  - `test_a_hanging_lookup_does_not_hold_the_command`: `socket.getaddrinfo` patched, in the child process, to sleep 60 s: the process ends within 16 s with a full object.

- [ ] **Step 2: Run, expect** `No module named vts.status`
- [ ] **Step 3: Implement**

A check that did not end in its 5 s reads `slow` for a backend and `down` for database and Redis. When the 15 s are over, open checks read `unknown` and the object is printed anyway. End the process with `os._exit(0)` after flushing stdout: a lookup in a thread would otherwise keep it alive. Logging goes to stderr at level ERROR without tracebacks; do not call `configure_logging()`, it writes to stdout.

- [ ] **Step 4: Run, expect all to pass**
- [ ] **Step 5: Docs.** Show the command in the pod (`podman exec vts-webapi python -m vts.status`) with placeholder values, the states and what each means. Raise the version to 1.15.9.
- [ ] **Step 6: Run the whole suite,** including `tests/ui`, on databases of its own. Expect no failure.
- [ ] **Step 7: Commit** `feat: python -m vts.status says what does not work (vts-sf93.11)`

### After the tasks

Final review of the branch, then the image is built locally and the command run in the box on the test VM, with each service stopped in turn, before the merge. The release tag needs a separate permission.
