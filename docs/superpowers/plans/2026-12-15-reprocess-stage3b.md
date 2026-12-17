# Reprocessing, Stage 3b — the dialog, "Start from…", the edit lock

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The recording page gets one dialog for processing again. It opens the new-task settings, pre-filled, without tags. It has a "Start from…" dropdown on the start button and a "Send again" checkbox. For a finished recording it starts a new run (Stage 3a). For an unfinished run it edits that run in place, under a lock that a heartbeat keeps alive. "Restart summary" and "Apply a prompt…" are removed.

**Architecture:**
- **The form:** the recording page is served by the same `index.html` as the list, so `#task-form` is already in its DOM; only `bootstrap()` does not run there. The dialog moves the real `#task-form` element into itself and switches it to a `reprocess` mode that hides the URL row, the file input, the tags row and the submit button. It reuses `applyPresetOptions` / `currentFormOptions` unchanged. "Reuse, not copy" (spec anti-goal 5).
- **The edit lock:** columns on `tasks`. `dequeue_task` skips a locked task. Between steps the worker turns a lock on a running task into a soft pause: the current step always finishes.
- **Start on a running task:** the change is stored as `pending_edit` and applied by the worker at the next step boundary (Victor, 2026-12-15).

**Tech Stack:** as Stage 3a.

**Spec:** `docs/superpowers/specs/2026-12-13-processing-library-reprocess-design.md`: decisions 8–11, 14, 15; "Builder's calls" (lock lifetime, awaiting_input). **Depends on:** `docs/superpowers/plans/2026-12-15-reprocess-stage3a.md`, which must be done first. Use its `Stage`, `first_changed_stage`, `selectable_stages`, `clear_from_stage`, `start_reprocess`, `preview_reprocess`, `restore_version` and `RunInProgress`.

## Global Constraints

Stage 3a's constraints apply, plus the following.

**Lock:**
- `EDIT_LOCK_TTL = 120 s`, `HEARTBEAT_EVERY = 30 s`.
- When a lock expires, a queued task returns to the queue by itself. A task paused for the dialog stays paused (the user sees Resume in Processing).
- A second dialog on a locked task sees "being edited" (409 `being_edited`).

**Running task:**
- On open, a confirm says: "The task is already running; if you change the settings it will be restarted." In ru: «Задача уже выполняется; если изменить настройки, она будет перезапущена.»
- The pause takes effect between steps; the current step finishes first.
- **Start** while the step is still running is accepted (202) and applied at the boundary.
- **Close without changes** unpauses: the task returns to queued if it was paused for the dialog.

**Applying an edit to an unfinished run:**
- If the start stage is earlier than the run's current position (the stage of its first step that is not completed): `clear_from_stage(start)`, reset that stage's and later steps to pending, then queue.
- Otherwise: update the options and continue.
- A failed rerun with `partial_version` first gets `restore_version(partial_version)` (Victor: Retry continues).
- awaiting_input and failed are handled like paused.

**Dialog:**
- **Copy:** title "Process again" / «Обработать заново» / «Erneut verarbeiten». Start button "Start" / «Начать» / «Starten». Dropdown label "Start from…" / «Начать с…» / «Beginnen ab…». Checkbox "Send again" / «Отправить заново» / «Erneut senden», on by default, shown only when the options name delivery targets.
- **Stage names:**

| | en | ru | de |
|---|---|---|---|
| Download | Download | Загрузка | Download |
| Transcription | Transcription | Транскрипция | Transkription |
| Diarization | Speakers | Спикеры | Sprecher |
| Speaker matching | Voice matching | Сопоставление голосов | Stimmenabgleich |
| Clean text | Clean text | Чистый текст | Bereinigter Text |
| Prompts | Prompts | Промпты | Prompts |
| Delivery | Delivery | Отправка | Versand |

- **Menu entry:** a finished recording that has media and is not archived gets "Process again…" / «Обработать заново…» / «Erneut verarbeiten…». An unfinished run gets "Change settings…" / «Изменить настройки…» / «Einstellungen ändern…».
- **When disabled:** the entry is disabled and the reason shows as its title, "No media (archived)" or "No media".
- **Preset pill:** shows the preset whose options equal the pre-filled ones (`optionsEqual`), otherwise "Custom" / «Свои настройки» / «Eigene Einstellungen». Nothing about presets is stored.

## Carries from Stage 3a (binding; each names the task that owns it)

Stage 3a's final review found these traps in the interfaces 3b consumes.

1. **Task 2. Comparison base for an in-place edit.** `check_start` and `preview_reprocess` compare against `recording.options`. An edit of an unfinished run must compare against **the run's own options**, which is also what the dialog pre-fills from. Add a `base_options` parameter, or a separate preview, for the in-place case, and use it in REST and in the dialog.
2. **Task 2. Restart earlier than the run's own start.** The run's base version holds ASR only when the run started at or before Transcription, and its manifest `stage` fixes which stage files it holds. If `apply_edit` restarts earlier than `options.start_stage`, it must first take a **new snapshot** covering the earlier stage (ASR included when ≤ Transcription). Never clear rows or files that no version holds.
3. **Task 2. Shared clearing.** `clear_from_stage` clears files only. The database half is inline in `start_reprocess`: nulling path columns, pruning `prompt_results`, deleting ASR, decisions and chunks, inserting kept steps. Factor it into one function used by both `start_reprocess` and `apply_edit`. Do not re-implement it.
4. **Task 2. Editing a parked or failed rerun.** Go through `on_rerun_retry` first, which restores its partial version and points `source_task_id` at the run, then apply the edit. Never edit on top of the restored base files.
5. **Task 2. Stale pipeline options.** `persist_task_options` (`vts/pipeline/context.py`) merges the pipeline's whole options copy back, minus `RUN_MARKER_KEYS`. Make it merge only the keys the step computed (`source_files*`), and add `pending_edit` and any new lock or marker keys to `RUN_MARKER_KEYS` if they live in options. Otherwise an edit made while extract_audio runs is reverted.
6. **Task 4. Refusals that are not in one place.** `check_start` omits the unfinished-run refusal (the index decides it), and the REST preview omits `archived`/`no_media`. The preview must answer every refusal a start would give, so the dialog never offers a stage it cannot start. Unknown prompt refs come back as a **code** (`unknown_prompt`) that the dialog translates, not as English text.
7. **Task 1. Migration chain.** The 3b migration revises `0045b_recordings_run_input`, and its number is 0046.
8. **Task 5. A "deleting" state.** `DELETE` of a worker-held run answers `deleting`. The page shows "Deleting…" / «Удаляется…» / «Wird gelöscht…» and disables actions until the `deleted` event arrives.
9. **Task 3. Preset pill.** As planned: show the preset whose options equal the pre-filled ones, otherwise "Custom". Nothing is stored.
10. **Task 7. Release note:** prompt tabs show "appears after" during a first run too.

## Review Focus

1. **The browser tab closes while the dialog holds the lock on a queued task.** Within `EDIT_LOCK_TTL`, the worker picks the task up as if nothing happened. Owned by Task 1.
2. **Start is pressed on a running task during a 10-minute transcription.** The dialog closes at once with "Changes will apply after the current step". The step is not interrupted, its result is kept when the change starts later, and the change does take effect. Task 2.
3. **Two dialogs are open on one task in two tabs.** The second gets "being edited" and cannot start. When the first closes, the second can retry. Task 1.
4. **The user toggles a setting back to its original value.** "Start from…" returns to "nothing changed" (every stage selectable), with no stale auto-selection. Task 4.
5. **The dialog is opened on a recording page and closed, and the user then goes to the list in the same tab via "← Library".** The new-task form there still works: it is moved back, and its tags row and URL row are visible again. Task 3.

---

### Task 1: The edit lock

**Files:**
- Create: `alembic/versions/0046_task_edit_lock.py`; `vts/services/edit_lock.py`
- Modify: `vts/db/models.py` (Task), `vts/db/repo.py` (`dequeue_task`), `vts/api/routers/tasks.py` (three endpoints), `vts/api/schemas.py`
- Test: `tests/test_edit_lock.py`

**Interfaces:**
- **Columns:** `tasks.edit_lock_until timestamptz NULL`, `tasks.edit_lock_token uuid NULL`, `tasks.paused_for_edit bool NOT NULL DEFAULT false`, `tasks.pending_edit JSON NULL`.
- `async def acquire(session, bus, task, *, now) -> EditLock`, where `EditLock` has `token: uuid.UUID`, `expires_at: datetime` and `mode: Literal["queued","paused","running"]`.
  - It raises `BeingEdited` when another token has not expired.
  - It is allowed for statuses queued, running, waiting, paused, awaiting_input and failed. Others answer 409 `not_editable`.
- `async def heartbeat(session, task, token, *, now) -> datetime`. A wrong or expired token raises `LockLost`, answered as 409 `lock_lost`.
- `async def release(session, bus, task, token, *, changed: bool) -> None`. It clears the lock. With `changed=False` and `paused_for_edit`, it sets the task queued, clears `paused_for_edit` and notifies the worker.
- **Endpoints:**
  - `POST /api/tasks/{id}/edit-lock` → `EditLockOut`
  - `PUT /api/tasks/{id}/edit-lock {token}` → `{expires_at}`
  - `DELETE /api/tasks/{id}/edit-lock {token, changed: bool = false}` → 204
- **`dequeue_task`:** adds `AND (edit_lock_until IS NULL OR edit_lock_until < now())`.

- [ ] **Step 1: Failing tests.**
  - `test_locked_queued_task_is_not_dequeued`.
  - `test_expired_lock_lets_the_worker_take_it` (Review Focus 1; drive `now`).
  - `test_second_acquire_is_being_edited`, then `test_acquire_after_release_succeeds` (Review Focus 3).
  - `test_heartbeat_extends_and_wrong_token_is_lock_lost`.
  - `test_release_without_changes_unpauses_a_task_paused_for_edit`.
  - `test_expired_lock_leaves_a_paused_for_edit_task_paused`.
  - `test_acquire_refused_for_completed`.
  - `test_upgrade_downgrade_0046`.
  - `test_other_users_task_is_404`.
- [ ] **Step 2–5:** see the tests fail, implement, see them pass, commit.

### Task 2: The worker honours the lock and pending edits; edits apply in place

**Files:**
- Modify:
  - `vts/pipeline/processor.py`: the step loop, before `check_paused`.
  - `vts/services/reprocess.py`: add `apply_edit`.
  - `vts/api/routers/recordings.py`: the reprocess endpoint gains the in-place branch.
- Test: `tests/test_edit_apply.py`

**Interfaces:**
- **Between steps** the processor re-reads the task:
  - If `pending_edit` is set, it calls `apply_edit(session, bus, task, **pending_edit)`, clears `pending_edit`, and returns. `apply_edit` queues the task.
  - Otherwise, if `edit_lock_until > now`, it sets the status to paused with `paused_for_edit = true` and returns.
- `async def apply_edit(session, bus, task, *, options: dict, start_stage: Stage, resend: bool) -> None`:
  - Applies the rules in Global Constraints, "Applying an edit to an unfinished run".
  - Writes the new options, keeping `base_version`.
  - If the run was paused for the dialog, the lock is released with `changed=True`.
- **`POST /api/recordings/{id}/reprocess`** gains `lock_token: uuid | None`.
  - When the recording has an unfinished run, the token must be that run's lock (409 `lock_required` / `lock_lost` otherwise).
  - If the run's status is running or waiting, it stores `pending_edit` and answers `202 {"applied": false, "pending": true}`.
  - Otherwise it calls `apply_edit` and answers `200 {"applied": true}`.
  - With no unfinished run, it is Stage 3a's new run (201).

- [ ] **Step 1: Failing tests.**
  - `test_lock_on_running_task_pauses_at_the_step_boundary`: a fake two-step run. Lock taken during step 1. Step 1 completes (its step row is completed), step 2 does not start, status paused, `paused_for_edit` true.
  - `test_pending_edit_on_running_task_applies_at_boundary_without_interrupting` (Review Focus 2): during step N the edit is stored, 202 is returned, step N completes, then the change applies. With start stage earlier than N, steps ≥ start are pending and their files cleared. With start stage later, the options are updated and the run continues.
  - `test_edit_paused_run_earlier_stage_restarts_from_it`.
  - `test_edit_paused_run_later_stage_continues`.
  - `test_edit_failed_rerun_restores_partial_then_applies`: the transcription done before the failure is kept when the edit starts from prompts.
  - `test_in_place_edit_without_lock_is_409`.
  - `test_awaiting_input_is_edited_like_paused`.
- [ ] **Step 2–5.**

### Task 3: The dialog hosts the real new-task form

**Files:**
- Create: `vts/static/js/record/reprocess-dialog.js` (ES module)
- Modify:
  - `vts/static/index.html`: an empty `<dialog id="reprocess-dialog">` with a slot.
  - `vts/static/js/task-form.js`:
    - `applyPresetOptions(options, {tags: false})` skips `applyPresetTags`.
    - New `presetMatching(options) -> presetRef | null`.
    - New `ensureFormData() -> Promise<void>`, which runs `loadPrompts`, `loadPresets`, `loadDeliveryAdapters` and `loadDeliveryEntities` once, because `bootstrap()` does not run on `/r/{id}`.
  - `vts/static/styles.css`: `.reprocess-mode` hides `.url-row`, `#file-input`, `.tags-row` and the submit.
  - `record.js` import map: the frontend sources list, as the existing check requires.
- Test: `tests/ui/scenarios/reprocess-dialog-form.mjs`

**Interfaces:**
- `openReprocessDialog(ctx, {run}) -> Promise<void>`:
  - Moves `#task-form` into the dialog slot and adds `.reprocess-mode`.
  - Calls `applyPresetOptions(run ? run.options : ctx.recording.options, {tags: false})`.
  - Sets the preset pill to `presetMatching(...)` or "Custom".
  - On close it moves the form back to its original parent and position, removes the class, and restores the form's previous values. Snapshot them with `currentFormOptions()` before the move and re-apply them after.

- [ ] **Step 1: Failing scenario.**
  - (a) The dialog shows the recording's options: exact checkbox states, the selected prompts and the language. No tags row, no URL row.
  - (b) The preset pill names the matching preset, then "Custom" after one toggle.
  - (c) Close, then the in-app "← Library" navigation: the new-task form has its URL and tags rows visible, and its options are the ones from before (Review Focus 5).
  - (d) There is exactly one `#task-form` in the DOM throughout.
- [ ] **Step 2–5.**

### Task 4: "Start from…", "Send again", starting

**Files:**
- Modify: `vts/static/js/record/reprocess-dialog.js`, i18n en/ru/de
- Test: `tests/ui/scenarios/reprocess-dialog-start.mjs`

**Interfaces:**
- **On every form change** (debounced 250 ms), the dialog calls `POST /api/recordings/{id}/reprocess/preview`, then:
  - fills the dropdown with `stages`, disabling those with `selectable: false`;
  - auto-selects `first_changed`, or the last option the user picked if it is still selectable;
  - shows `error` under the form and disables Start.
- **Start** posts to `/api/recordings/{id}/reprocess` with `{options: currentFormOptions(), start_stage, resend, lock_token}`. The response decides what happens:
  - 201: close, and the page follows the new run (Stage 3a Task 7).
  - 200: close.
  - 202: close with the toast "Changes will apply after the current step" / «Изменения применятся после текущего шага» / «Änderungen gelten nach dem aktuellen Schritt».
  - 409 `run_in_progress` / `being_edited` / `lock_lost`: an inline message, and the dialog stays open.

- [ ] **Step 1: Failing scenario** with stubbed preview responses:
  - (a) Nothing changed: all 7 stages are selectable, and Delivery is not auto-selected; "Prompts" is selectable for a "restart summary".
  - (b) Toggle diarize: auto-selects Speakers. Later stages are disabled, earlier ones selectable.
  - (c) Toggle it back: every stage selectable again, and the auto-selection is cleared (Review Focus 4).
  - (d) "Send again" is on by default, shown only with delivery targets, and its value is sent.
  - (e) A 202 shows the toast text exactly.
  - (f) A 409 `being_edited` shows the inline text, and the dialog stays open.
- [ ] **Step 2–5.**

### Task 5: The lock in the browser; menu entries

**Files:**
- Modify:
  - `vts/static/js/record/reprocess-dialog.js`: acquire, heartbeat, release.
  - `vts/static/js/record/actions.js`: `menuEntries` gets `reprocess`; `restart` and `apply` are removed.
  - i18n.
- Test: `tests/ui/scenarios/reprocess-dialog-lock.mjs`

**Interfaces:**
- **Opening on an unfinished run:**
  - If the run is running or waiting, the running-task confirm comes first.
  - The dialog then calls `POST /edit-lock` and heartbeats every 30 s.
  - On close it calls `DELETE /edit-lock {token, changed}`. On `pagehide` the DELETE goes with `fetch(..., {keepalive: true})`.
  - A heartbeat answer of `lock_lost` shows "The editing session expired" / «Сеанс редактирования истёк» / «Die Bearbeitung ist abgelaufen» and disables Start.
- **A finished recording** takes no lock.

- [ ] **Step 1: Failing scenario.**
  - (a) A queued run: the lock is acquired on open, exactly one DELETE on close with `changed: false`, and heartbeats at 30 s (use the page clock).
  - (b) A running run: the confirm text is exact, and cancelling the confirm acquires nothing.
  - (c) `being_edited` on acquire: the message, and Start disabled.
  - (d) A closed tab sends a keepalive DELETE.
  - (e) The menu shows "Process again…" for a finished recording, and the entry is disabled with its reason when archived. It shows "Change settings…" for a queued run. There are no "Restart summary" or "Apply a prompt…" entries.
- [ ] **Step 2–5.**

### Task 6: Remove "Restart summary" and "Apply a prompt…"

**Files:**
- Delete: `vts/static/js/restart-final.js` and its `index.html` script tag and dialog markup; `vts/services/summary_restart.py`, except the helpers 3a moved into `clear_from_stage`.
- Modify:
  - `vts/api/routers/tasks.py`: remove `POST /api/tasks/{id}/restart_summary`.
  - `vts/worker/main.py`: remove `_restart_if_requested` and the restart flag.
  - `status-predicates.js`: remove `canRestartSummary` / `canRestartFinalSummary`.
  - `webmcp.js`, if it calls the endpoint.
  - The OpenAPI and frontend-sources checks.
  - Tests that cover only the removed paths: delete them, and name each one in the commit message.
- Test: `tests/test_restart_summary_removed.py`

- [ ] **Step 1: Failing tests.**
  - The endpoint answers 404 (route gone).
  - `grep`-style tests: no `restart_summary` or `restartSummaryConfirmed` in `vts/static`, and no `request_restart` in `vts/`.
- [ ] **Step 2: Remove the code. Run the full pytest and the full UI suite.** Commit.

### Task 6b: Before-release fixes found in Stage 3a

- **vts-uz3u.** `archive_tasks` locks per recording in request order, and strips media before the commit. Fix: lock every run of every named recording in id order, then the recordings in id order, then decide. Strip after the commit. Test a concurrent [A, B] / [B, A] pair: no deadlock, and no recording ends unarchived without its media.
- **vts-efd0.** Cancel must kill a running ffmpeg and the run's own yt-dlp child. `subprocess` goes to `Popen` with a stop event (poll → terminate → kill), and `on_cancel` sets it. `download_video_and_audio` returns a per-call handle. `kill_active_downloads` must never kill another run's child. Tests: a cancelled extract ends within a second; cancelling run A leaves run B's download running.

### Task 7: Stage-end

- [ ] `make ui-inventory`; the full pytest and UI suite; the ledger.
- [ ] A real-browser check of the dialog with the stage-2 verify script, extended: open, change, Start from, Send again, the running confirm. 375 and 1100 px, light and dark, ru/en/de.
- [ ] Release checklist: rehearse migrations 0039–0046 (0045, 0045b, 0046 included); run 0045's duplicate query against prod read-only before the tag.
