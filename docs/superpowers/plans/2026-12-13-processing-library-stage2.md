# Processing and Library tabs, compact rows, "New" — Stage 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Split the main screen into **Processing** (the active queue) and **Library** (every recording), both as two-line rows that open the recording page and never expand. Add a per-owner "New" mark with an "Only new" filter. Show the run history ("About processing") on the recording page. Make Archive a recording-level action.

**Architecture:** Backend first. Task 0 fixes the state a run deletion leaves behind (carried from Stage 1). Deleting a run then becomes the user's "Cancel processing", with the spec's cancel cases. Three server-side pieces follow: a server-side Processing filter keyed on a status flag, `recordings.seen_at` and `recordings.archived_at` (migrations 0042/0043) with their endpoints, and a run-history reader. The list UI then swaps the expanding cards for row renderers in a new classic script, `list-rows.js`, which keeps `.task`, `data-task-id` and `_runtime` so the live-event patchers keep working. The recording page gains the run history and the recording-level actions. Last, the card code goes, guarded by a check that every global the recording page uses still exists.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, pytest on real Postgres; build-less frontend (classic scripts for the lists, ES modules under `vts/static/js/record/`), Playwright UI scenarios in `tests/ui`.

**Spec:** `docs/superpowers/specs/2026-12-13-processing-library-reprocess-design.md` (decisions 1–7, 16, the Archive and Delete builder's calls, "New" state). Builds on Stage 1 (`docs/superpowers/plans/2026-12-13-recording-owns-content-stage1.md`, done at `fbc9ec5`). Stage 3 (reprocess dialog, versions, lock) is out of scope.

## Global Constraints

- Python tests: `VTS_TEST_DATABASE_URL=postgresql+asyncpg://vts:vts@localhost:5432/vts_test_6ybt .venv/bin/python -m pytest …` from `/home/victor/dev/vts.worktrees/6ybt`. Use the branch database only. Before a full run, check `pgrep -af "python -m pytest"`.
- UI tests: full suite `node tests/ui/run.mjs`. A single scenario needs a fork wrapper kept in the session scratchpad, because `scenario-child.mjs` calls `process.send`. Every UI task ends with the FULL suite green.
- Before writing 0042, `alembic heads` must print `0041_recordings_options`. Migrations: `0042_recordings_seen_at`, `0043_recordings_archived_at`. Each one downgrades cleanly.
- Status semantics live only in `vts/services/task_status.py` and reach the browser through `status_flags()` → `statusPred`. No status literal lists in JS (vts-c2n).
- The Processing set is exactly {queued, running, waiting, paused, awaiting_input, failed} (spec decision 1).
- "New" is per owner. An `as_user` request never marks a recording seen; impersonation means `user.requested_by != user.acting_as`.
- Frontend:
  - List code is classic scripts. The recording page is ES modules: siblings never import `../record.js`, and every new `record/*.js` gets an import-map line in `index.html`.
  - Scripts have no `defer`, so DOM read by `getElementById` at load must come before the `<script>` tags.
  - `applyI18n` sets `textContent`, so a label on an icon button goes in an inner `<span data-i18n>`.
- Every new string exists in `vts/static/i18n/{en,ru,de}.js`. Light and dark themes. Phone width 375 px with no horizontal scroll.
- Keep the DOM ids `view-tasks` and `main-tab-tasks`, `data-view="tasks"` and the `vts.mainView` values. Only the labels change ("Tasks" → "Processing").
- Stage 3 owns reprocessing: the record menu keeps "Restart summary" and "Apply a prompt…" unchanged here.
- JSON columns are reassigned, never mutated in place.
- No version bump and no tag in any task: one release follows Stage 3. Public repo: no private infrastructure anywhere, English in git, `git add <paths>` only.

## Review Focus

1. **A recording's page opened while its run is still processing** (Processing rows open `/r/{id}` early). Expected: the recording still arrives in the Library as "New". Pinned in Task 3 (server refuses to mark a `processing` recording seen) and Task 9 (the page marks seen only once the state is not `processing`).
2. **An older failed run next to a newer run of the same recording.** Expected: Processing shows only the newest run ("a failed task stays until reprocessed"). Pinned in Task 2.
3. **Archive pressed while a run is in progress.** Expected: refused with 409 and no file touched. Pinned in Task 4.
4. **The last row on screen leaves Processing through a live status event while page 2 is loaded.** Expected: the rows below stay reachable and the empty state does not show wrongly. Pinned in Task 6.
5. **Locale switch with rows on screen.** Expected: row action labels ("Pause", "Resolve voices (N)", "Retry") follow the language, and icon buttons keep their icons. Pinned in Task 6.

---

### Task 0: Deleting an active newest run sets the recording's state (carried Ruling 6)

**Files:**
- Modify: `vts/api/_helpers/recordings.py` (new `cancel_and_delete_run`, used by both delete paths), `vts/services/recording_state.py` (pure rule), `vts/api/routers/tasks.py:~742-760` (delete loop), `vts/mcp/tools_registry/tasks.py:~238` (legacy delete branch).
- Test: `tests/test_delete_run_vs_recording.py`.

**Interfaces:**
- Produces: `state_after_deleting_run(*, was_active: bool, is_newest: bool, deleted_is_pointer: bool, pointer_status: TaskStatus | None, archived_complete: bool) -> RecordingState | None` in `vts/services/recording_state.py`. `None` means unchanged.
- Produces: `async def cancel_and_delete_run(session: AsyncSession, repo: Repo, task: Task) -> Path | None`. It records `was_active = not task_status.is_finished(task.status)` BEFORE `repo.cancel_run_before_delete(task)` (that call sets `canceled`, after which the run looks finished), applies the rule while `recording.source_task_id` is still intact, then calls `delete_task`. HTTP `DELETE /api/tasks` and the MCP legacy branch call it in place of their own `cancel_run_before_delete` + `delete_task` pairs.
- Rule, verbatim from the re-review:
  - Finished run, or not the newest run → state unchanged.
  - Active newest run, and `source_task_id` names another run P:
    - P completed → `complete`.
    - P failed or canceled → `incomplete`.
    - P archived → `complete` if the recording has its results (`_archived_is_complete` over the recording's paths, `prompt_results` and P's options), else `incomplete`.
  - Active newest run, and the pointer is this run or NULL → `incomplete`.
  - The no-content case is unaffected: the recording is deleted.
  - P in any other status → unchanged.

- [ ] **Step 1: Write the failing tests.**
  - `test_deleting_an_active_first_run_with_content_leaves_the_recording_incomplete`: `_first_run(listed=True)`, status set to `running`, state `processing`. After DELETE the recording exists, its state is `incomplete`, and `listed_at` is unchanged.
  - Rewrite `test_deleting_a_running_run_cancels_it_and_leaves_the_recording_state` (line ~255) as `test_deleting_a_running_run_cancels_it_and_restores_the_current_runs_state`. Same setup (first run completed and current, second run running). Assert `recording.state == RecordingState.complete` and keep the single-cancel-key assertion.
  - `test_deleting_the_active_current_run_leaves_the_recording_incomplete`: second run current (`current=True`) then set to `running`. After DELETE, state is `incomplete`.
  - `test_deleting_an_active_newest_run_follows_the_pointer_run` parametrized over P status: `failed` → `incomplete`; `canceled` → `incomplete`; `archived` with transcript and summary present and options `{"language": "ru"}` → `complete`.
  - Unit test `test_state_after_deleting_run_table` over `state_after_deleting_run`: the five rows above plus `(was_active=False, …) → None` and `(is_newest=False, …) → None`.
- [ ] **Step 2: Run them.** `…pytest tests/test_delete_run_vs_recording.py -v`. Expected: the new ones FAIL; the renamed one fails on `processing != complete`.
- [ ] **Step 3: Implement** the pure rule and `cancel_and_delete_run`, then switch both delete paths to it.
- [ ] **Step 4: Run** `tests/test_delete_run_vs_recording.py tests/test_recording_state.py tests/mcp`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: deleting an active newest run settles the recording's state (vts-6ybt)`.

### Task 1: Nothing finished disappears — `listed_at` on a cancel with text and on completion

**Files:**
- Modify: `vts/api/_helpers/recordings.py` (`delete_task`'s "no content" test), `vts/db/repo.py` (`list_partial_recording`, `ensure_listed`, `_sync_recording_state`).
- Test: `tests/test_delete_run_vs_recording.py`, `tests/test_recording_state.py`.

**Interfaces:**
- Consumes: `cancel_and_delete_run` (Task 0).
- Produces: `async def recording_has_partial_content(session: AsyncSession, recording: Recording) -> bool`. True when `recording.transcript_path` is set or an `AsrSegment` row has this `recording_id`. Media alone does NOT count: an upload's source file sits in `media/audio.original.*` from the moment the task is created, so counting media would turn every cancelled upload into an "incomplete" row and break cancel case 1. This keeps Stage 1's meaning of "left nothing" (no text).
- Produces: `Repo.ensure_listed(recording: Recording) -> None` sets `listed_at = utcnow()` when it is NULL and touches nothing else. `Repo.list_partial_recording(recording)` calls `ensure_listed` and sets `state = incomplete`.
- Produces: when `_sync_recording_state` moves a recording to `complete`, it also stamps `listed_at = COALESCE(listed_at, now())` in the same UPDATE. A download-only run (transcript off) has no text and was never listed. Once it leaves Processing it would show nowhere: the spec's first anti-goal. The backfill for existing rows is in migration 0042 (Task 3).
- `delete_task` deletes the recording only when it is not listed AND has no other run AND `recording_has_partial_content` is False (spec cancel case 1). When it is unlisted with partial content, it calls `list_partial_recording` and keeps the recording and its files (cancel case 2). Cancel case 3 (a reprocessing run restores the previous version) is Stage 3.
- What the user clicks: "Cancel processing" on the recording page (Task 9) is `DELETE /api/tasks {"task_ids": [run]}`. No new endpoint.

- [ ] **Step 1: Write the failing tests.**
  - `test_cancelling_a_new_run_with_asr_segments_lists_it_as_incomplete`: unlisted first run, running, 3 segments, `media/audio.original.m4a` on disk. After DELETE the recording exists with `listed_at is not None` and `state == incomplete`; the tree is exactly `["media/audio.original.m4a"]`, the segment count is 3, and there are zero runs.
  - `test_cancelling_a_new_upload_with_only_media_removes_it_everywhere`: unlisted, queued, `media/audio.original.m4a` only. Zero recordings and zero tasks, the directory is gone, and `GET /api/recordings` total is 0.
  - `test_deleting_a_failed_unlisted_run_with_segments_keeps_it_listed`: status `failed`. The recording is kept, listed and `incomplete`.
  - `test_a_cancelled_partial_recording_appears_in_the_library`: `GET /api/recordings` → `total == 1` and `items[0]["state"] == "incomplete"`.
  - `test_a_completed_run_without_text_is_listed`: a run with options `{"transcript": False}` and no transcript, moved to `completed` through `repo.set_task_status`. `listed_at is not None` and `state == complete`.
  - `test_readers_of_a_listed_recording_without_text_answer_cleanly`: `GET /api/recordings/{id}`, `/transcript`, `/entries` and `/speakers` answer 200 or 404, never 500; the MCP `get_recording_transcript` returns an error text, not an exception.
  - No existing expectation flips: `test_deleting_an_empty_first_run_removes_its_recording` (a `download.part` and no text) stays as it is.
- [ ] **Step 2: Run them.** Expected: FAIL (the recording is deleted today).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_delete_run_vs_recording.py tests/test_recordings.py tests/test_recordings_filters.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: nothing finished disappears — cancelled-with-text and textless completed recordings are listed (vts-6ybt)`.

### Task 2: The Processing set and its server-side list

**Files:**
- Modify: `vts/services/task_status.py`, `vts/static/status-predicates.js`, `vts/db/repo.py` (`list_tasks_page`, `count_tasks_page`), `vts/api/routers/tasks.py` (`list_tasks`, `count_tasks`), `vts/api/schemas.py` + `vts/api/_helpers/serialization.py` (`unresolved_voices`).
- Test: `tests/test_processing_list.py` (new), `tests/test_task_status*.py` (the flags map), `tests/ui/scenarios/status-predicates.mjs` (mirror).

**Interfaces:**
- Produces: `PROCESSING_STATUSES = {queued, running, waiting, paused, awaiting_input, failed}`, `in_processing(status: TaskStatus) -> bool`, and the flag `"in_processing"` in `status_flags()`. JS: `statusPred.inProcessing(s)`.
- Produces: `list_tasks_page(..., processing: bool = False)` and the same on `count_tasks_page`. When True the query adds `Task.status IN PROCESSING_STATUSES`, `Task.recording_id IS NOT NULL`, and "no newer run of the same recording": `NOT EXISTS` a task with the same `recording_id` and a greater `(created_at, id)`. A legacy task without a recording has no page to open, so a Processing row would be a dead end. It stays reachable through `view=all` and MCP. Order and cursors are unchanged (newest first).
- Produces: `GET /api/tasks?view=processing` and `GET /api/tasks/count?view=processing`, with `view: Literal["all", "processing"] = "all"`. `view=processing` always goes through `list_tasks_page`, never the unfiltered `list_tasks_for_user` branch. The other filters (`q`, dates, `source_type`, tags) still apply. `view=all` is the current behaviour, so MCP `list_tasks` and `get_status` are unchanged.
- Produces: `TaskOut.unresolved_voices: int | None` and the same on `TaskCompactOut`. Set only for `status == awaiting_input and awaiting_step == "match_speakers"`: the count of `recording_speakers_view(...)["speakers"]` rows with `name is None and not is_noise`. Everything else gets None. Only waiting rows pay this cost.

- [ ] **Step 1: Write the failing tests.**
  - `test_processing_lists_only_processing_statuses`: one task per `TaskStatus` value. The ids returned by `view=processing` have exactly the statuses {queued, running, waiting, paused, awaiting_input, failed}.
  - `test_processing_excludes_tasks_without_a_recording`: a failed task with `recording_id = None` is not returned.
  - `test_processing_hides_a_failed_run_once_a_newer_run_exists`: the first run failed, a second run (`create_task_for_recording`) is queued. Only the second run is returned.
  - `test_processing_count_matches_the_list`: `/api/tasks/count?view=processing` → `{"total": 6}` for the fixture above.
  - `test_default_view_lists_every_status`: 9 tasks.
  - `test_status_flags_carry_in_processing`: `{s: f["in_processing"] for s, f in status_flags().items()}` equals the exact 9-entry dict.
  - `test_awaiting_task_reports_unresolved_voices`: monkeypatch `recording_speakers_view` to return speakers `[{"name": None, "is_noise": False}, {"name": "Anna", "is_noise": False}, {"name": None, "is_noise": True}, {"name": None, "is_noise": False}]`. The value is `2`; a running task in the same response has `None`.
  - UI `status-predicates.mjs`: the mirrored map gains `in_processing`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new file, `tests/test_list_tasks_page_repo.py tests/test_list_tasks_pagination_api.py tests/mcp`, and `status-predicates.mjs`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: the Processing set and a server-side Processing list (vts-6ybt)`.

### Task 3: "New" — `recordings.seen_at`, the seen endpoint and the "Only new" filter

**Files:**
- Create: `alembic/versions/0042_recordings_seen_at.py` (`down_revision = "0041_recordings_options"`).
- Modify: `vts/db/models.py` (`Recording.seen_at`), `vts/db/repo.py` (`RecordingFilters.only_new`, `_apply_recording_filters`, `mark_recording_seen`, `mark_recording_new`), `vts/api/routers/recordings.py` (list param, new route), `vts/api/schemas.py` (`RecordingOut.seen_at`).
- Test: `tests/test_recording_seen.py` (new), including the migration test, modelled on Stage 1's migration tests.

**Interfaces:**
- Column `recordings.seen_at TIMESTAMPTZ NULL`. Two backfills, in this order:
  1. List the finished recordings Task 1 would have listed: `listed_at = COALESCE(updated_at, created_at)` where `listed_at IS NULL` and either `state = 'complete'` or the recording's `source_task_id` run (else newest run) has status `completed` or `archived`.
  2. `UPDATE recordings SET seen_at = listed_at WHERE listed_at IS NOT NULL`.

  Unlisted recordings stay NULL, so they arrive as New when they finish. Log both counts.
- `Repo.mark_recording_seen(recording: Recording) -> bool` sets `seen_at = utcnow()` only when it is NULL and `recording.state != processing`. Returns whether it is set afterwards.
- `Repo.mark_recording_new(recording: Recording) -> None` sets `seen_at = None`. This is the hook Stage 3 calls when a reprocessing run completes; Stage 2 has no caller besides tests.
- `POST /api/recordings/{recording_id}/seen` → `{"seen_at": "<iso>" | null}`. Under impersonation (`requested_by != acting_as`) it changes nothing and answers with the current value. 404 for another user's recording.
- `GET /api/recordings?only_new=true` → `RecordingFilters(only_new=True)` → `Recording.seen_at IS NULL`. The count and the MCP tool share it.
- `RecordingOut.seen_at: datetime | None`.

- [ ] **Step 1: Write the failing tests.**
  - `test_opening_marks_seen_once`: the first POST sets `seen_at`; a second POST returns the same timestamp.
  - `test_as_user_does_not_mark_seen`: an admin client with `?as_user=<owner>` gets `{"seen_at": None}` and the DB value stays NULL.
  - `test_processing_recording_is_not_marked_seen`: state `processing` → `{"seen_at": None}`.
  - `test_only_new_filter_lists_and_counts_unseen`: 3 listed recordings, 1 seen → `len(items) == 2` and `total == 2`.
  - `test_mark_recording_new_clears_seen_at`.
  - `test_seen_of_another_users_recording_is_404`.
  - Migration:
    - A listed recording → `seen_at == listed_at`.
    - An unlisted `processing` recording → `listed_at` and `seen_at` NULL.
    - An unlisted recording whose run is `completed` (download only) → listed and seen.
    - An unlisted recording whose run is `failed` → stays unlisted.
    - Downgrade drops only `seen_at`; the listing backfill stays, because downgrading never hides a recording. Then upgrade again.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new file plus `tests/test_recordings.py tests/test_recordings_filters.py tests/mcp`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: recordings are New until their owner opens them; Only-new filter (vts-6ybt)`.

### Task 4: Archive is a recording action

**Files:**
- Create: `alembic/versions/0043_recordings_archived_at.py`.
- Modify: `vts/db/models.py` (`Recording.archived_at`), `vts/api/_helpers/artifact_store.py` (split out `archive_artifact_dir`), `vts/api/_helpers/recordings.py` (`archive_recording`), `vts/api/routers/recordings.py` (new route, `_serialize`), `vts/api/routers/tasks.py` (`archive_tasks` delegates), `vts/api/schemas.py`.
- Test: `tests/test_recording_archive.py` (new); `tests/test_archive_keeps_recording.py` stays green.

**Interfaces:**
- Column `recordings.archived_at TIMESTAMPTZ NULL`. Backfill: when the recording's `source_task_id` task, else its newest run, has status `archived`, set `archived_at` to that task's `updated_at`.
- `archive_artifact_dir(artifact_dir: str, recording: Any | None) -> None` holds the body of today's `_archive_task_artifacts`, including the keep list and the `logs/task.log` rewrite. `_archive_task_artifacts(task, recording)` becomes a one-line wrapper over it.
- `async def archive_recording(session: AsyncSession, repo: Repo, recording: Recording) -> str` returns `"archived"`, or `"in_progress"` when any run's status is in {queued, running, waiting, paused}; then nothing changes. Otherwise it:
  - strips the directory (`asyncio.to_thread`);
  - sets `archived_at` if it is NULL; repeat calls are no-ops that still return `"archived"`;
  - moves every run in {completed, failed, awaiting_input} to `archived` through `repo.set_task_status`, so the state sync runs and the run leaves Processing;
  - calls `repo.ensure_listed(recording)` (Task 1): an archived recording leaves Processing, so it must be in the Library even without text.

  It works for a recording with no runs.
- `POST /api/recordings/{recording_id}/archive` → 200 `{"status": "archived"}`, 409 `{"detail": "A run of this recording is still in progress."}`, 404 for another user's recording.
- `POST /api/tasks/archive`: a task WITH a recording goes through `archive_recording`, and its result stays `"archived"`. The `cannot_archive:<status>` results and the legacy path for a task without a recording are unchanged.
- `RecordingOut.archived_at: datetime | None` and `RecordingOut.can_reprocess: bool = has_media and archived_at is None`. `can_reprocess` is the Stage 3 marker; nothing reads it in Stage 2.

- [ ] **Step 1: Write the failing tests.**
  - `test_archive_recording_removes_media_keeps_text`: the tree after is exactly `["logs/task.log", "outputs/summary.md", "outputs/transcript.txt"]` (use the `_seed_files` shape, with the recording's paths pointing at them).
  - `test_archive_recording_without_a_run`: 200, and `archived_at` is set.
  - `test_archive_refuses_while_a_run_is_in_progress`: run `running` → 409, the tree is unchanged and `archived_at` is NULL.
  - `test_archive_marks_finished_runs_archived`: completed + failed runs → both `archived`, and `view=processing` returns no ids for this recording.
  - `test_task_archive_delegates_to_the_recording`: `POST /api/tasks/archive` → `{"<id>": "archived"}` and `recording.archived_at` is set.
  - `test_archive_is_idempotent`.
  - `test_archiving_an_unlisted_failed_run_lists_the_recording`: no text, run failed → `listed_at is not None` and the run is `archived`.
  - `test_archived_recording_stays_listed`: `GET /api/recordings` returns it with `archived_at` set, `has_media is False` and `can_reprocess is False`.
  - Migration: backfill from an archived source task; a recording whose newest run is archived and whose pointer is NULL; downgrade, then upgrade again.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new file, `tests/test_archive_keeps_recording.py tests/test_media_retention.py tests/test_recordings.py tests/mcp`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: archive is a recording action; works without a task (vts-6ybt)`.

### Task 5: Readers for the rows and the run history

**Files:**
- Modify: `vts/api/routers/recordings.py` (new route; the list fills `speaker_names`), `vts/api/schemas.py`.
- Test: `tests/test_recording_runs.py` (new).

**Interfaces:**
- `GET /api/recordings/{recording_id}/runs` → `list[TaskOut]`: every run, newest first, from `Repo.tasks_for_recording`, serialized by `serialize_task` with steps. 404 for another user's recording; `[]` when there are no runs.
- `RecordingOut.speaker_names: list[str] = []`. The list endpoint fills it from `Repo.speaker_names_for_recordings` (one query per page); single reads leave it `[]`.

- [ ] **Step 1: Write the failing tests.** `test_runs_lists_every_run_newest_first_with_steps` (2 runs, ids in order, `steps` non-empty for the run that has a step); `test_runs_of_a_recording_without_runs_is_empty`; `test_runs_of_another_users_recording_is_404`; `test_list_carries_speaker_names` (bindings Anna and Boris → `["Anna", "Boris"]`).
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new file plus `tests/test_recordings.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: run history and speaker names for the recording rows (vts-6ybt)`.

### Task 6: The Processing tab — two-line rows

**Files:**
- Create: `vts/static/js/list-rows.js` (classic script, loaded right after `task-cards.js`).
- Modify: `vts/static/index.html` (tab label, `#task-row-template`, script tag), `vts/static/js/task-cards.js` (the list loaders render rows and pass `view=processing`; `renderTaskRuntime` delegates for rows), `vts/static/js/live-updates.js` (`patchTaskStatus` drops a row that leaves Processing), `vts/static/js/task-actions.js` (row removal shares `removeTask`'s "last row → reload" path), `vts/static/styles.css`, `vts/static/i18n/{en,ru,de}.js`, `vts/static/js/record/header.js` (back-link label).
- Test: `tests/ui/scenarios/processing-rows.mjs` (new), plus the scenario changes in the table below.

**Interfaces:**
- Consumes: `view=processing` and `unresolved_voices` (Task 2); `statusPred.inProcessing`.
- Produces (globals): `renderTaskRow(task) -> HTMLElement`, `renderTaskRowRuntime(rowEl) -> void`, `recordingPageHref(id: string, { from }: { from?: "library" }) -> string` (`buildPath("/r/" + id)` plus `?from=library` when asked).
- Row root: `<article class="task list-row" data-task-id>`, carrying `_runtime = createRuntime(task)` and `_elements = {statusEl, titleLink, actionBtn, stateEl, progressFill, progressText}`. `findTaskEl`, the SSE patchers and `registerRuntimeView` keep working on it, and `renderTaskRuntime(el)` calls `renderTaskRowRuntime(el)` for `.list-row`.
- Line 1: status dot, then the title as `<a class="list-row-link" href=recordingPageHref(id) target="_blank" rel="opener">`. The row is a stretched link: `::after` with `inset: 0`, never a transform. Then the one action button, sitting above the link. The action is chosen by precedence:
  - `canPause` (queued, running, waiting) → Pause (`pauseTask`).
  - paused → Resume (`resumeTask`).
  - awaiting_input with `awaiting_step == "match_speakers"` → "Resolve voices (N)" (`record.resolve_voices` with `{n: unresolved_voices}`; `action.resolve_voices` when it is null or 0) → `openVoiceDialog(id, true)`.
  - failed → "Retry" (`resumeTask`; failed is resumable).
- Line 2:
  - queued: the status text with the queue position, as `setTaskStatusAppearance` words it.
  - running and waiting: `step.line` ("Step N of M · step") plus a thin overall bar and its percentage from `computeOverallProgress`.
  - paused: "Paused · " + `step.line`.
  - awaiting_input: `record.waiting_voices`.
  - failed: `resolveFailureMessage(runtime)`.
- Card-only paths must be safe on rows, because the card code stays until Task 10:
  - `appendStreamingText` and `bumpStreamingChars` return when `taskEl._elements[panelKey]` is absent.
  - The `loadSpeakerPanel` calls in `live-updates.js` (~line 159) and `voice-resolution.js` (~line 238, after a voice-dialog save) are skipped for a `.list-row`.
  - `refreshTaskInPlace` also copies `task.unresolved_voices` into `runtime.unresolvedVoices`.
- A row whose status becomes `awaiting_input` by event calls `refreshTaskInPlace`, which is how N reaches "Resolve voices (N)".
- Rows entering Processing by event: `insertTaskRowInOrder(task) -> boolean` (global in `list-rows.js`). A `task_status` event with an in-Processing status, for a task not on screen, fetches `/api/tasks/{id}`:
  - newer than the head cursor → the existing "New tasks ↑" banner;
  - inside the loaded `(tail, head)` range → inserted at its `(created_at, id)` place (e.g. "Restart summary" sends an old completed task back to `queued`);
  - older than the tail → ignored; the next page brings it.
- Live: when `patchTaskStatus` gets a status with `!statusPred.inProcessing(status)`, the row is removed through the same path `removeTask` uses (cursors updated; reload when it was the last row). On `completed` the library's existing lookup still runs. Order (newest first), cursor paging, the "New tasks ↑" banner and the existing filters (name, dates, source type, tags) stay as they are (spec: "keep search by name").
- New i18n keys (en / ru / de):
  - `main_tabs.processing`: "Processing" / "Обработка" / "Verarbeitung". Replaces the label of `#main-tab-tasks`.
  - `record.back_processing`: "← Processing" / "← Обработка" / "← Verarbeitung".
  - `action.retry`: "Retry" / "Повторить" / "Erneut versuchen".
  - `record.waiting_voices`: "Waiting for voice labels" / "Ждёт разметки голосов" / "Wartet auf Stimmzuordnung".
  - `processing.empty`: "Nothing is being processed. Finished recordings are in the Library." / "Сейчас ничего не обрабатывается. Готовые записи — в Библиотеке." / "Gerade wird nichts verarbeitet. Fertige Aufnahmen sind in der Bibliothek."
  - `processing.paused_line`: "Paused · {line}" / "Пауза · {line}" / "Pausiert · {line}".

- [ ] **Step 1: Write the failing scenario** `processing-rows.mjs`, with stubbed `/api/tasks?view=processing`:
  - (a) The request carries `view=processing`.
  - (b) Each row is one `.list-row`, no `.task-body` exists, and the row's height is at most 72 px at 1100 px width.
  - (c) The action per status: running "Pause"; paused "Resume"; awaiting_input with `unresolved_voices: 2` "Resolve voices (2)" in en; failed "Retry". Completed tasks are never requested.
  - (d) The title link has `href="/r/<id>"`, `target="_blank"` and `rel="opener"`; clicking the row body outside the button opens the link, and clicking the button does not.
  - (e) A `task_status` event with `completed` removes the row.
  - (f) Review Focus 4: page 2 loaded and the first page's last visible row completes → the rows below are still present and `#task-empty` stays hidden.
  - (g) Review Focus 5: switch the locale to de → the paused row reads "Fortsetzen" and the button still holds its `<svg>`.
  - (h) An SSE reconnect keeps the rows and their order (replaces `sse-reconnect-keeps-cards-open`).
  - (h2) On a running row, `transcript_segment`, `step` and `task_status: awaiting_input` events raise no `pageerror`. After `awaiting_input` the button reads "Resolve voices (3)" (stubbed `unresolved_voices: 3` on the re-read). Saving the voice dialog opened from the row raises no `pageerror`.
  - (h3) A `task_status: queued` event for an older task inside the loaded range inserts its row between its neighbours by `created_at`.
  - (i) 375 px width: `document.documentElement.scrollWidth <= 375`.
  - (j) Dark theme: the line-2 text contrast is at least 4.5.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement**, then work through the scenario table below for the task list.
- [ ] **Step 4: Run** the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: Processing tab with two-line rows (vts-6ybt)`.

**Scenario dispositions (task list).** "Port → Task N" means: delete here and add the listed assertion to that task's scenario. "Rewrite" keeps the file and its intent on the new surface. Run any scenario not listed as it is; fix selectors only where row markup broke them.

| Scenario | Disposition |
|---|---|
| `about-dialog-live-steps`, `about-dialog-redesign`, `task-about-dialog`, `multi-file-about` | Port → Task 8 (`record-about-processing.mjs`): live step status, the parameter table with yes/no icons and prompt names, source-files line |
| `review-batch2-geometry` | Keep the parts not about the About dialog; port its About geometry → Task 8 |
| `record-entry-links` | Drop the About-dialog title-link part; the row link part becomes `processing-rows` (d) |
| `log-timestamps-local` | Port → Task 8 (the log in About processing) |
| `speaker-noise-exclusive`, `speaker-panel-creates-person`, `speaker-panel-live-sse`, `resolve-completed-capability` | Port → Task 9 (the voice dialog opened by "Edit voices…") |
| `resolve-save-keeps-card-open`, `sse-reconnect-keeps-cards-open`, `task-menu-anchoring`, `task-menu-not-covered`, `task-toolbar-fits-card`, `task-card-tooltip-clipping`, `task-card-delete-deletes-recording` | Delete (the surface is gone; delete coverage is `record-actions.mjs`, Task 9) |
| `capabilities-refresh` | Delete if `record-actions.mjs` asserts the restart entry follows `capabilities`; else add that assertion there |
| `prompt-result-tabs`, `summary-tab-not-duplicated`, `subtitles-toggle`, `transcript-prose-font`, `tabs-scroll-affordance`, `api-errors-read-as-sentences` (tab part) | Delete each assertion a `record-*` scenario already makes; port the rest to `/r/{id}` with `record-stub.mjs` |
| `card-and-form-compaction` | Rewrite: card half → row height (form half unchanged) |
| `dialog-tooltip-on-open` | Rewrite: open a dialog from the header menu |
| `keyboard-escape-and-focus-return` | Rewrite: Escape closes the record page ⋮ and the header burger; focus returns |
| `light-theme-secondary-text-contrast` | Rewrite: measure row line 2 and the record page tabs |
| `menu-icons-and-button-states` | Rewrite: header half unchanged; button-state half → the row action button |
| `menu-panel-gutter`, `review-small-css-defects` (menu part), `restart-dialog`, `share-dialog` | Rewrite against the record page ⋮ menu / Share |
| `tooltip-i18n-texts`, `tooltip-not-sticky` | Rewrite against the row action button |
| `voice-resolution-dialog`, `voice-save-shows-progress` | Rewrite: open from the row's "Resolve voices (N)" |
| `task-delete-empties-list`, `task-list-position-kept` | Rewrite: a row leaving Processing through a live event (same invariants) |
| `tags-on-cards` (task half), `task-player-link-affordance` | Rewrite: rows show tags read-only; the title is the `/r/{id}` link; a non-http `source_url` is never a link |
| `empty-states-say-what-happened` | Update the Processing empty text to `processing.empty` |

### Task 7: The Library tab — rows, "New", "Only new"

**Files:**
- Modify: `vts/static/js/list-rows.js` (`renderRecordingRow`), `vts/static/js/library.js` (render rows; drop `recordingAsTask`/`buildLibraryCard`; the `only_new` param; the chip drop on open), `vts/static/index.html` (`#recording-row-template`, the `#library-only-new` checkbox inside the library filters), `vts/static/styles.css`, i18n.
- Test: `tests/ui/scenarios/library-rows.mjs` (new) and the dispositions below.

**Interfaces:**
- Consumes: `seen_at`, `archived_at`, `speaker_names`, `only_new` (Tasks 3–5).
- Produces: `renderRecordingRow(recording) -> HTMLElement`. The root is `<article class="task list-row" data-recording-id data-source-task-id?>`, with no `data-task-id`, as today, and `_recording = recording`.
- Line 1: title link (`recordingPageHref(id, {from: "library"})`, `target="_blank"`, `rel="opener"`, stretched), then the `New` chip when `seen_at === null`. No action button.
- Line 2, joined with " · " (`.list-row-meta`):
  - date: `recorded_at || listed_at`, as `toLocaleDateString()`;
  - `formatDuration(duration_sec)`;
  - speaker names: the first 3, then `+N`;
  - one note: `library.state_processing` | `library.state_incomplete` | `library.state_archived`. `archived_at` takes precedence over the state.

  Tag chips (`buildTagChip`) follow line 2. The `library.detached` ("task deleted") note goes away: rows carry no task actions, and the spec forbids that note when runs exist.
- Clicking a row link drops its New chip locally when `!state.actingAs` and the state is not `processing`. Under "Only new" the row stays until the next load.
- `#library-only-new` adds `only_new=true` to the list and the count. It counts as an active filter (clear button, `library.no_matches`, count wording).
- New i18n keys (en / ru / de):
  - `library.new`: "New" / "Новое" / "Neu"
  - `library.only_new`: "Only new" / "Только новые" / "Nur neue"
  - `library.state_archived`: "archived" / "в архиве" / "archiviert"
  - `library.more_speakers`: "+{n}"

- [ ] **Step 1: Write the failing scenario** `library-rows.mjs`:
  - (a) Rows have no `.task-body`, and each is at most 72 px tall.
  - (b) An unseen row shows "New"; a seen one does not.
  - (c) Line 2 of a recording with 125 s, speakers ["Anna", "Boris", "Clara", "Dan"] and state `incomplete` contains "2:05", "Anna, Boris, Clara +1" and "incomplete".
  - (d) A recording with `source_task_id: null` never shows "task deleted".
  - (e) `archived_at` set → "archived".
  - (f) Checking "Only new" sends `only_new=true` on both the list and the count, and shows the clear button.
  - (g) The link is `/r/<id>?from=library`, and clicking it drops the chip.
  - (h) With `state.actingAs` set, clicking keeps the chip.
  - (i) 375 px: no horizontal scroll.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement**, then the dispositions:
  - `library-card-reads-recording`, `recording-about-table`: delete (the page reads by recording; the recording's About is the page's side column).
  - `library-detached-recording`: rewrite. The row opens the page and no "task deleted" note shows; archive moved to the page.
  - `main-tabs-library`: rewrite with the labels "Processing" / "Library" and rows.
  - `library-follows-delete-and-user-switch`: rewrite the delete half. A delete made elsewhere arrives through the event the scenario uses today; the user-switch half is unchanged.
  - `tags-on-cards` (library half): read-only tags on rows.
  - Every other `#library-list` scenario: run it; fix selectors only.
- [ ] **Step 4: Run** the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: Library rows with New mark and Only-new filter (vts-6ybt)`.

### Task 8: "About processing" on the recording page

**Files:**
- Create: `vts/static/js/record/runs.js` (ES module; add its import-map line in `index.html`).
- Modify:
  - `vts/static/js/record/load.js` (`loadRuns`); `vts/static/js/record.js` (ctx.runs; `refresh()` re-reads runs too; mount);
  - `vts/static/js/record/tabs.js` (the `log` tab becomes `processing`);
  - `vts/static/js/task-runtime.js` (`renderTaskAboutDialog(task)` → `renderRunAbout(task, rootEl)`, `renderAboutSteps(task)` → `renderAboutSteps(task, rootEl)`; remove `openTaskAboutDialog`, `aboutDialogTask` and the dialog lookup);
  - `vts/static/js/live-updates.js` (remove `refreshAboutLive`);
  - `vts/static/index.html` (remove `#task-about-dialog`; its inner markup moves to `<template id="run-about-template">`);
  - `tests/ui/harness.mjs` (remove `openTaskAbout`); i18n.
- Test: `tests/ui/scenarios/record-about-processing.mjs` (new; holds the ports from Task 6), and `record-tabs.mjs` (the log tab expectation → the processing tab).

**Interfaces:**
- Consumes: `GET /api/recordings/{id}/runs` (Task 5).
- Produces: `loadRuns(recordingId: string) -> Promise<object[]>` in `record/load.js`. It returns `[]` on a 404 and throws any other error.
- Produces: `renderRuns(ctx, panelEl) -> void` in `record/runs.js`:
  - one `<details class="record-run" data-task-id>` per run in `ctx.runs` order (newest first);
  - the newest run is open on first render, and the user's open/closed choice survives re-renders, keyed by task id;
  - each summary holds the created date, a status chip via `setTaskStatusAppearance` and the processing time;
  - each body is a clone of `#run-about-template` filled by `renderRunAbout(task, clone)`;
  - after the list comes ONE "Log" block: `/api/tasks/{runs[0].id}/log` through `localizeLogText`, because every run writes the recording's single `logs/task.log`.
- Tab: `{name: "processing", kind: "processing"}`, labelled `record.tab.processing`, shown when `ctx.runs.length > 0`, in the place of the old `log` tab. Without runs there is no tab.
- `stepsWithLiveStatus` keeps working when `findTaskEl` returns null. Live step changes arrive through `ctx.refresh()`, which `record/live.js` already calls on `step` and `task_status`.
- New i18n keys (en / ru / de):
  - `record.tab.processing`: "About processing" / "Об обработке" / "Zur Verarbeitung"
  - `record.run_heading`: "Run of {date}" / "Запуск {date}" / "Lauf vom {date}"
  - `record.log_heading`: "Log" / "Журнал" / "Protokoll"

- [ ] **Step 1: Write the failing scenario** `record-about-processing.mjs`, stubbing `/runs` with 2 runs:
  - (a) Two `details.record-run`; only the first is open.
  - (b) The first run's parameter table shows the language "RU", yes/no icons and prompt names.
  - (c) The steps are in pipeline order, with durations.
  - (d) A `step` event while it is open turns `transcribe_segments` to completed without a reload.
  - (e) A multi-file run shows the source-files line.
  - (f) The log shows once, and its timestamps are local.
  - (g) A recording with `/runs` → `[]` has no processing tab.
  - (h) `#task-about-dialog` does not exist.
  - (i) Phone 375 px: the tab panel has no horizontal scroll.
- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: About processing — the recording's run history (vts-6ybt)`.

### Task 9: Recording page actions and the "seen" mark

**Files:**
- Modify:
  - `vts/static/js/record/actions.js` (`menuEntries` and `ACTIONS`); `vts/static/js/recording-actions.js` (new by-id functions);
  - `vts/static/js/record/header.js` (archived note; back label `record.back_processing`); `vts/static/js/record/media.js` (`mediaAvailable`);
  - `vts/static/js/record.js` (`markSeenIfDue`);
  - `vts/static/index.html` (menu items `data-action="edit_voices"` and `data-action="cancel"`, and the `#record-archived` note);
  - i18n.
- Test: `tests/ui/scenarios/record-recording-actions.mjs`, `record-marks-seen.mjs` (new), and the voice-dialog ports from Task 6.

**Interfaces:**
- Consumes: `POST …/seen` (Task 3), `POST …/archive` (Task 4), `DELETE /api/recordings/{id}`, `DELETE /api/tasks` (Tasks 0–1), `ctx.runs` (Task 8).
- Produces (globals in `recording-actions.js`):
  - `archiveRecordingConfirmed(recordingId) -> Promise<boolean>` (confirm `confirm.archive_recording`; a 409 is shown with `apiErrorText`);
  - `deleteRecordingConfirmed(recordingId) -> Promise<boolean>` (confirm `confirm.delete_recording`);
  - `cancelRunConfirmed(taskId) -> Promise<boolean>` (confirm `confirm.cancel_processing`, then `DELETE /api/tasks`);
  - `markRecordingSeen(recordingId) -> Promise<void>`.
- `menuEntries(ctx)`; `newest = ctx.runs[0]`:
  - `rename`, `tags`: always.
  - `download`: `recording.has_media`.
  - `restart`, `apply`: unchanged.
  - `edit_voices`: `ctx.task?.capabilities?.can_resolve_speakers` and not waiting for voices. Opens `openVoiceDialog(ctx.task.id, false)`.
  - `cancel`: `newest && statusPred.inProcessing(newest.status)`. After it, `ctx.refresh()`; a recording gone (cancel case 1) shows the deleted state.
  - `archive`: `!recording.archived_at && !ctx.runs.some((r) => statusPred.canPause(r.status) || r.status === "paused")`. This mirrors the server's in-progress set, and the server stays the judge: a 409 is shown.
  - `delete`: always, including a recording with no current run. Calls `deleteRecordingConfirmed`, then `closeTab()`.
- `mediaAvailable(ctx)` is false when `ctx.recording.archived_at` is set.
- `markSeenIfDue(ctx)` runs after every render. It POSTs once per page when `!ctx.recording.seen_at && ctx.recording.state !== "processing" && !state.actingAs && !ctx.deleted`.
- New i18n keys (en / ru / de):
  - `record.action.cancel_processing`: "Cancel processing" / "Отменить обработку" / "Verarbeitung abbrechen"
  - `record.action.edit_voices`: "Edit voices…" / "Изменить голоса…" / "Stimmen bearbeiten…"
  - `confirm.cancel_processing`: "Cancel processing? What was already produced stays in the Library." / "Отменить обработку? То, что уже получено, останется в Библиотеке." / "Verarbeitung abbrechen? Bereits Erzeugtes bleibt in der Bibliothek."
  - `confirm.archive_recording`: "Archive this recording? The media is removed; the text and results are kept, and it can no longer be reprocessed." / "Архивировать запись? Медиа будет удалено, текст и результаты сохранятся, повторная обработка станет невозможна." / "Aufnahme archivieren? Die Medien werden entfernt, Text und Ergebnisse bleiben erhalten; eine erneute Verarbeitung ist dann nicht mehr möglich."
  - `confirm.delete_recording`: "Delete this recording with all its results? This cannot be undone." / "Удалить запись со всеми результатами? Это действие необратимо." / "Aufnahme mit allen Ergebnissen löschen? Dies kann nicht rückgängig gemacht werden."
  - `record.archived_note`: "Archived: media removed, text and results kept." / "В архиве: медиа удалено, текст и результаты сохранены." / "Archiviert: Medien entfernt, Text und Ergebnisse erhalten."

- [ ] **Step 1: Write the failing scenarios.**
  - `record-recording-actions.mjs`:
    - (a) A recording with `source_task_id: null` and runs `[]` shows Delete; Delete sends `DELETE /api/recordings/<id>`.
    - (b) Archive sends `POST /api/recordings/<id>/archive`; after the refresh the note `#record-archived` is visible and the media is hidden.
    - (c) Archive answered with 409 shows the detail and the page is unchanged.
    - (d) The newest run running → Cancel is visible and sends `DELETE /api/tasks` with `{"task_ids": ["<run>"]}`; Archive is hidden.
    - (e) Completed with `can_resolve_speakers` → "Edit voices…" opens `#voice-dialog` (the ported voice-dialog and speaker-panel assertions run from here).
    - (f) All new labels in de.
  - `record-marks-seen.mjs`:
    - (a) A complete unseen recording → one POST `/seen`.
    - (b) A processing recording → no POST; after a `task_status` `completed` refresh → one POST.
    - (c) `?as_user=x` → no POST.
    - (d) An already seen recording → no POST.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** If a ported speaker-panel assertion (create a person, noise exclusivity, live update while paused) has no equivalent in the voice dialog, STOP and report it as a feature loss instead of dropping it.
- [ ] **Step 4: Run** the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: recording-level archive, delete and cancel on the recording page; owner open marks seen (vts-6ybt)`.

### Task 9b: A voice sample names the recording it came from (vts-pfdy)

Victor 2026-12-14: in "Manage voices" every sample reads "from task…" — two different fragments of one person look like duplicates, and the link opens a task card that this stage removes. `speaker-registry.js:~282` reads `sample.source_task_title`, which `VoiceSampleOut` never sends.

**Files:**
- Create: `alembic/versions/0044_voice_samples_recording.py` (verify the head first).
- Modify: `vts/db/models.py` (`VoiceSample.source_recording_id UUID NULL REFERENCES recordings(id) ON DELETE SET NULL`), the writers of voice samples (`vts/services/speaker_resolution.py` `add_voice_sample` callers, `vts/pipeline/steps/speaker_match.py`), `vts/db/repo.py` (`add_voice_sample(..., source_recording_id)`, `list_voice_samples` joins the recording), `vts/api/schemas.py` (`VoiceSampleOut` gains `source_recording_id: str | None`, `source_recording_title: str | None`, `source_recorded_at: datetime | None`), `vts/static/js/speaker-registry.js`, i18n en/ru/de.
- Test: `tests/test_voice_sample_source.py` (new), a `tests/ui` scenario for the registry row.

**Interfaces:**
- Backfill: `UPDATE voice_samples vs SET source_recording_id = t.recording_id FROM tasks t WHERE t.id = vs.source_task_id`. A sample survives a run delete and a recording delete (Victor: samples stay in the person's profile); the recording link goes NULL only when the recording itself is deleted.
- Row text: the recording's display name (`displayNameFor`) and its date, as a link to `/r/{recording_id}` in a new tab (`rel="opener"`), with the full title in a tooltip when truncated. When the recording is gone: `speakers.registry.from_recording_gone` ("source recording deleted"). Remove `speakers.registry.from_task` and `from_task_gone` if nothing else uses them, plus the `jumpToTask` call here.

- [ ] **Step 1: Write the failing tests:** API returns title, date and id for a sample whose run was deleted but whose recording lives; NULL fields after the recording is deleted (sample kept); backfill exact; UI: two samples from two recordings show two different titles linking to `/r/<id>`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** touched tests and the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `fix(ui): a voice sample names its source recording (vts-pfdy)`.

### Task 10: Remove the expanding card code

**Files:**
- Modify:
  - `vts/static/js/task-cards.js` (remove `renderTaskCard`, `#task-template` use, title/tags edit in cards, `cursorOf` adapted to rows if needed);
  - `vts/static/js/task-tabs.js` (card tab and log polling code);
  - `vts/static/js/voice-resolution.js` (the in-card panel: `loadSpeakerPanel`, `renderSpeakerPanel`, if no caller remains);
  - `vts/static/js/live-updates.js` (streaming text and panel patchers aimed at card panels);
  - `vts/static/js/task-actions.js` (`removeTask`, `dropOtherRunCards`, `archiveTask`, `archiveTaskConfirmed`, `deleteTaskConfirmed`, `restartSummary` card wrappers, if unused);
  - `vts/static/index.html` (`#task-template`); `vts/static/styles.css`.
- Test: `tests/ui/scenarios/record-globals-present.mjs` (new).

**Interfaces:**
- Keep list: every global that a `record/*.js` header comment names, or that `list-rows.js` or `library.js` calls. At minimum:
  - status and runtime: `setTaskStatusAppearance`, `displayNameFor`, `createRuntime`, `resolveActiveStep`, `computeOverallProgress`, `stepText`, `statusText`, `resolveFailureMessage`;
  - formatting and events: `formatDuration`, `buildTagChip`, `registerRuntimeView`, `onServerEvent`, `onEventsResync`, `openVoiceDialog`;
  - prompts and tabs: `selectedPromptRefs`, `isSystemPromptRef`, `promptTabName`, `promptDisplayName`, `aboutResolvePromptName`, `localizeLogText`, `bindTabsScrollHints`, `updateTabsScrollHints`;
  - recording actions: `renameRecording`, `saveRecordingTags`, `downloadMediaFrom`, `restartSummaryConfirmed`, `openRestartFinalDialog`, `openShareDialog`;
  - tags, menus and About: `createTagField`, `showCardTagsError`, `loadTags`, `closeAllMenus`, `aboutRow`, `isHttpUrl`, `renderRunAbout`, `renderAboutSteps`;
  - API: `api`, `apiStatus`, `apiErrorText`, `apiErrorDetail`, `buildPath`;
  - row actions: `pauseTask`, `resumeTask`.
- Delete CSS only for selectors with zero matches left in `index.html` and `vts/static/js` (check each with grep).

- [ ] **Step 1: Write the scenario** `record-globals-present.mjs`. On `/r/{id}` (record-stub) and on `/`, `typeof globalThis[name] === "function"` holds for every name in the keep list; `window.statusPred.inProcessing` is a function. It passes before the removal. That is intended: it is the guard.
- [ ] **Step 2: Remove the code.** `grep -rn "renderTaskCard\|task-template\|toggle-btn\|task-body\|loadSpeakerPanel" vts/static` → no hits, except `#locale-toggle-btn` and `#theme-toggle-btn`.
- [ ] **Step 3: Run** the full UI suite and `tests/test_static*.py` (if present). Expected: PASS.
- [ ] **Step 4: Commit** `refactor: remove the expanding task and library cards (vts-6ybt)`.

### Task 11: Stage 2 wrap-up

- [ ] **Step 1:** `make ui-inventory`; commit `docs/ui-inventory.md` if it changed (never edit it by hand).
- [ ] **Step 2:** Run the full pytest suite on `vts_test_6ybt` and the full UI suite. Both must be green.
- [ ] **Step 3:** Check by hand in a real browser (skill `verifier-web`): both tabs in light and dark, ru/en/de, 375 px and 1100 px; a row opens `/r/{id}` in a new tab; Cancel, Archive and Delete on the page.
- [ ] **Step 4:** Leave the version alone. Record for the release (after Stage 3):
  - rehearse 0042/0043 on a copy of production together with 0039–0041 (seen backfill count = listed recordings; archived backfill count = recordings whose current/newest run is archived);
  - warn the other agents about `vts_test` after the merge;
  - check the 0040 constraint names;
  - Victor decides about VoiceSample clips on recording delete (+ PRIVACY.md).

---

## Self-review

- Spec coverage:
  - Decision 1 (Processing set, three cancel cases): Tasks 1, 2 and 6; case 3 is Stage 3.
  - Decision 2 (completed → Library, New): Tasks 3 and 7.
  - Decision 3 (one action): Task 6.
  - Decision 4 (no expanding cards): Tasks 6, 7 and 10.
  - Decisions 5–7 (seen, Only new, per owner, migration marks seen, the reprocess hook): Tasks 3, 7 and 9.
  - Decision 16 (run history): Task 8.
  - Archive (builder's call): Tasks 4 and 9.
  - Delete from the Library deletes the recording: Task 9 (page) and `DELETE /api/recordings` from Stage 1.
  - Carries: Ruling 6 → Task 0. Incomplete sets `listed_at` → Task 1. No "task deleted" with runs → Task 7. Delete with no current run → Task 9. The release carries → Task 11.
- Types: `cancel_and_delete_run`, `archive_recording`, `recordingPageHref`, `renderTaskRow`, `renderRecordingRow`, `renderRunAbout`, `renderAboutSteps(task, rootEl)`, `loadRuns`, `statusPred.inProcessing` and `view=processing` are used with the same names wherever they appear.
