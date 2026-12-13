# Processing and Library tabs, compact rows, reprocessing — design

Date: 2026-12-13 · Task: vts-6ybt · Builds on: vts-0ze3 (recording page,
1.14.0) · Related: vts-8h99 (media deleted on a late restart), vts-n7nz ·
Source: global UI review 2026-12-06, structural proposal S-1 (Victor approved
the direction 2026-12-06; details decided in this brainstorm).

## Intent and why

Since 1.14.0 every recording opens on its own page (`/r/{id}`), which shows
everything the expanded card did and more. The expanding cards in the task
list and the library are now a second, weaker way to read a result, and the
two lists duplicate each other: a finished task is both a task row and a
library row, the task list grows forever, and "Archive" hides nothing.

Victor's model, decided in this brainstorm:

- **Processing is the current active queue.** It holds what is still being
  processed or waits for the user. A finished recording leaves it.
- **The Library holds every recording.** Its row opens the recording page.
- **A recording can be sent back to processing** — with any settings changed —
  as long as it is not archived. Reprocessing replaces today's "Apply a
  prompt" and "Restart summary".

## The boundary between a recording and a task (decided with Victor)

- **A recording is what we have**: the source and its media; everything
  produced from it — transcript, the word-level ASR output (`asr_segments`),
  diarization, speaker bindings, processed/clean text, prompt results,
  versions; the **current recipe** (the settings that produced what is there
  now); and the user's own additions (name, tags, "seen").
- **A task is what we did**: **one processing run** — its order (settings,
  start stage, "send again"), its execution (queue, status, steps with
  timings, errors, pause, the dialog lock) and its traces (log, the delivery
  attempts it caused).
- **Test of the boundary:** deleting a task forgets the history of one run
  and loses no result; deleting a recording deletes everything.
- Consequences: a recording may have **many tasks over its life** (today the
  link is one-to-one); the recording owns the artifact directory and the ASR
  segments; the recording carries the options snapshot of its current
  content. This is the pre-split "task" separated into content (recording)
  and runs (tasks) — before the split one object was both, so re-processing
  could only overwrite itself.

## Goals

1. Two main tabs: **Processing** (replaces "Tasks") and **Library**.
2. Rows in both lists are **two-line, non-expanding**; a row opens the
   recording page in a new tab (as entry links do since 1.14.0). Two-line
   layout chosen by Victor (mock-up "B"): line 1 title + the one action;
   line 2 state (step / progress / error / waiting) or, in the Library, date ·
   duration · speakers + tags.
3. **"New" mark** on recordings not yet opened, and a **"Only new"** filter in
   the Library.
4. **"About processing"** on the recording page: the steps, timings and log
   of the last run (today's task "About" dialog content + the log tab).
5. **Reprocess dialog** on the recording page, also usable for a task that is
   queued or running.
6. **Archive** gets one meaning: free the media, keep text and results;
   reprocessing is no longer possible.

## Non-goals

- Viewing previous result versions in the UI (versions are kept on disk,
  see "Versions"; a viewer is a later task).
- The new-task form redesign (vts-esuy / review S-3).
- A "Needs attention" strip (review X-2).
- Automatic archiving after an interval (a later task; this delivery only
  makes archive and delete the only ways media goes away).
- MCP tool surface changes beyond keeping existing tools working.

## Anti-goals (a failure even if it "works")

- A finished recording silently disappears without being findable: it must
  be in the Library, marked "New".
- Reprocessing that destroys previous results without keeping them
  (Victor's rule: raw data is kept).
- Reprocessing that silently re-sends deliveries the user did not want, or
  silently skips ones they did (explicit checkbox, see below).
- A task left locked forever because a browser tab closed mid-dialog.
- A second implementation of the task settings panel for the dialog: it
  reuses the new-task form's controls (pre-filled), not a copy.

## Decided with Victor

### Lists

1. **Processing** shows tasks in: queued, running, waiting, paused,
   awaiting_input, failed. A task **leaves Processing when it completes
   successfully or when the user cancels it.** A failed task stays until
   reprocessed (or deleted): failure implies a retry; a cancelled run has
   nothing left to do but be deleted, so it does not stay. Three cancel cases
   (Victor):
   - a **new** task cancelled before leaving anything → **no recording**
     appears anywhere;
   - a **new** task cancelled after leaving some artifacts → a recording
     appears in the Library marked **"incomplete"**;
   - a **reprocessing** run cancelled → the recording returns to its
     **previous version** in full (see "Versions").
2. A completed recording goes to the **Library marked "New"**.
3. Rows: two-line (mock-up B). One action button only where the user is
   expected to act: Pause / Resume, "Resolve voices (N)", Retry after an
   error. Everything else lives on the recording page.
4. No expanding cards anywhere.

### "New" and the filter

5. A recording is **new until its owner first opens its page**. Seeing the
   row in a list does not count.
6. **"Only new"** checkbox next to the Library's other filters, server-side
   like them.
7. Builder's calls Victor accepted: existing recordings are marked as seen
   at migration (otherwise the whole library is "new" on release day);
   a completed **reprocessing makes the recording new again**; the mark is
   per owner — an admin acting as a user (`as_user`) does not mark it seen.

### Reprocessing

8. **Dialog** with the same settings panel as a new task — preset, language,
   transcript, diarization, prompts, delivery, audio-only where applicable —
   **without tags** (tags change without processing). Pre-filled with the
   recording's current settings.
9. **"Start from…"** — a dropdown attached to the start button, listing the
   pipeline stages. After a settings change it auto-selects the stage of the
   **first changed parameter**; earlier stages stay selectable, later ones
   are disabled. With no changes, **every** stage is selectable (this is how
   "restart summary" is done now: "Start from: summary").
10. "Apply a prompt…" and "Restart summary" disappear as separate actions;
    the reprocess dialog covers both.
11. **"Send again"** checkbox, **on by default**: when the run reaches
    delivery, deliveries are re-sent only if it is checked.
12. **Re-diarization** runs automatic speaker matching again, so known people
    re-bind themselves; unresolved voices make the task wait for labelling in
    Processing as for a new task.
13. **Reprocessing a finished recording creates a new run** — a new task of
    the same recording (not a new recording), whether or not an earlier task
    still exists. Because results, ASR segments and the options snapshot
    belong to the recording, a new run can start from **any** stage, also for
    a recording whose earlier task was deleted; the dialog is pre-filled from
    the recording's options snapshot.
14. **Task already exists and is not finished:**
    - **Queued:** while the dialog is open the task is **locked** and does
      not start; closing without changes unlocks it.
    - **Running:** the user is warned "The task is already running; if you
      change the settings it will be restarted." On confirm the task is
      **paused and locked** (pause takes effect between steps — the current
      step finishes first) and the dialog opens. On close:
      no changes → unpause;
      changes reaching a stage **earlier** than the current position →
      restart from that stage;
      changes only **later** than the current position → simply continue
      with the new settings.
    - Available while the recording is **not archived** (needs the media).
15. Approach: **A′** — editing an unfinished run happens in place; reprocessing
    a finished recording is a new run (see Approaches).
16. **"About processing"** on the recording page is the **history of runs**:
    the latest expanded, earlier ones collapsed, for as long as their tasks
    exist.

### Media

17. **Media lives until archive.** The `media_ttl_hours` deletion at the end
    of a run goes; only archive and delete remove media (fixes vts-8h99). The
    cost — disk growth, including video when "audio only" is off — is
    accepted; freeing space is the manual "Archive". A later task may add
    automatic archiving with an interval chosen from a predefined list.

### Versions

18. Before a reprocessing run replaces anything, the recording's current
    results (transcript, processed/clean text, summary, prompt results, the
    speaker bindings snapshot, and — before re-transcription — the ASR
    segments as compact JSON) are **copied into a versions folder** of the
    recording. Not shown in the UI in this delivery.
19. **Consistency during a reprocessing run (Victor):** the recording shows
    only **this run's** state — what it took over unchanged (stages before
    "Start from…") and what it has recomputed so far; outputs not yet
    recomputed show "appears after …", never the old version mixed in.
    **If the run fails or is cancelled, the previous version is shown again in
    full** (restored from the version copy). This applies to the page, the
    Library row, search and the MCP read tools alike.

## Builder's calls (Victor may correct)

- **"Send again" unchecked:** targets newly added in the dialog still get
  their first delivery; earlier targets get nothing. **Checked:** every
  target gets the result again (no per-variant change detection).
- **Lock lifetime:** the dialog holds the lock with a heartbeat; without a
  heartbeat for a few minutes (e.g. the tab was closed) the lock expires on
  its own: a task that was paused for the dialog stays paused (the user sees
  it in Processing with Resume), a queued one returns to the queue. A second
  dialog on the same task sees "being edited".
- **awaiting_input** is handled like paused for the dialog.
- **Archive** becomes a recording-level action (works for a recording
  without a task too): removes media, keeps text and results, keeps the
  recording in the Library with an "archived" note; reprocess is disabled.
  The task (if any) leaves Processing.
- **Delete** from the Library deletes the recording and its task (as delete
  does today).
- **Stages in "Start from…"** (user-facing groups over the DAG in
  `vts/pipeline/types.py`): Download (download … segment_audio),
  Transcription (detect_language, transcribe_segments), Diarization
  (diarize, merge_transcript), Speaker matching (match_speakers), Clean
  text (prepare_summary_chunks … pack_window_notes), Prompts (finalize:*),
  Delivery (after completion). Parameter → first stage: audio_only →
  Download; language / transcript → Transcription; diarize → Diarization;
  speaker_no_manual_stop → Speaker matching; prompts → Prompts (only the
  added/changed prompts' finalize steps; removed prompts' results move to
  versions); delivery targets → Delivery only.
- The **"New" state** is a nullable `seen_at` on the recording (owner's first
  page open), set by the page on open (not for `as_user` requests).

## Approaches (Victor picked A, then refined it to A′ with the boundary)

- A. Reprocess in place: the task's options change, steps from the chosen
  stage are reset and the task re-queued; the running-task case is pause →
  edit → restart/continue; the lock is a task field with an expiry checked by
  the worker's admission. Picked first; its downside was that earlier runs
  left no step history.
- B. Every reprocessing is a new task of the same recording. Rejected at first
  because the new task had to copy the previous task's files.
- C. A separate "run" entity inside a task. Too large a rework. Rejected.
- **A′ (final).** With the boundary above the files belong to the recording,
  so B's copying cost disappears: **reprocessing a finished recording is a new
  task** that reads the recording's artifacts and recomputes from the chosen
  stage; **editing an unfinished task stays in place** (A's lock, pause,
  restart/continue). A recording gets a run history for free.

## Constraints

- **Ownership migration.** Today a recording inherits its task's
  `artifact_dir` and the link is one-to-one (`recordings.source_task_id`,
  unique); `asr_segments` cascade from the task; the options live only on the
  task. The migration moves ownership to the recording (artifact dir, ASR
  segments, an options snapshot), allows many tasks per recording, and
  changes task deletion to stop removing the recording's files/segments when
  the recording stays. Delete-from-Library still removes everything.
- Reprocess needs the media file on disk (`has_media`); a recording without
  media (archived, or never had any) cannot be reprocessed — the action is
  disabled with the reason shown.
- Reuse, not copy: the dialog reuses the new-task form's settings controls
  and the stage-dependency rules (`stage_dependency_error`); rows reuse the
  existing runtime/progress computation; menu actions stay the by-id
  functions from vts-0ze3.
- Speaker bindings belong to the recording (vts-0ze3 / 0038); voice
  numbering follows the stored transcript (10b).
- Light and dark theme; ru/en/de; phone layout; public repo rules; build-less
  frontend (the recording page is an ES module; list code is classic scripts).
- MCP tools keep working: `regenerate_summary` maps onto the new reprocess
  backend ("start from prompts"); `list_tasks` / `get_status` unchanged in
  shape.

## What is left to the builder

- The exact backend API for reprocess and lock (endpoint shapes, lock field
  and expiry, heartbeat interval), how a new run seeds itself from the
  recording's artifacts and skips stages before the start stage, and how
  "restart from stage X" of an unfinished task resets its step state.
- Schema details of the ownership migration (where ASR segments and the
  options snapshot live, how `source_task_id` becomes "latest run" or a
  separate runs relation), keeping MCP and API readers working.
- The order of delivery: this is large — splitting into stages that each
  ship working software (e.g. ownership migration + media retention first;
  then tabs/rows/"New"; then the reprocess dialog) is the builder's plan.
- How "continue with new settings" is applied to a paused task whose current
  position is before the changed stage.
- Versions folder layout and naming inside the recording's artifact dir.
- The Processing list query (status filter server-side), paging, and what
  happens to today's task-list filters (status filter becomes redundant;
  keep search by name).
- Where "About processing" sits on the recording page (a tab or a section of
  About) and how it reads steps of a task that no longer exists (show
  nothing / "processed before …").
- Tests: Python for reprocess/lock/versions/seen_at/media retention; UI
  scenarios for the two tabs, rows, "New" + filter, the dialog's "Start
  from…" auto-selection, the running-task warning, lock expiry, "Send again".
