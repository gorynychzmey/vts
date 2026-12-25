# Worker heartbeat and `python -m vts.status` (vts-sf93.11)

Status: approved 2026-12-25.

## Why

`/healthz` answers `ok` whatever is broken, and a dead worker looks like a long queue. Whoever
operates an installation needs one command that says which part does not work. Scripts and
monitoring read its output; it holds nothing about the content of recordings.

Not an HTTP endpoint: a command needs no login and exposes nothing. `/healthz` stays as it is,
because probes rely on it.

## Worker heartbeat

The worker writes `{redis_prefix}worker:heartbeat`, at most every 10 s, as JSON: `at`,
`started_at`, `phase`, `version`, `active` (number of runs held). The key does not expire, so a
reader can say since when the worker is silent.

- `phase` is `starting` during the recovery before the main loop, which may take many minutes, and
  `running` once the first turn of the loop is through.
- From the main loop on, only the loop itself writes it: a stuck loop goes silent, also in its first
  turn.
- `started_at` is the start of the worker. If the heartbeat it finds has the phase `starting` and is
  at most 60 s old, the worker before it died while starting, and it takes over that `started_at`:
  the 30 minutes below count from the first of a chain of failed starts.
- A Redis outage never disturbs the loop and adds no log lines of its own.

## The command

One JSON object on stdout, exit code 0 whenever it could be built, whatever the state is.

    {"schema": 1, "version": "1.15.9", "at": "...",
     "checks": {
       "database":    {"state": "ok", "ms": 4},
       "redis":       {"state": "ok", "ms": 1},
       "worker":      {"state": "ok", "last_seen": "...", "started_at": "...",
                       "phase": "running", "version": "1.15.9", "active": 1},
       "asr":         {"state": "slow", "ms": 5000},
       "diarization": {"state": "down", "ms": 3, "error": "ConnectError"},
       "llm":         {"state": "ok", "ms": 9}},
     "queue": {"queued": 3, "running": 1, "oldest_queued_at": "..."},
     "runs": {"last_success_at": "...", "failed_since_success": 0,
              "active": [{"task": "<uuid>", "status": "running", "step": "transcribe_segments",
                          "step_started_at": "...", "progress": "9f2c51d0a4be"}]},
     "failures": [{"task": "<uuid>", "step": "transcribe_segments", "at": "..."}],
     "runs_error": null}

- States: `ok`, `starting` (worker only), `slow` (backends only; no answer in time: usually busy),
  `down` (no connection or an error answer; a database or Redis that does not answer in time too),
  `unknown` (cannot be told).
- `queue`, `runs` and `failures` are null when `database` is not `ok`, and also when it is but
  reading them failed or took more than 5 s. `runs_error` tells the second case: null, or the class
  name of the error, `TimeoutError` when the time was over. A reader treats `TimeoutError` as slow
  and any other value than null as "does not work".
- `oldest_queued_at`: the time of the last change of the row (`updated_at`) that is the furthest
  back among the queued runs. Runs held by the reprocess dialog are left out, so it may be null while
  `queued` is above 0.
- All checks run at the same time, 5 s each, all together at most 15 s. That is a timer of the event
  loop. A thread ends the process after 17 s if imports or blocking code hold it: exit code 1,
  `vts.status: TimeoutError` on stderr, nothing on stdout. A caller still sets a limit of its own.
- Backends get one cheap GET. Nothing is transcribed or generated.
- `worker`: `unknown` when Redis does not answer; `down` without a heartbeat or when it is older than
  60 s; `starting` in that phase, for at most 30 minutes after `started_at`, then `down`. It can read
  `down` during one very long turn of the loop. A `started_at` that is new at every call means that
  the worker keeps restarting, whatever `state` says.
- `diarization` reads `down` where the optional sidecar is not installed.
- `failed_since_success`: different recordings whose run reads failed and failed after the last
  success. Failures of the step `download` do not count: a wrong link is no fault of the installation.
- Success: a completed run, or an archived one with a finished `pack_window_notes` step and no step
  failed, running or pending; its time is the newest time a step of it finished.
- `progress`: an opaque value that changes whenever the run gets on (a step begins or ends, a
  segment is transcribed, a window is summarized). The reader compares it with the one before.
  Steps such as download, audio extraction and diarization write nothing while they run, so a
  reader's limit must be longer than the longest of them. A run that reads `waiting` waits for its
  lane and does not get on.
- `failures`: runs that read failed now and failed in the last 7 days, newest first, at most 50.
  `step` may be null.
- No error texts, titles, file names or URLs. An error is the class name of the exception or
  `HTTP <code>`, because texts can quote a password or a file name.
