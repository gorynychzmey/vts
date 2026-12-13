# Recording owns its content — Stage 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the recording the owner of everything a run produces, so that a recording can have many runs (tasks) and outlive any of them, and keep media until archive. This ships as its own release, and nothing changes in the UI.

**Architecture:** Add ownership links from content to the recording: `tasks.recording_id` (a task is one run of one recording), `asr_segments.recording_id`, and an options snapshot `recordings.options`. Backfill them from today's one-to-one link. Switch the pipeline's segment readers and writers to the recording. Change task deletion so that a run can be deleted without losing the recording's content. Remove the end-of-run media deletion.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, pytest on real Postgres.

**Spec:** `docs/superpowers/specs/2026-12-13-processing-library-reprocess-design.md`. This plan implements the "boundary" section, "Media" (decision 17), and the "Ownership migration" constraint. Stage 2 (the Processing/Library tabs, rows, "New") and Stage 3 (reprocessing) get their own plans on top of this one.

## Global Constraints

- **Test of the boundary** (spec): deleting a task forgets one run and loses no result; deleting a recording deletes everything.
- Media goes away only through archive or delete. Nothing deletes it at the end of a run (fixes vts-8h99).
- A migration must leave every existing recording readable exactly as before: same transcript, results, speakers and duration through every API and MCP reader.
- Public repo: no private infra in code, comments, tests or docs. Everything in git is in English. Stage paths explicitly with `git add <paths>`.
- Work in a worktree on branch `feat/recording-owns-content`. Run tests with that worktree's `.venv/bin/python -m pytest`. Before a full run, check `pgrep -af "python -m pytest"`: the test database is shared.
- Bump the version once, in the merge-prep commit (Task 7).

## Review Focus

1. **A recording whose task was deleted before this release** (`source_task_id IS NULL`). Its ASR segments are already gone (they cascaded with the task), and it has no options. Expected: still readable, `options` is NULL, and nothing crashes on the missing segments. Pinned in Tasks 3 and 4.
2. **Two runs of one recording.** A second task bound to the same recording must not create a second recording, must not violate a unique index, and must write segments the first run can no longer see. Pinned in Tasks 2 and 3.
3. **Deleting a failed first run that left nothing.** The recording must go too (spec, cancel case 1). Deleting a run of a recording that has content must keep the recording, its files and its segments. Pinned in Task 5.
4. **Donor clone** (a cross-user same-source shortcut). It must copy segments onto the NEW task's recording, never the donor's. Pinned in Task 3.
5. **Migration on a populated database** (prod rehearsal as in 0038): the backfill attributes every row whose task still exists, runs quickly, and downgrades cleanly. Pinned in Tasks 2–4 plus the Task 7 rehearsal.

---

### Task 1: Media lives until archive

**Files:**
- Modify: `vts/pipeline/processor.py` (remove the `_cleanup_media` call at the end of a run and the method), `vts/core/config.py` (remove `media_ttl_hours`), the config docs that mention `media_ttl` (grep `media_ttl` in `docs/`, `config.yaml`, `deploy/`).
- Test: `tests/test_media_retention.py` (new).

**Interfaces:**
- Produces: no setting `media_ttl_hours`. A stale `media_ttl:` key in a deployed `config.yaml` is ignored (the settings model has `extra="ignore"`; verify that `_YamlSource` does not reject unknown keys).

- [ ] **Step 1: Write the failing tests.**
  - `test_a_run_keeps_media_older_than_the_old_ttl`: a media file with mtime 100 h ago in a task's media dir, run the processor's end-of-run path (use the narrowest seam that executes it). The file still exists.
  - `test_settings_ignore_a_stale_media_ttl_key`: settings built from a yaml containing `media_ttl: {hours: 72}` load without error.
  - `test_archive_still_removes_media`: `_archive_task_artifacts` removes the media file (regression guard).
- [ ] **Step 2: Run them.** Expected: the first one fails.
- [ ] **Step 3: Implement.** Grep for `media_ttl` until the only remaining hits are historical changelog/docs entries.
- [ ] **Step 4: Run** the new file plus `tests/test_config*.py tests/test_archive_keeps_recording.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: media lives until archive; no deletion at the end of a run (vts-8h99)`.

### Task 2: A task is a run of a recording (`tasks.recording_id`)

**Files:**
- Create: `alembic/versions/0039_tasks_recording.py` (`down_revision = "0038_match_decisions_recording"`; verify with `alembic heads`).
- Modify: `vts/db/models.py` (`Task.recording_id`), `vts/db/repo.py` (`create_task`, `upsert_recording_for_task`, new readers).
- Test: `tests/test_task_recording_link.py` (new), and a migration test modelled on `tests/test_match_decision_recording.py`'s migration part.

**Interfaces:**
- Column `tasks.recording_id UUID NULL REFERENCES recordings(id) ON DELETE CASCADE`, index `ix_tasks_recording (recording_id, created_at)`. Deleting a recording deletes its runs. NULL only for legacy tasks that never had a recording.
- Backfill: `UPDATE tasks t SET recording_id = r.id FROM recordings r WHERE r.source_task_id = t.id`.
- `recordings.source_task_id` keeps meaning "the run whose results are current". The partial unique index stays: one recording per task still holds.
- `create_task` sets `task.recording_id` to the recording it creates. New `Repo.create_task_for_recording(recording, options, …) -> Task` creates a run for an EXISTING recording (used by Stage 3; here only by tests) and sets no new recording.
- `upsert_recording_for_task(task)` resolves the recording through `task.recording_id` first, then falls back to `source_task_id` (legacy). It never creates a second recording for a task that has `recording_id`.
- Readers: `Repo.tasks_for_recording(user_id, recording_id) -> list[Task]` (newest first) and `Repo.latest_task_for_recording(user_id, recording_id) -> Task | None`.

- [ ] **Step 1: Write the failing tests.**
  - `test_create_task_links_its_recording`.
  - `test_second_run_of_a_recording_reuses_it`: `create_task_for_recording` and then `upsert_recording_for_task` on the new task. Exactly one recording; `source_task_id` equals the new task id; `tasks_for_recording` returns both runs, newest first.
  - `test_deleting_a_recording_deletes_its_runs`.
  - Migration test: backfill fills `recording_id` for linked tasks, leaves legacy tasks NULL; downgrade, then upgrade again.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests and `tests/test_recordings.py tests/test_recording_state.py tests/test_list_tasks_page_repo.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: a task is a run of a recording (vts-6ybt)`.

### Task 3: ASR segments belong to the recording

**Files:**
- Create: `alembic/versions/0040_asr_segments_recording.py`.
- Modify: `vts/db/models.py` (`AsrSegment.recording_id`; `task_id` becomes `ON DELETE SET NULL`, nullable), `vts/db/repo.py` (`add_asr_segment`, `has_segment`, `get_task_segments`, `clone_asr_segments`), `vts/pipeline/steps/transcription.py` (the four `get_task_segments` call sites, ~400/453/597/641), `vts/pipeline/processor.py` (~776, donor clone), `vts/services/recording_backfill.py` (~88), `vts/services/source_timeline.py` (~148).
- Test: `tests/test_asr_segments_recording.py` (new) plus the migration test.

**Interfaces:**
- Column `asr_segments.recording_id UUID NOT NULL REFERENCES recordings(id) ON DELETE CASCADE` after backfill. Rows whose task has no recording are deleted by the migration; count them in the migration log. Unique becomes `(recording_id, segment_index)`, index `(recording_id, start_sec)`. `task_id` stays as provenance (which run wrote the row), nullable, `ON DELETE SET NULL`.
- `Repo.get_recording_segments(recording_id) -> list[AsrSegment]` replaces `get_task_segments` everywhere. `add_asr_segment(*, recording_id, task_id, segment_index, …)` upserts by `(recording_id, segment_index)`, so a second run overwrites the row for the same index. `has_segment(recording_id, segment_index)`.
- The pipeline resolves the run's recording once per step context: `st.recording_id`. Find where the step context is built and add it there.
- Donor clone copies the donor recording's segments onto the NEW task's recording.

- [ ] **Step 1: Write the failing tests.**
  - `test_segments_survive_task_deletion`: delete the task, keep the recording. `get_recording_segments` still returns the rows; their `task_id` is NULL.
  - `test_second_run_overwrites_same_index`: two runs write index 0. One row remains, with the second run's text and `task_id`.
  - `test_donor_clone_writes_to_the_new_recording`.
  - `test_resume_skips_already_transcribed_segments_of_the_recording`: the existing resume test re-expressed by recording.
  - Migration: backfill from `tasks.recording_id`; orphan rows removed; downgrade, then upgrade again.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Do NOT change segment content or the payload format.
- [ ] **Step 4: Run** the new tests and every test file touching transcription, asr payload, source timeline, recording backfill and donor clone (`grep -l "asr\|segment" tests/*.py`). Expected: PASS.
- [ ] **Step 5: Commit** `feat: ASR segments belong to the recording and survive the task (vts-6ybt)`.

### Task 4: The recording's options snapshot

**Files:**
- Create: `alembic/versions/0041_recordings_options.py`.
- Modify: `vts/db/models.py` (`Recording.options JSON NULL`), `vts/db/repo.py` (`upsert_recording_for_task`), `vts/api/schemas.py` + serialization (`RecordingOut.options: dict | None`).
- Test: `tests/test_recording_options.py` (new).

**Interfaces:**
- `recordings.options` is the options of the run whose results are current. `upsert_recording_for_task(task)` writes `dict(task.options)` (a copy, never the same object: memory `project_json_column_inplace_mutation`). The `prompt_results` and other run-state keys a task's options may carry are stripped by `recording_options_snapshot(options: dict) -> dict` in `vts/services/recording_meta.py`. Kept: preset ref, language, audio_only, transcript, diarize, speaker_no_manual_stop, prompts, delivery. Check `TaskCreateRequest` for the full list of order fields.
- Backfill: from `tasks.options` through `tasks.recording_id` / `source_task_id`, using the same snapshot function (in SQL or a Python data migration, implementer's choice). Recordings without a task keep NULL.
- `RecordingOut.options` exposes it. Stage 3 pre-fills the dialog from it.

- [ ] **Step 1: Write the failing tests.** Snapshot written on upsert; run-state keys stripped (exact dict); a later run overwrites the snapshot; a detached legacy recording has NULL; `GET /api/recordings/{id}` returns it.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests plus the recording serialization and API tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat: the recording keeps the options of its current results (vts-6ybt)`.

### Task 5: Deleting a run versus deleting a recording

**Files:**
- Modify: `vts/api/_helpers/recordings.py` (`delete_task_with_recording`, `artifacts_removable_for_task`), `vts/api/routers/tasks.py` (~758-766), `vts/mcp/tools_registry/tasks.py` (~244), `vts/api/routers/recordings.py` (new `DELETE`).
- Test: `tests/test_delete_run_vs_recording.py` (new); the existing delete tests stay green.

**Interfaces:**
- `delete_task(session, task)`, the new name for `delete_task_with_recording`, deletes the run. Its recording is deleted too only when it has no content of its own: not listed (`listed_at IS NULL`) AND no other runs. That is spec cancel case 1; a first run that failed or was cancelled before any text leaves nothing behind. Otherwise the recording, its directory and its segments stay. If the deleted task was the recording's `source_task_id`, that pointer moves to the newest remaining run (or NULL). Files are removed only when the recording is removed.
- `DELETE /api/recordings/{recording_id}` → `{"status": "deleted"}` deletes the recording, all its runs (cascade), its files, segments, chunks and bindings. 404 for another user's recording. This is what the Library's Delete will call in Stage 2. Note that today's Library delete deletes through the task; keep that working until Stage 2 switches it.
- Behaviour change to pin explicitly: today `DELETE /api/tasks` on a finished task also deletes its listed recording (vts-t4kg). After this task it deletes only the run, and the listed recording stays. The web UI's Delete on a task card today means "delete everything", so until Stage 2 lands the task-card Delete must call the NEW recording delete when the task has a recording. Change `deleteTaskConfirmed`'s endpoint choice in `vts/static/js/task-actions.js` accordingly. The MCP `delete_task` tool keeps meaning "delete everything": update its docstring and route it to the recording delete.

- [ ] **Step 1: Write the failing tests.**
  - `test_deleting_an_empty_first_run_removes_its_recording`.
  - `test_deleting_a_run_keeps_a_listed_recording_and_its_files`, with an exact file list and segment count.
  - `test_deleting_the_current_run_moves_source_task_to_the_previous_run`.
  - `test_delete_recording_removes_everything`: files, segments, chunks, bindings, runs.
  - `test_delete_recording_of_another_user_is_404`.
  - UI scenario update: a task card's Delete sends `DELETE /api/recordings/<id>` for a task with a recording.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, every existing delete test, `tests/mcp`, and the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: deleting a run keeps the recording; recordings have their own delete (vts-6ybt)`.

### Task 6: Readers stop assuming one task per recording

**Files:**
- Modify: every reader that goes recording → task through `source_task_id` and assumes it is the only run. Grep `source_task_id` across `vts/` and classify each hit as "current run" (keep) or "any run" (switch to `tasks_for_recording`).
- Test: extend the touched modules' tests with a two-run recording.

**Interfaces:**
- No new public API. The rule: content comes from the recording, and "the task" shown for a recording is `source_task_id`, the run whose results are current.

- [ ] **Step 1: Write the failing tests** for each switched reader. A two-run recording, where the older run failed and the newer completed, shows the newer run's state, and nothing errors.
- [ ] **Step 2: Run them.** Expected: FAIL where a reader picked the wrong run.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full pytest suite. Expected: PASS.
- [ ] **Step 5: Commit** `fix: recording readers pick the current run explicitly (vts-6ybt)`.

### Task 7: Merge prep

- [ ] **Step 1:** Run `make ui-inventory` and commit if changed.
- [ ] **Step 2:** Rehearse migrations 0039–0041 on a copy of the production database, the way 0038 was done. Dump read-only and restore into a scratch database on the test Postgres. Point `VTS_DATABASE_URL` + `VTS_ENVIRONMENT=dev` at it and verify where settings point BEFORE running alembic. Upgrade, check the counts (tasks linked, segments attributed, orphans removed, options snapshots), downgrade, upgrade. Drop the scratch database and delete the dump. Report the counts.
- [ ] **Step 3:** Rebase on `main`, re-read `__version__`, bump the minor version, run the full pytest and UI suites, then merge.
