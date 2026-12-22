# Reprocessing, Stage 3a — a new run of a recording, versions and restore

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A finished recording can be processed again as a new run that starts from a chosen stage. The recording's previous results are kept in a version first, and they come back in full if the run fails or is cancelled. A run of an existing recording behaves consistently in the lists, on the recording page and in MCP.

**Architecture:** The backend is a new service, `vts/services/reprocess.py`. It does four things, in order:
1. Snapshots the recording into `versions/<id>/`, covering both its files and its database state.
2. Clears what the chosen stage and later stages produce.
3. Creates the run with `Repo.create_task_for_recording` and pre-marks the earlier steps as completed.
4. Points `recordings.source_task_id` at the new run.

The worker needs no new skip logic, because a step whose outputs are on disk already short-circuits. On completion, failure, retry and cancel, the run's lifecycle hooks restore or keep the version. Stage 3b (a separate plan) adds the dialog, the "Start from…" dropdown, the edit lock and in-place editing of an unfinished run. 3a exposes the endpoints and the MCP tool `reprocess_recording`, which replaces `regenerate_summary`.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres; build-less JS (classic scripts plus the `record/*.js` ES modules); Playwright suite `tests/ui`.

**Spec:** `docs/superpowers/specs/2026-12-13-processing-library-reprocess-design.md`: decisions 7, 11–13, 17–19, "Builder's calls" (stages and parameters), "Constraints".

## Global Constraints

- **Tests:** pytest only with `VTS_TEST_DATABASE_URL=postgresql+asyncpg://vts:vts@localhost:5432/vts_test_6ybt`, after `pgrep -af pytest`. Run it with `.venv/bin/python -m pytest`. The UI suite is `node tests/ui/run.mjs` in `tests/ui`.
- **Public repo:** English comments and commit messages. No private infra and no "Ruling N" in code or commits. Commit narrowly (`git add <paths>`). Each message ends with `(vts-6ybt)` and the Co-Authored-By line. No version bump, no tag, no push by implementers.
- **Raw data is kept:** a run never deletes a previous result without first copying it into a version (anti-goal 2).
- **Stages are user-facing groups over `vts/pipeline/types.py` `DAG_HEAD`:**
  - Download = download, extract_audio, trim_initial_silence, segment_audio
  - Transcription = detect_language, transcribe_segments
  - Diarization = diarize, merge_transcript
  - Speaker matching = match_speakers
  - Clean text = prepare_llama_model, prepare_summary_chunks, summarize_windows, pack_window_notes
  - Prompts = summarize_final, `finalize:*`
  - Delivery = no step; runs after completion
- **Parameter → first stage:**
  - audio_only → Download
  - language, transcript → Transcription
  - diarize → Diarization
  - speaker_no_manual_stop → Speaker matching
  - prompts → Prompts (only the added or changed prompts' finalize steps; removed prompts' results move to the version)
  - delivery → Delivery
- **"Send again"** (`resend`):
  - Checked: every target gets the result again.
  - Unchecked: only targets absent from the base version's `options.delivery` get a delivery.
- **A recording without media, or an archived one, cannot be reprocessed.** Return 409 with reason `no_media` or `archived`.
- **At most one unfinished run per recording.** An unfinished run has status queued, running, waiting, paused, awaiting_input or failed. It is enforced in the database.

## Review Focus

1. **Two tabs (or a tab and MCP) start a reprocess of the same recording at the same moment.** Exactly one run is created; the other gets 409 `run_in_progress`, never a 500 and never two runs. Task 2 owns this test.
2. **A rerun fails in its last prompt step after a long transcription, and the user presses Retry.** The page shows the previous version while the run is failed. Retry continues from the failed step without transcribing again. Task 5.
3. **A rerun is cancelled (its run deleted) while queued, before any step ran.** The recording is exactly as before: files, pointers, state `complete`, not New, and the Library row unchanged. Task 5.
4. **The old run's row is a failed run still in Processing, and its recording is reprocessed.** This is impossible by the guard (Task 2): the dialog in 3b edits that run in place. The API must answer 409, not create a second Processing row.
5. **A rerun from "Diarization" on a recording whose earlier task was deleted** (`source_task_id` NULL). It works, and automatic matching re-binds known speakers. The old bindings are in the version. Task 4.

## Carries from Stages 1 and 2 → tasks

| Carry | Task |
|---|---|
| upsert moves `source_task_id` on every call | 4 |
| versions snapshot incl. ASR before `segment_audio` | 1, 3 |
| one active run per recording | 2 |
| failed or cancelled rerun restores the previous version, no incomplete mark | 5 |
| rerender / matching "has decisions" keyed by task → by recording | 4 |
| About processing follows only the `source_task_id` run | 7 |
| seen latch per page → per run; `mark_recording_new` on reprocess completion | 5, 7 |
| preset ref not stored in options | 3b: the dialog shows the preset whose options equal the snapshot, else "Custom"; nothing stored |
| `create_task_for_recording` must take a user-scoped recording | 3 |
| Library rows found by `data-source-task-id` only | 8 |
| `maybeFlagNewerTask` / `insertTaskRowInOrder` ignore "newest run per recording" | 8 |
| Library New chip hidden locally while the newest run failed (payload lacks the run status) | 8 |
| Restart summary + Cancel leaves the recording incomplete | 3b removes the REST restart endpoint; MCP gets `reprocess_recording` and loses `regenerate_summary` (Task 6) |
| `logs/task.log` shared by all runs, but About processing shows a log per run | 3 |
| donor clone must not run for a run of an existing recording | 4 |

---

### Task 1: Stages and versions, pure building blocks

**Files:**
- Create: `vts/services/reprocess_stages.py`, `vts/services/recording_versions.py`
- Test: `tests/test_reprocess_stages.py`, `tests/test_recording_versions.py`

**Interfaces:**
- Produces:
  - `class Stage(StrEnum)` with values download, transcription, diarization, speaker_matching, clean_text, prompts, delivery, in that order.
  - `STAGE_STEPS: dict[Stage, tuple[str, ...]]`.
  - `stage_of_step(step_name: str) -> Stage` (`finalize:*` and summarize_final map to prompts).
  - `first_changed_stage(old: dict, new: dict) -> Stage | None`. Compare over `ORDER_OPTION_KEYS`; prompts and delivery are compared as sets of refs.
  - `changed_prompt_refs(old: dict, new: dict) -> tuple[set[str], set[str]]`, returning `(to_compute, removed)` as `"source:id"` strings.
  - `selectable_stages(first_changed: Stage | None) -> list[Stage]`. All stages when `first_changed` is None; otherwise stages ≤ `first_changed`.
- Produces (versions):
  - `async def snapshot_version(session, recording, *, reason: str, include_asr: bool) -> str`, returning the version id `"%03d-%Y%m%dT%H%M%S"`.
  - `async def restore_version(session, recording, version_id: str) -> None`.
  - `def version_manifest(recording, version_id) -> dict`.

What a version holds, under `<artifact_dir>/versions/<id>/`:
- Copies of every existing `RECORDING_OWNED_RELPATHS` file plus `summary/results/*`, keeping their relative paths.
- `decisions.json`: the recording's `match_decisions` rows, every column including `id`.
- `asr.json`, only when `include_asr`: `{"fields": [...], "rows": [[...], ...]}`, with the fields segment_index, start_sec, end_sec, text, raw_json, task_id. Arrays rather than objects; raw_json is kept whole.
- `manifest.json` with: reason, created_at, source_task_id, state, listed_at, seen_at, options, language, duration_sec, transcript_path, summary_path, redacted_path, prompt_results, has_asr, files.

`restore_version` does the following:
- Removes the current owned files.
- Copies the version's files back.
- Restores the pointer columns, `source_task_id` (NULL if that task no longer exists), state, options, language and duration.
- Replaces the recording's `match_decisions` with `decisions.json`, keeping the ids.
- Replaces the ASR rows if `has_asr`.
- Calls the existing re-index for the recording's corpus chunks.
- Leaves `seen_at` and `listed_at` unchanged.

- [ ] **Step 1: Failing tests.**
  - `test_first_changed_stage`: parametrised over each parameter, with the spec's mapping. `None` when nothing changed. Prompts reordered is not a change; delivery `deliver_to` order is not a change.
  - `test_changed_prompt_refs`: `{"a","b"}` → `{"b","c"}` gives `({"c"}, {"a"})`.
  - `test_selectable_stages`: `None` gives all 7; `diarization` gives `[download, transcription, diarization]`.
  - `test_stage_of_every_dag_step`: every `DAG_HEAD` name and `"finalize:user:x"` map to the stages above.
- [ ] **Step 2: Failing tests (DB).**
  - `test_snapshot_then_restore_round_trips`: a recording with transcript, summary, a prompt result, 3 ASR rows and 2 decisions. Snapshot, mutate everything (delete files, clear ASR, delete decisions, change pointers and state), restore. Every file's bytes, every pointer, the 3 ASR rows (exact values), the 2 decisions (the same ids) and the state are equal to the originals.
  - `test_snapshot_without_asr_leaves_asr_rows_alone_on_restore`.
  - `test_version_ids_increase`: two snapshots give `001-…` and `002-…`.
- [ ] **Step 3: Run them; they fail on import.**
- [ ] **Step 4: Implement both modules.** Use `ORDER_OPTION_KEYS` and `RECORDING_OWNED_RELPATHS` from where they live; do not copy the lists.
- [ ] **Step 5: Run them; they pass.** Commit.

### Task 2: One unfinished run per recording

**Files:**
- Create: `alembic/versions/0045_one_unfinished_run.py`
- Modify: `vts/db/models.py` (Task `__table_args__`)
- Test: `tests/test_one_unfinished_run.py`

**Interfaces:**
- Produces: the partial unique index `uq_tasks_one_unfinished_run` on `tasks(recording_id)` `WHERE status IN ('queued','running','waiting','paused','awaiting_input','failed')`. Derive the list from `PROCESSING_STATUSES` and assert the two are equal in a test. Also produces `class RunInProgress(Exception)` in `vts/services/reprocess.py`, raised by Task 3 when the insert hits this index.

- [ ] **Step 1: Failing tests.**
  - `test_second_unfinished_run_is_refused_by_the_database`: two queued tasks with the same `recording_id` raise `IntegrityError` on flush.
  - `test_finished_runs_do_not_count`: a completed run plus a queued one is fine.
  - `test_index_status_list_matches_processing_statuses`.
  - `test_upgrade_downgrade_0045`: the index exists after upgrade and is gone after downgrade to 0044. Follow the pattern of `test_source_recording_id_is_indexed`.
- [ ] **Step 2: See them fail. Step 3: Implement. Step 4: Pass. Step 5: Commit.**

### Task 3: Start a reprocessing run

**Files:**
- Create: `vts/services/reprocess.py`
- Modify:
  - `vts/api/routers/recordings.py`: two endpoints.
  - `vts/api/schemas.py`: request and response models.
  - `vts/db/repo.py`: `create_task_for_recording` takes `user_id`, refuses a recording of another user, and accepts `log_name`.
  - `vts/api/_helpers/artifact_store.py`: generalise `_reset_summary_artifacts` into `clear_from_stage`.
  - The task log path helper: `logs/<task_id>.log` for runs created here; the first run keeps `logs/task.log`.
- Test: `tests/test_reprocess_start.py`

**Interfaces:**
- Consumes: Task 1 (`Stage`, `first_changed_stage`, `changed_prompt_refs`, `snapshot_version`) and Task 2 (`RunInProgress`).
- Produces:
  - `def clear_from_stage(recording_dir: Path, stage: Stage, *, prompts_to_compute: set[str]) -> list[str]`. It deletes the files produced by `stage` and later stages and returns the removed relpaths. For `Stage.prompts` it deletes only the finalize outputs of `prompts_to_compute` (plus the removed prompts' outputs, which the caller passes in the same set). For `Stage.delivery` it deletes nothing. For `Stage.download` it never deletes the source media under `media/`: an uploaded file cannot be downloaded again. It deletes only what is derived from the source: the extracted or trimmed audio, `segments/` and the manifest. The download step then finds its media present and skips it. For `Stage.diarization` and earlier it also deletes `outputs/speaker_matches.json` and `outputs/diarization.json`, so matching recomputes.
  - `async def start_reprocess(session, bus, *, user_id: uuid.UUID, recording_id: uuid.UUID, options: dict, start_stage: Stage, resend: bool) -> Task`. It does the following, in order:
    - Loads the recording for `user_id` (404 otherwise).
    - Refuses with 409 `archived` / `no_media`.
    - Validates `stage_dependency_error` (422).
    - Checks that `start_stage ≤ first_changed_stage` when that is not None (422 `stage_after_change`).
    - Inserts and flushes the run row first (see the concurrency test), then continues with the steps below.
    - `snapshot_version(..., reason="reprocess", include_asr = start_stage <= Stage.transcription)`.
    - `clear_from_stage`.
    - Nulls the recording pointers whose files were removed, and drops their `prompt_results` entries. If `start_stage ≤ Stage.diarization`, it also deletes the recording's `match_decisions`, which are now in the version.
    - Creates the run. Its options are `options` plus `start_stage`, `resend` and `base_version`. If `start_stage ≤ Stage.transcription`, it also clears `detected_language`.
    - Pre-inserts the steps of earlier stages as `completed` with message `"kept from the previous version"`.
    - Sets `recording.source_task_id = run.id`, so the state follows the newest run (processing).
    - Commits, then notifies the worker, then publishes `task_status queued` for the owner.
    - Catches `IntegrityError` on the unique index and raises `RunInProgress` → 409 `run_in_progress`.
  - `def preview_reprocess(recording, options: dict) -> ReprocessPreview`, with fields `first_changed: Stage | None`, `stages: list[{"stage": Stage, "selectable": bool}]` and `error: str | None` (the `stage_dependency_error` text).
  - `POST /api/recordings/{id}/reprocess`: `ReprocessRequest{options: TaskOptionsIn, start_stage: Stage, resend: bool = True}` → 201 `TaskOut`. `TaskOptionsIn` takes the fields of `TaskCreateRequest` without url, tags and preset; reuse it, don't redeclare it.
  - `POST /api/recordings/{id}/reprocess/preview`: `{options}` → `ReprocessPreview`. Both endpoints honour `as_user` like the others in that router.

- [ ] **Step 1: Failing tests.**
  - `test_reprocess_from_prompts_keeps_transcript_and_reruns_only_changed_prompts`. The new run's steps before summarize_final are `completed` "kept…". The transcript file is untouched. The changed prompt's file is gone, and the unchanged prompt's file is still present. `source_task_id` is the new run. State is processing.
  - `test_reprocess_from_transcription_snapshots_asr_and_clears_it`: the version has `asr.json` with N rows; `transcript_path` is NULL; `detected_language` is absent from the run options.
  - `test_reprocess_refused_while_a_run_is_unfinished`: 409 `run_in_progress`.
  - `test_reprocess_refused_for_archived_or_mediumless_recording`: 409, with each reason exact.
  - `test_reprocess_start_after_first_change_is_422`.
  - `test_reprocess_of_another_users_recording_is_404`.
  - `test_preview_reports_first_changed_and_selectable` for three option sets.
  - `test_concurrent_reprocess_creates_one_run`: two sessions call `start_reprocess` concurrently. One run is created, the other raises `RunInProgress`, and the version count is 1. The order is fixed: insert and flush the run first, so the unique index arbitrates, and only then snapshot. If anything after the snapshot raises, roll back and remove the new version dir.
  - `test_rerun_logs_to_its_own_file`.
- [ ] **Step 2–5:** see them fail, implement, see them pass, commit.

### Task 4: Pipeline correctness for a later run

**Files:**
- Modify: `vts/db/repo.py` (`upsert_recording_for_task`), `vts/pipeline/processor.py` (`_try_donor_clone`), `vts/pipeline/rerender.py`, `vts/pipeline/steps/speaker_match.py` (`_record_automatic_decisions`), noise-label lookup
- Test: `tests/test_rerun_pipeline.py`

**Interfaces:**
- Produces three rules:
  - `upsert_recording_for_task(task)` sets `source_task_id` only when the recording's pointer is NULL or the task is the recording's newest run.
  - Rerender, auto-decisions and noise read the decisions by recording (`decisions_for_recording`, `speaker_names_for_recording`). The by-task variants remain only where the meaning is "this run".
  - `_try_donor_clone` returns early when the task's recording has any other run.

- [ ] **Step 1: Failing tests.**
  - `test_reindex_of_an_older_run_does_not_move_the_pointer`.
  - `test_rerun_from_diarization_rebinds_known_speakers`: a recording whose first run bound SPEAKER_00 to a person with a voice sample. Reprocess from diarization (fake the diarization and embedding steps the way existing matching tests do). After the run, the new decisions bind the person automatically, the version's `decisions.json` holds the old decision, and the run did not stop in awaiting_input.
  - `test_rerun_from_prompts_keeps_speaker_names_in_rerender`: names come from the recording's decisions.
  - `test_donor_clone_skipped_for_a_second_run`.
  - The same scenario with the first task deleted (`source_task_id` NULL) passes (Review Focus 5).
- [ ] **Step 2–5.**

### Task 5: A rerun's end — completion, failure, Retry, cancel

**Files:**
- Modify:
  - `vts/services/reprocess.py`: the hooks.
  - `vts/db/repo.py`: `_sync_recording_state` consults the hooks for a run with `options.base_version`.
  - `vts/pipeline/processor.py`: the completion path calls `on_rerun_completed`.
  - `vts/delivery/queue.py`: `enqueue_deliveries` honours `resend`.
  - `vts/api/routers/tasks.py`: resume calls `on_rerun_retry`.
  - `vts/api/_helpers/recordings.py`: `cancel_and_delete_run` / `delete_task` call `on_rerun_deleted` before the delete.
- Test: `tests/test_rerun_lifecycle.py`

**Interfaces:**
- `async def on_rerun_completed(session, run) -> None`: `mark_recording_new(recording)`, then the state goes to complete via the existing sync. The version stays on disk.
- `async def on_rerun_failed(session, run) -> None`:
  - `snapshot_version(reason=f"partial-{run.id}", include_asr=True)`. The run's partial outputs are kept for Retry.
  - `restore_version(base_version)`, which brings back the previous content, the previous state and the previous `source_task_id`.
  - Records `options.partial_version` on the run.
  - The recording state is the base state: **not** incomplete.
- `async def on_rerun_retry(session, run) -> None`: when `options.partial_version` is set, it calls `restore_version(partial_version)` and sets `source_task_id = run.id`, then the normal resume proceeds. Steps that completed before the failure keep their files and skip.
- `async def on_rerun_deleted(session, run) -> None`:
  - If the run is unfinished, or failed, and is the newest run, call `restore_version(base_version)`.
  - A completed rerun's deletion changes nothing: its results are current.
- `enqueue_deliveries(..., run)`: when `run.options.get("resend") is False`, it only enqueues targets whose `deliver_to` is absent from the base version manifest's `options.delivery`.

- [ ] **Step 1: Failing tests.**
  - `test_completed_rerun_marks_new_and_keeps_version`: `seen_at` NULL, state complete, version dir present.
  - `test_failed_rerun_restores_previous_version_and_state`: everything equal to before the rerun. State complete. The run is failed and still in Processing (`view=processing` lists it). `GET /api/recordings/{id}/transcript` returns the old text.
  - `test_retry_after_failure_continues_without_recomputing`: a rerun from transcription fails at summarize_final. Retry. `transcribe_segments` is not run again (spy the step), and the run completes with its new transcript (Review Focus 2).
  - `test_cancel_queued_rerun_restores_exactly`: Review Focus 3. Bytes, pointers, state, `seen_at` and `listed_at` are all unchanged.
  - `test_deleting_a_completed_rerun_keeps_its_results`.
  - `test_resend_false_delivers_only_new_targets` and `test_resend_true_delivers_all`: exact target id lists.
  - `test_seen_gate_after_failed_rerun`: the page's `POST /seen` stays a no-op while the failed rerun is newest. The recording was already seen; assert `seen_at` is unchanged, not set or cleared.
- [ ] **Step 2–5.**

### Task 6: MCP gets `reprocess_recording`; `regenerate_summary` is removed

Victor, 2026-12-16: reprocessing must be available in MCP too. The old methods are either redirected or removed. Choice made: **removed**. Keeping one tool per action spares a client's model a near-duplicate, and the summary view, its only internal caller, moves to the new tool.

**Files:**
- Modify:
  - `vts/mcp/tools_registry/apps.py`: remove `regenerate_summary` (~481) and `regenerate_state` (~221), and add the new tool, placed where the recording tools live.
  - `vts/mcp/ui/summary_main.js`: the "Regenerate…" panel calls `reprocess_recording`.
  - `docs/API.md`: the tool table, the destructive count, and the text at ~280.
  - `make ui-inventory`.
- Test: `tests/mcp/test_reprocess_recording.py`, plus an updated summary-view test.

**Interfaces:**
- **Signature:** `reprocess_recording(recording_id: uuid.UUID, start_stage: Stage | None = None, options: ReprocessOptionsIn | None = None, resend: bool = True, dry_run: bool = False) -> ReprocessResult`.
- **`ReprocessOptionsIn`:** every field is optional (language, audio_only, transcript, diarize, speaker_no_manual_stop, delivery as in `TaskCreateRequest`). `prompts` is a list of `"source:id"` strings, like the removed tool, resolved with the same helper it used.
- **Options:** the effective options are `recording.options` overlaid with the given fields.
- **`start_stage`:**
  - It defaults to `first_changed_stage(recording.options, effective)`.
  - When nothing changed and none is given, the tool raises `ToolError("nothing_changed: pass start_stage to recompute unchanged settings")`.
  - A `start_stage` after the first change raises `stage_after_change`, as REST does.
- **Result shape:**
  - `dry_run=True` returns the preview: `{first_changed, stages, error, would_start}` and creates nothing.
  - Otherwise it calls `start_reprocess` and returns `{task_id, start_stage, status: "queued"}`.
  - `wait_for_task` works on that task id.
- **Errors:** `run_in_progress`, `archived`, `no_media` and `being_edited` come as a `ToolError` whose code is the first word. MCP does not edit an unfinished run in place: the lock is a browser dialog's concern. The message for `run_in_progress` names the run id, so the client can `wait_for_task` and retry.
- **Annotations:**
  - `destructiveHint=False`: previous results go to a version and come back on failure.
  - `idempotentHint=False`.
  - `openWorldHint=True`, because it can deliver again.
- **The summary view:**
  - Its `regenerate` block is computed from the recording, not the task: available iff the recording has media, is not archived and has no unfinished run.
  - Its reason values are `archived`, `no_media`, `run_in_progress`.
  - The panel calls `reprocess_recording(recording_id, start_stage="prompts", options={prompts: refs})` and polls the returned task id as it did.

- [ ] **Step 1: Failing tests.**
  - `test_reprocess_tool_defaults_start_to_first_change`: diarize toggled → a run with `start_stage="diarization"`.
  - `test_reprocess_tool_nothing_changed_needs_start_stage`.
  - `test_reprocess_tool_dry_run_creates_nothing`: the preview is exact, and the task count is unchanged.
  - `test_reprocess_tool_works_without_a_source_task`: the first task was deleted.
  - `test_reprocess_tool_refuses_run_in_progress_naming_the_run`.
  - `test_reprocess_tool_refuses_archived_and_mediumless`.
  - `test_regenerate_summary_is_gone`: it is absent from the tool list.
  - `test_summary_view_regenerate_state_from_recording`: each of the three reasons.
  - A summary-view UI test, if one exists for the panel: it calls `reprocess_recording` with the exact arguments.
- [ ] **Step 2–5:** see them fail, implement, see them pass, commit.

### Task 7: The recording page follows the newest run

**Files:**
- Modify: `vts/static/js/record/load.js`, `record/live.js`, `record/task-state.js`, `record/tabs.js`, `record.js` (`markSeenIfDue`)
- Test: `tests/ui/scenarios/record-follows-rerun.mjs`

**Interfaces:**
- `ctx.task` is `ctx.runs[0]` when that run is unfinished (in Processing); otherwise it is the `source_task_id` run, as before.
- `mountLive` follows `ctx.task.id` and re-reads runs when an event names a run it does not know. A new run started elsewhere is therefore picked up.
- The seen latch is keyed by the run id it was taken for: `ctx.seenMarkedFor = runId`. A new completed run re-arms it.
- `APPEARS_AFTER_KEYS` gains transcript. "Appears after …" shows for any output the following run has not produced yet.

- [ ] **Step 1: Failing scenario** with a stubbed recording that has a completed run 1 and a queued rerun 2 from transcription:
  - (a) the page shows "appears after" for the transcript, not run 1's text;
  - (b) events for run 2 update About processing's newest entry;
  - (c) run 2 completes while the page is open → exactly one POST /seen;
  - (d) a rerun started from another tab (an event for an unknown run id) is picked up without a reload;
  - (e) run 2 fails: the old transcript is shown again (the server restores it; the stub serves it after the failed event), and About processing shows run 2 failed.
- [ ] **Step 2–5.**

### Task 8: Lists treat a recording's runs as one

**Files:**
- Modify:
  - `vts/api/schemas.py` and `vts/db/repo.py`: `RecordingOut.newest_run: {id, status} | None`, filled in one query for the page of rows.
  - `vts/static/js/list-rows.js`, `library.js`, `task-cards.js`: `maybeFlagNewerTask`, `insertTaskRowInOrder`, `findLibraryCardForTask`, `noteRecordingRowOpened`.
- Test: `tests/test_recordings_newest_run.py`, `tests/ui/scenarios/lists-follow-rerun.mjs`

**Interfaces:**
- Library rows carry `data-newest-run-id`. `findLibraryCardForTask(taskId)` matches `data-source-task-id` OR `data-newest-run-id`.
- An event for a run of a listed recording that is on neither attribute triggers the existing lookup. It repaints that recording's row; it does not insert a new one.
- Processing rows carry `data-recording-id`. Inserting a run's row first drops another row with the same recording id.
- `noteRecordingRowOpened` does not hide New locally while `newest_run.status` is in Processing.

- [ ] **Step 1: Failing tests.**
  - pytest: `newest_run` is exact for no run, one run and two runs. A page of 25 rows costs at most one extra query (use the existing query-counter fixture).
  - UI: (a) a rerun's events repaint the Library row: the state shows processing, then complete with New; (b) a new run's Processing row replaces the old failed row of the same recording; (c) a click on a row whose newest run failed leaves New visible.
- [ ] **Step 2–5.**

### Task 9: Stage-end cleanup

- [ ] Run `make ui-inventory` if any i18n key changed.
- [ ] Run the full pytest and the full UI suite, then append to the ledger.
- [ ] Add the release-checklist line: the migration rehearsal covers 0039–0045.

## Release checklist

- [x] The migration rehearsal covers 0039–0046 and 0045b (2026-12-22, on a copy of production: content unchanged after upgrade, downgrade and re-upgrade).
- [x] Before the tag, run 0045's duplicate-unfinished-run query read-only against the production database; it must return no rows, or 0045 refuses to upgrade:
  `SELECT recording_id, count(*) FROM tasks WHERE recording_id IS NOT NULL AND status IN ('queued', 'running', 'waiting', 'paused', 'awaiting_input', 'failed') GROUP BY recording_id HAVING count(*) > 1;`
- [ ] Release note: during a recording's first run, the prompt tabs show "appears after" until the prompts' step has run.
- [ ] Release note: with "no manual stop", recognised voices are bound to their people even when another voice of the recording stays unknown. Before, one unknown voice kept all of them unbound.
- [ ] Release note: each reprocessing keeps the previous version on disk, and Archive does not free those versions (vts-wzoc).
- [ ] Release note: a deployment that runs the web app and the worker as two units stops the worker before it upgrades: 0040 changes tables the old worker writes.
