# Recording page — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One in-app page at `/r/{id}` that shows a recording (finished or still processing) with media, transcript, results, speakers and actions, replacing the server-rendered `/player` page and the expanded card as the way to open a recording.

**Architecture:** The SPA shell is served for `/r/{id}`; classic scripts boot a reduced session context and hand over to an ES module (`vts/static/js/record.js` plus `vts/static/js/record/*.js`), which reuses the classic globals: i18n, `api()`, the SSE stream, runtime progress, dialogs and menu actions. Shared actions and live-progress patches move from "find the card element" to "act by id", so cards and the page run one implementation. The flip (entry links, `/player` redirect, removal of the server player) is the last task and lands as one commit.

**Tech Stack:** FastAPI, SQLAlchemy async, pytest; build-less browser JS (classic scripts plus the first ES module); Playwright `tests/ui`.

**Spec:** `docs/superpowers/specs/2026-12-09-recording-page-design.md` (decisions 1–9 and "Builder's calls" are binding).

## Global Constraints

- Work in a worktree: `git worktree add ../vts.worktrees/0ze3 -b feat/recording-page`. Run Python with that worktree's own `.venv/bin/python -m pytest`. Run `npm install` in its `tests/ui`. Never check the branch out in the primary checkout.
- vts is a public repo. Nothing names private infrastructure (hosts, `/opt` paths, what prod runs). Everything in git is English: code, comments, commit messages.
- Every user-visible string goes through an i18n key present in `vts/static/i18n/{en,ru,de}.js`. A label inside a `data-i18n` button sits in an inner `<span>`, because `applyI18n` sets `textContent` and would delete an icon.
- New DOM that classic scripts look up with `getElementById` at load time goes before the `<script>` tags in `index.html`.
- `docs/ui-inventory.md` is generated: run `make ui-inventory`, never edit it by hand.
- Light and dark theme: colours are CSS custom properties defined for both themes in `styles.css`, and nothing is hard-coded per element.
- Stage files with `git add <paths>`, never `-A` or `-a`. Bump the version once, in the merge-prep commit (Task 14), after re-reading `vts/__init__.py` on `main`.
- Untrusted text (titles, prompt names, transcript, LLM output) reaches the DOM only through `textContent`, `VtsMarkdown` or `VtsPlayerCore`, never `innerHTML`.
- Old links keep working: `/player/{id}?t=…`, `#t=…`, `?cue=…` and `?as_user=…` all land on the same sentence and user after the redirect.

## Review Focus

1. **Task deleted while its page is open** (SSE `task_status` = `deleted`). Expected: the page becomes the detached state (no log tab, actions without task entries, no progress strip), keeps the transcript, does not blank or throw. Pinned in Task 12.
2. **A deep link (`?t=`) into a recording whose transcript is not there yet** (running task). Expected: the sentence is marked and scrolled to once the transcript arrives, without re-scrolling on later growth. Pinned in Task 8 (port of `player-deeplink-late-transcript`).
3. **An admin following an old `/player/{id}?as_user=x` link in a fresh tab** (nothing in `localStorage`). Expected: every request on the page, including the `<video>` src and the SSE stream, carries `as_user=x`. Pinned in Tasks 4 and 7.
4. **Storage blocked** (`localStorage` throws: private mode, previews). Expected: the page opens on the transcript tab, and switching tabs still works. Pinned in Task 9.
5. **A prompt name or result carrying markup** (`<img onerror>`, `**`, `[x](javascript:…)`). Expected: shown as text. The tab label uses `textContent`, the body goes through `VtsMarkdown`, and no element is created from the payload. Pinned in Task 9.

---

### Task 1: Shared player core and markdown renderer under `vts/static/shared/`

**Files:**
- Move: `vts/api/_templates/player_core.js` → `vts/static/shared/player_core.js`; `vts/mcp/ui/markdown.js` → `vts/static/shared/markdown.js` (use `git mv`).
- Modify: `vts/mcp/ui/__init__.py` (`_PLAYER_CORE` and the `markdown.js` path in `summary_view_html`), `vts/api/routers/artifacts.py` (`_template("player_core.js")` reads the new path until Task 13 removes it), `vts/frontend_sources.py` (`_NOT_APP` gains `shared/player_core.js`, `shared/markdown.js`), `vts/static/index.html` (two classic tags after `status-predicates.js`).
- Test: `tests/test_shared_assets.py`.

**Interfaces:**
- Produces: globals `VtsPlayerCore` and `VtsMarkdown`, loaded on every SPA page as `<script src="/static/shared/player_core.js?v=__VTS_VERSION__">` and `…/shared/markdown.js…`. File contents are unchanged except the header comment naming the consumers.

- [ ] **Step 1: Write the failing tests** in `tests/test_shared_assets.py`:
  - `test_shared_assets_live_in_static_only`: `vts/static/shared/player_core.js` and `markdown.js` exist; `vts/api/_templates/player_core.js` and `vts/mcp/ui/markdown.js` do not.
  - `test_mcp_views_inline_the_shared_files`: `player_view_html()` contains `var VtsPlayerCore`, and `summary_view_html()` contains `var VtsMarkdown`.
  - `test_index_loads_shared_files_before_app_scripts`: in `index.html`, both tags appear before `/static/js/core.js` and carry `?v=__VTS_VERSION__`.
  - `test_shared_files_are_served` (client fixture): `GET /static/shared/player_core.js` returns 200 with a JavaScript content type.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_shared_assets.py -v`. Expected: FAIL (files not moved).
- [ ] **Step 3: Move the files and repoint the readers.** `grep -rn "player_core.js\|markdown.js" vts tests scripts` must show no reference to the old paths.
- [ ] **Step 4: Run** the new tests plus `tests/test_player_page.py tests/test_frontend_sources.py tests/mcp`, then `node tests/ui/run.mjs` filtered to `mcp-*` and `player-*`. Expected: PASS.
- [ ] **Step 5: Commit** `refactor: serve the player core and markdown renderer from vts/static/shared (vts-0ze3)`.

### Task 2: Recording media playable with the normal session

**Files:**
- Modify: `vts/api/routers/recordings.py:188` (`get_recording_media`).
- Test: `tests/test_recording_media_session.py` (new). Existing `tests/test_recording_media_signed.py` must stay green unchanged.

**Interfaces:**
- Produces: `GET /api/recordings/{id}/media` with `u`, `exp`, `sig` optional. When none of them is present, the user comes from `resolve_user_from_request(request, session, settings)` (`vts/services/auth.py`), so a session, a bearer token and `as_user` all work, and the response is the owner's media (`Cache-Control: private, max-age=600`, same content type). When any of them is present, the request takes the signed path exactly as today: every refusal is the same 404 and no session is consulted.

- [ ] **Step 1: Write the failing tests:**
  - `test_owner_session_plays_recording_media`: a recording whose `artifact_dir` holds a media file. `GET` with no params returns 200, and the body equals the file bytes.
  - `test_other_users_recording_is_404_with_session`.
  - `test_admin_as_user_plays_impersonated_recording`: an admin with `?as_user=<owner email>` gets 200.
  - `test_partial_signature_is_404_not_session` (`u` present, `sig` missing, valid session) returns 404.
  - `test_unauthenticated_without_signature_is_401` (app with OAuth on, no session).
- [ ] **Step 2: Run** them. Expected: FAIL with 422 (required params).
- [ ] **Step 3: Implement** the split in `get_recording_media`: optional query params, add `request: Request`, and pick the branch on the presence of any signed param.
- [ ] **Step 4: Run** the new and signed tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat: recording media plays with the normal session; signed link unchanged (vts-0ze3)`.

### Task 2b: Speaker bindings belong to the recording

Victor's decision (2026-12-12): everything a task produced stays with the recording, including which person each voice is. Today `match_decisions.source_task_id` is `ON DELETE SET NULL`, so deleting a task wipes the names from its surviving recording.

**Files:**
- Create: `alembic/versions/0038_match_decisions_recording.py`.
- Modify: `vts/db/models.py` (`MatchDecision`), `vts/db/repo.py` (`record_decision`, the readers below), `vts/pipeline/steps/speaker_match.py:178`, `vts/services/speaker_resolution.py:195` (writers), `vts/api/_helpers/artifact_store.py:317`, `vts/mcp/tools_registry/recordings.py:229,433`, `vts/mcp/tools_registry/apps.py:309` (recording-side readers).
- Modify also: `vts/api/_helpers/artifact_store.py:28` (`RECORDING_OWNED_RELPATHS` gains `outputs/diarization.json` and `outputs/speaker_matches.json`; Victor, 2026-12-12: archive keeps both, media and voice preview clips still go).
- Test: `tests/test_match_decision_recording.py` (new); `tests/test_match_decision.py`, `tests/test_archive_keeps_recording.py` and `tests/test_migration_*` stay green.

**Interfaces:**
- Column `match_decisions.recording_id UUID NULL REFERENCES recordings(id) ON DELETE CASCADE`, index `(user_id, recording_id)`. Deleting a recording deletes its bindings, the same rule as its transcript chunks. `source_task_id` stays as is.
- Migration backfill: `UPDATE match_decisions md SET recording_id = r.id FROM recordings r WHERE r.source_task_id = md.source_task_id AND md.recording_id IS NULL`. Rows already orphaned (`source_task_id IS NULL`) cannot be attributed and stay NULL; the migration docstring says so.
- `record_decision(..., recording_id: uuid.UUID | None)`: both writers pass `(await repo.recording_for_task(task_id)).id`.
- New readers keyed by the recording: `speaker_names_for_recording(user_id, recording_id) -> dict[str, str]`, `speaker_names_for_recordings(user_id, recording_ids) -> dict[uuid.UUID, list[str]]`, `decisions_for_recording(user_id, recording_id) -> dict[str, dict]`. Same ordering rule as the task versions (latest per label wins, id breaks ties). Recording-side readers (player blocks, MCP recording tools, `RecordingInfo.people`) switch to them, and the "names only through `source_task_id`" comments are rewritten. Task-side readers in the pipeline keep the task versions: the task and its recording are 1:1 while the task lives.

- [ ] **Step 1: Write the failing tests:**
  - `test_decision_keeps_its_recording_after_task_delete`: record a decision for a task, delete the task with the recording detached (`source_task_id` set to NULL on the recording first, as a detach does). `speaker_names_for_recording` still returns the name.
  - `test_deleting_the_recording_deletes_its_decisions`.
  - `test_backfill_attributes_existing_decisions`: run the upgrade over a row with only `source_task_id` and expect `recording_id` filled.
  - `test_archive_keeps_diarization_and_matches` (in `tests/test_archive_keeps_recording.py`): after `_archive_task_artifacts`, both JSON files exist, while the media file and `speaker_previews/*.wav` are gone.
  - `test_detached_recording_player_blocks_show_names`: `load_recording_player_blocks` for a detached recording labels the block with the bound name, not "Голос N".
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** the migration, the writers and the readers. Rehearse the migration against a copy of the schema per `project_prod_db_and_migrations` (the prod DB is on a separate host; migrations ship with the image).
- [ ] **Step 4: Run** the full pytest suite. Expected: PASS.
- [ ] **Step 5: Commit** `fix: speaker bindings belong to the recording and survive its task (vts-0ze3)`.

### Task 3: Recording-level speakers endpoint

**Files:**
- Modify: `vts/services/speaker_resolution.py` (new function), `vts/api/routers/recordings.py` (new route), `vts/api/schemas.py` (new models).
- Test: `tests/test_recording_speakers.py` (new).

**Interfaces:**
- Produces: `async def recording_speakers_view(repo: Repo, user_id: uuid.UUID, recording: Recording) -> dict`, served as `GET /api/recordings/{recording_id}/speakers` → `RecordingSpeakersOut`:
  ```python
  class RecordingSpeakerOut(BaseModel):
      label: str               # raw diarization label, e.g. "SPEAKER_00"
      display_label: str       # "Голос 1" / "Speaker 1", same numbering as the transcript
      name: str | None = None  # bound person's current name; None when unbound
      share: float | None = None  # 0..1 of diarized (or transcript) time
      is_noise: bool = False
      order: int               # first-appearance index; drives the colour

  class RecordingSpeakersOut(BaseModel):
      diarized: bool           # False → the page shows no speakers column
      speakers: list[RecordingSpeakerOut] = []
  ```
- Rules: outputs come from `Path(recording.artifact_dir) / "outputs"`. Segments are read from `diarization.json` `segments` when present (kept by archive since Task 2b; recordings archived earlier lack it), otherwise from `transcript.json` `entries` that carry `speaker`, `start` and `end`. `diarized` is true iff those segments name at least one speaker. Shares come from `speaker_shares(segments)` (`vts/services/diarization/merge.py`). Display labels come from `label_map(ordering, speaker_label_word(recording_label_language(recording)))`, ordering by first appearance. Names come from `repo.speaker_names_for_recording(user_id, recording.id)`. Noise comes from the latest decision per label in `repo.decisions_for_recording(user_id, recording.id)` (both from Task 2b). They work the same whether the task exists or not. Speakers are sorted by `order`. A recording that is not the user's returns 404.

- [ ] **Step 1: Write the failing tests**, building the outputs files in `tmp_path` and following the patterns in `tests/test_recordings.py`:
  - `test_diarized_recording_with_task_has_names_shares_and_noise`: two speakers in `diarization.json` with durations 30 s and 10 s. Expect shares 0.75 and 0.25, `name` from a saved decision, `is_noise` True on the second, and `order` 0 and 1.
  - `test_detached_recording_keeps_names`: the same recording after a detach (`source_task_id=None`, task deleted). Expect the same names and noise flags as before.
  - `test_archived_recording_falls_back_to_transcript_entries`: no `diarization.json`, `transcript.json` entries with speakers. Expect `diarized` True and shares from entry spans.
  - `test_not_diarized_recording`: entries without `speaker`. Expect `{"diarized": False, "speakers": []}`.
  - `test_other_users_recording_is_404`.
- [ ] **Step 2: Run** them. Expected: FAIL (404 route).
- [ ] **Step 3: Implement** the view and the route.
- [ ] **Step 4: Run** them. Expected: PASS.
- [ ] **Step 5: Commit** `feat: GET /api/recordings/{id}/speakers for the recording page (vts-0ze3)`.

### Task 4: `/r/{id}` serves the SPA shell; login keeps the query

**Files:**
- Modify: `vts/api/routers/pages.py`.
- Test: `tests/test_record_route.py` (new); `tests/test_index_redirect.py` stays green.

**Interfaces:**
- Produces: `GET /r/{item_id}` (`item_id: uuid.UUID`, a malformed id returns 422/404 as FastAPI does) returns the same HTML as `/`, with `__VTS_VERSION__` substituted and `NO_CACHE_HEADERS`. A helper `_spa_shell(request) -> Response` is shared by `root` and the new route. When OAuth is on and there is no session, the redirect's `next` is `path + ("?" + query if query)`, URL-quoted as today, so `next` keeps `?t=…&from=…&as_user=…`. `_safe_next` is unchanged; it accepts a plain query.

- [ ] **Step 1: Write the failing tests:**
  - `test_record_route_serves_index`: 200, the body contains `/static/js/core.js?v=<__version__>`.
  - `test_record_route_redirects_to_login_with_query` (OAuth app): `GET /r/<uuid>?t=12&from=library` returns 302, and its `Location` unquotes to `/auth/login?next=/r/<uuid>?t=12&from=library`.
  - `test_safe_next_keeps_record_query`: `_safe_next("/r/<uuid>?t=12&as_user=a@b.c")` returns it unchanged.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** `_spa_shell` and the route.
- [ ] **Step 4: Run** them together with `tests/test_index_redirect.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: serve the app shell at /r/{id}; login keeps the query (vts-0ze3)`.

### Task 5: Classic-script plumbing for a second view, and the test harness

**Files:**
- Modify: `vts/static/js/core.js`, `vts/static/js/start.js`, `vts/static/js/session.js`, `vts/static/js/live-updates.js`, `vts/static/js/task-actions.js` (`resyncAfterReconnect`), `vts/frontend_sources.py`, `tests/test_frontend_sources.py`, `tests/ui/harness.mjs`.
- Create: `tests/ui/record-stub.mjs`, `tests/ui/scenarios/runtime-view-registry.mjs`.

**Interfaces:**
- Produces (classic globals):
  - `recordPageId() -> string`: the id from `location.pathname` matching `^/r/([0-9a-f-]{36})/?$`, else `""`.
  - `start.js`: `if (!recordPageId()) void bootstrap();`. On a record URL the module boots instead.
  - `async function loadUserContext()` in `session.js`: `checkServerVersion`, `loadMe`, `loadAdminPanel`, status-config flags, tags (reset and load), `loadPrompts`. `refreshAll()` calls it first and then keeps its own list-specific remainder unchanged.
  - `async function bootstrapCommon()` in `bootstrap.js`: the first five lines of `bootstrap()` (i18n, `applyI18nToPage`, locale control, version label). `bootstrap()` calls it.
  - `applyAdminUser()` and `resetAdminUser()`: on a record page, `location.assign("/")` after storing the choice, instead of `refreshAll()`.
  - `onServerEvent(type: string, handler: (payload: object) => void)` in `live-updates.js`: the handler is kept in a registry, attached to every `EventSource` that `connectEvents()` creates (so it survives reconnects), and gets the parsed JSON.
  - `onEventsResync(handler: () => void)`: called by `resyncAfterReconnect()`. On a record page, `resyncAfterReconnect()` only runs these handlers; it never calls `loadFirstPage()`.
  - Runtime views: `registerRuntimeView(taskId: string, view: {runtime: object, render: () => void}) -> () => void` (returns unregister). The seven progress patchers (`patchTaskProgress`, `patchSegmentProgress`, `patchTaskPhase`, `patchLlamaModelProgress`, `patchTranscribeProgress`, `patchSummaryProgress`, `patchDiarizeProgress`) apply the same mutation to every target from `runtimeTargets(taskId)`: the card (`{runtime: taskEl._runtime, render: () => renderTaskRuntime(taskEl)}`) plus registered views. Card behaviour is unchanged.
  - `frontend_script_paths()` follows static relative imports (`import … from "./x.js"`, `import "./x.js"`) of `type="module"` scripts recursively and appends each file once, after its importer. `test_every_app_file_is_loaded` compares paths relative to `vts/static/js`, recursively (`rglob`).
- Produces (tests/ui):
  - `harness.mjs`: the stub server answers `/r/<anything>` with the processed `index.html`; `openPage(browser, baseUrl, viewport, path = "/")`.
  - `record-stub.mjs`: `startRecordServer({ api: {path: json}, media?: {path: Buffer}, onRequest? }) -> {server, baseUrl, requests: string[], push(type, data), close()}`. It holds `/api/events` open (pattern from `library-live-stub.mjs`), logs every request path with its query, serves `/r/*` as the shell, and returns 404 JSON for unknown API GETs, so a scenario sees fallback paths.

- [ ] **Step 1: Write the failing tests:** in `tests/test_frontend_sources.py`, `test_module_imports_are_followed` (an `html` override with a module tag importing a temp sibling; both paths returned, importer first) and the recursive `test_every_app_file_is_loaded`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** the Python side, then the classic globals above. Write the self-check `tests/ui/scenarios/runtime-view-registry.mjs`: on `/` with one running task card, register a view for that task id, push `transcribe_progress` through `record-stub`, and assert both the card's progress text and the view's `runtime.transcribe.current` updated. Also assert that after a forced reconnect (close the stream server-side) a handler registered with `onServerEvent` still receives a pushed event.
- [ ] **Step 4: Run** the Python tests and the full `node tests/ui/run.mjs`. Expected: all green. This task must not change any existing scenario's outcome.
- [ ] **Step 5: Commit** `refactor(ui): second-view plumbing — user context, event registry, runtime views (vts-0ze3)`.

### Task 6: Menu actions work by id

**Files:**
- Modify: `vts/static/js/task-actions.js`, `vts/static/js/share.js`, `vts/static/js/task-tabs.js`, `vts/static/js/restart-final.js`, `vts/static/js/task-cards.js` (wiring only), `vts/static/js/tags.js` (`saveCardTags` via the new helper).
- Create: `vts/static/js/recording-actions.js` (classic; its tag goes right after `task-actions.js` in `index.html`).
- Test: `tests/ui/scenarios/actions-by-id.mjs` (new); existing scenarios `share-dialog`, `restart-dialog`, `rename-survives-media-title`, `library-follows-delete-and-user-switch` and the tag/delete/archive ones are the regression net.

**Interfaces (all classic globals):**
- `async deleteTaskConfirmed(taskId) -> boolean`: confirm, DELETE, and true iff `results[taskId] === "deleted"`. `removeTask(taskId)` becomes this plus the existing card aftermath.
- `async archiveTaskConfirmed(taskId) -> boolean`; `archiveTask` is this plus aftermath.
- `async restartSummaryConfirmed(taskId, mode) -> {status} | null` (null when the user declined); `restartSummary` is this plus aftermath.
- `async downloadMediaFrom(path, fallbackId, title, btn)`: the body of today's `downloadMedia`, with the URL passed in. `downloadMedia(taskId, title, btn)` calls it with `/api/tasks/{id}/media`.
- `openRestartFinalDialog(task, { onDone } = {})`: `onDone(taskId)` runs after a successful submit, and defaults to today's behaviour.
- `async renameRecording(recordingId, name) -> RecordingOut` (PATCH `/api/recordings/{id}` with `{display_name}`); `async saveRecordingTags(recordingId, names) -> TagOut[]`.
- Share source: `openShareDialog(source)`, where `source = { key: string, options: [{tab, view?, label}], loadText(option) -> Promise<string>, fileBase: string, pageUrl?: string }`. `cardShareSource(taskEl, taskId)` (in `task-tabs.js`) builds it from `collectShareOptions` and `loadShareContent`. `shareTabArtifact(source, option, preparedText)` takes the source. When `pageUrl` is set, the dialog shows a "Copy link" button (`share.copy_link`, toast `share.link_copied`) that copies it with `copyTextToClipboard`. Cards pass no `pageUrl`, so the card dialog looks exactly as before.

- [ ] **Step 1: Write the failing scenario** `actions-by-id.mjs` on `/` with an empty task list (no cards). Use `page.on("dialog", d => d.accept())`. Call `deleteTaskConfirmed("t1")` against a stub answering `{results: {t1: "deleted"}}` and assert it resolves `true`, exactly one `DELETE /api/tasks` was sent, and no `GET /api/tasks` followed. Then call `openShareDialog({key: "x", options: [{tab: "summary", label: "Summary"}], loadText: async () => "hello", fileBase: "x", pageUrl: "http://h/r/1"})`, assert `#share-dialog` is open with one option and a visible copy-link button, click it, and assert the clipboard reads `http://h/r/1` (grant `clipboard-read`/`clipboard-write`).
- [ ] **Step 2: Run** it. Expected: FAIL (functions undefined).
- [ ] **Step 3: Implement** the split and rewire the card handlers to the new functions.
- [ ] **Step 4: Run** the full `node tests/ui/run.mjs` plus `tests/test_i18n_keys.py`. Expected: all green, including every card scenario unchanged.
- [ ] **Step 5: Commit** `refactor(ui): menu actions and the share dialog work by id (vts-0ze3)`.

### Task 7: The page boots — shell, resolution, header, close

**Files:**
- Create: `vts/static/js/record.js` (module entry), `vts/static/js/record/load.js`, `vts/static/js/record/header.js`.
- Modify: `vts/static/index.html` (a `<section id="view-record" hidden>` inside `<main>` with the skeleton: header row, `.record-main` and `.record-side` regions, and a not-found block, placed before the scripts; plus `<script type="module" src="/static/js/record.js?v=__VTS_VERSION__"></script>` after `start.js`), `vts/static/styles.css` (`.record-*` layout: two columns ≥ 900px with side column 300px, one column below), i18n files.
- Test: `tests/ui/scenarios/record-boot-skips-list.mjs`, `tests/ui/scenarios/record-close-tab.mjs`.

**Interfaces:**
- `record/load.js`: `async resolveRecording(id) -> {recording, task}`. First `GET /api/recordings?task_id=<id>&limit=1`, and if `items[0]` exists that is the recording. Otherwise `GET /api/recordings/<id>`. Then `task = recording.source_task_id ? GET /api/tasks/<tid> : null`, with 404 → null. It throws `RecordNotFound` when neither lookup finds a recording.
- `record.js`: when `recordPageId()` is set, it adopts `as_user` from the query into `state.actingAs` for this tab (not written to storage), runs `await bootstrapCommon(); await loadUserContext(); connectEvents();`, hides the list views (`#view-tasks`, `#view-library`, `.main-tabs`, the new-task form), shows `#view-record`, resolves, and canonicalises with `history.replaceState(null, "", "/r/" + recording.id + location.search + location.hash)`. It sets `document.title` to the recording name and renders the header. It exports `mountRecordPage(ctx)` for the other modules, where `ctx = {recording, task, speakers, refresh(): Promise<void>}`.
- `record/header.js`: `renderHeader(ctx)`. The title comes from `displayNameFor(recording.title, recording.source_url)`. The meta line holds a status chip (task status via the existing status label helper; "complete"/"incomplete" from `recording.state` when there is no task), `formatDuration(duration_sec)`, the speaker count (filled in Task 10) and tag chips. Back link: "← Tasks", or "← Library" when the URL has `?from=library`, with `href="/"`. On click it writes `localStorage["vts.mainView"] = "tasks" | "library"` (the key `library.js:117/780` restores the list tab from; try/catch) before navigating. `goBack()` is exported for reuse. "Close tab" (`record.close_tab`): `window.opener?.focus()`, `window.close()`, then after 150 ms, if `!window.closed`, `goBack()`.
- i18n keys: `record.back_tasks`, `record.back_library`, `record.close_tab`, `record.not_found`, `record.not_found_hint`.

- [ ] **Step 1: Write the failing scenarios.**
  - `record-boot-skips-list.mjs`: `startRecordServer` with a finished recording and its task. Open `/r/<taskId>`. Assert `#view-record` is visible and `#view-tasks` is hidden. The URL path becomes `/r/<recordingId>`. The `<h1>`/title shows the recording name. `requests` contains no bare `/api/tasks?` list call and no `/api/recordings?` call other than the `task_id=` lookup. No `pageerror`.
  - `record-close-tab.mjs`: open `/r/<id>` directly (not script-closable) and click Close. Assert navigation to `/`. Then open it from a page via `window.open` and click Close. Assert the popup closed (`page.isClosed()`).
  - Add to the boot scenario: with `?as_user=x@y` in the URL and empty storage, every `requests` entry under `/api/` carries `as_user=x%40y`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full UI suite and `tests/test_frontend_sources.py tests/test_i18n_keys.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(ui): recording page shell at /r/{id} (vts-0ze3)`.

### Task 8: Media and the transcript tab

**Files:**
- Create: `vts/static/js/record/media.js`, `vts/static/js/record/deeplink.js`.
- Modify: `record.js`, `index.html` skeleton (media slot, autoscroll toggle with an inner-span label), `styles.css` (sticky mini-player), i18n.
- Test: new scenarios `record-transcript.mjs` (ports `player-behaviour`), `record-deeplink.mjs` (ports `player-deeplink` and `player-deeplink-late-transcript`), `record-rebuild-numbering.mjs`, `record-transcript-only.mjs`. Read each old `player-*.mjs` and carry over every assertion that is not about server-rendered markup.

**Interfaces:**
- `deeplink.js`: `readDeepLink(location) -> {seconds: number|null, cue: string|null}`. It reads `?t`, `#t`, `?cue` and `#cue`, query first. A malformed `t` gives `null`, never 0. The rules are the same as `vts/api/_templates/player.js`.
- `media.js`: `mountMedia(ctx, slotEl) -> {player, setMediaAvailable(bool)}`. When `recording.has_media`, it creates `<video controls>` or `<audio controls>`, choosing by the extension of `recording.source_url` with `video` as the default (`media_kind` equivalent: `.m4a|.mp3|.wav|.ogg|.opus|.flac|.aac` → audio). `src = buildPath("/api/recordings/" + id + "/media")`, with no autoplay. `VtsPlayerCore.create({container: transcriptPanel, media, autoscrollToggle})` gets its blocks from `GET /api/recordings/<id>/entries` (`.blocks`). On a media `error` or `setMediaAvailable(false)` it calls `player.detachMedia()` and shows `record.media_unavailable`. Mini-player: an `IntersectionObserver` on the media slot toggles `.record-media.is-mini` (fixed, bottom on desktop, top on phone) once the slot leaves the viewport. Audio always uses the compact bar.
- After the first render, `player.showCited(readDeepLink(location))` runs if either value is set, and it switches to the transcript tab regardless of the remembered tab.

- [ ] **Step 1: Write the failing scenarios.** Each serves a small audio fixture (reuse whatever `player-behaviour.mjs` serves) under `/api/recordings/<id>/media`:
  - Clicking a sentence seeks to it.
  - Playback highlights the current cue.
  - A manual scroll turns autoscroll off.
  - `?t=12.5` marks cue N without playing.
  - `?t=abc` marks nothing.
  - A transcript that arrives 1 s later still gets the citation, and a second render does not re-scroll.
  - `data-cue` numbering is unchanged across a re-render.
  - `has_media: false` shows the transcript and the unavailable note, and clicks do not throw.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(ui): recording page media and transcript, deep links (vts-0ze3)`.

### Task 9: Result tabs, remembered tab

**Files:**
- Create: `vts/static/js/record/tabs.js`.
- Modify: `record.js`, `index.html` (tab strip container), `styles.css` (`.record-prose` uses the vts-p4s0 transcript sizes: reuse the existing prose variables, do not invent new sizes), i18n.
- Test: `tests/ui/scenarios/record-tabs.mjs`.

**Interfaces:**
- `tabs.js`: `mountTabs(ctx, stripEl, panelsEl) -> {show(name), refresh(name?)}`.
  - Tabs, in order: `transcript`, `redacted` (when `recording.has_redacted` or a task is running), `summary` (when `has_summary` or the task's options include the system summary), one per `recording.prompt_results[]` (name `promptTabName(ref)`, label from the result's prompt name via `textContent`), and `log` (only when `ctx.task`).
  - Content: transcript = Task 8's panel. Redacted = `<pre>` from `/api/recordings/<id>/text/redacted`. Summary = `VtsMarkdown` into `.record-prose` from `/text/summary`. Prompt result = `VtsMarkdown` from `/results/<source>/<id>`. Log = monospace `<pre>` from `/api/tasks/<tid>/log` through `localizeLogText`.
  - A 404 while the task runs shows `record.appears_after.<tab>` instead of an error. Tabs are never disabled.
  - Remembered tab: key `vts_record_tab:<recordingId>`, read and written inside try/catch. An unknown or vanished tab falls back to `transcript`. `show()` never pushes history; it may `replaceState` only to drop a stale `#tab` (no tab fragment is introduced).
- i18n: `record.tab.transcript|redacted|summary|log`, `record.appears_after.redacted|summary|prompt|transcript`.

- [ ] **Step 1: Write the failing scenario:**
  - The default tab is the transcript.
  - Click Summary, reload, and the page opens on Summary. A markdown `# H` renders as an `h1` inside `.record-prose`, not as literal `#`.
  - A remembered prompt tab that is no longer in `prompt_results` falls back to the transcript.
  - With `localStorage.getItem` throwing (an init script overriding it), the page opens on the transcript and switching works.
  - A prompt named `<img src=x onerror=alert(1)>` with result `[x](javascript:alert(1))` shows the name literally, `document.querySelectorAll("img").length` is unchanged, and no `a[href^=javascript]` exists.
  - `history.length` is unchanged after three tab switches.
- [ ] **Step 2: Run** it. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(ui): recording page result tabs and remembered tab (vts-0ze3)`.

### Task 10: Speakers column, colours, About; layouts

**Files:**
- Create: `vts/static/js/record/side.js`.
- Modify: `record.js`, `tabs.js` (phone and no-diarization tabs), `styles.css`, i18n. If the transcript blocks need it, `vts/static/shared/player_core.js` gains an optional `opts.labelClass(label) -> string` hook. It must not change MCP output; check that with `mcp-player-view`.
- Test: `tests/ui/scenarios/record-speakers.mjs`, `record-no-diarization.mjs`, `record-phone.mjs`, `record-themes.mjs`.

**Interfaces:**
- Colours: CSS tokens `--speaker-1` … `--speaker-8` and `--speaker-neutral`, defined under `:root`, the dark-theme block and the OS-dark media block. The class `.spk-N` sets `--spk: var(--speaker-N)`. The colour for a speaker is `((order % 8) + 1)`. `is_noise`, or a label not in the list, uses neutral. The same class is applied to the speakers-list dot, the transcript block label (matched by `display_label` or name, the text `VtsPlayerCore` renders) and the mini-player's current-speaker chip, if shown.
- `side.js`: `mountSide(ctx, sideEl)`. Speakers list: dot, `name || display_label`, share as `Math.round(share*100) + "%"`, and noise rows dimmed with `record.noise`. About: rows reusing `aboutRow(label, value)` from `recording-about.js` (id, created, duration, language, source URL as a link when `isHttpUrl`). Actions slot (filled in Task 11). Data comes from `GET /api/recordings/<id>/speakers`, stored as `ctx.speakers`. The header meta gains `record.speakers_count` (`{n}`).
- Layout rules:
  - `speakers.diarized === false`: no side column, `.record-layout.no-side` is full width, About becomes a tab (`record.tab.about`), and Share/⋮ move to the title row.
  - Phone (< 900px): the side column's sections become tabs after the result tabs (`record.tab.speakers`, `record.tab.about`), and Share/⋮ sit in the title row.
  - No horizontal scroll at 375px.

- [ ] **Step 1: Write the failing scenarios:**
  - Speakers: four speakers, one noise. Exactly four rows. The first row's dot has the same computed `background-color` as the first transcript block label. The noise row uses the neutral token.
  - No diarization: no `.record-side` in the layout, an About tab exists, and the Share button sits inside the header row.
  - Phone (375×740): Speakers and About tabs exist, `document.documentElement.scrollWidth <= 375`, and the mini-player is sticky after scrolling.
  - Themes: for `data-theme="light"` and `"dark"`, the body background differs, and `--speaker-1` resolves to a non-empty, different value per theme. Screenshot both at deviceScaleFactor 1 for the run log.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full UI suite, including `mcp-player-view` and `mobile-no-horizontal-scroll`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(ui): recording page speakers column, colours and layouts (vts-0ze3)`.

### Task 10b: One voice numbering per recording

Controller-inserted task (Ruling 15). The recording page shows the transcript and the speakers list side by side, and today the same voice is numbered differently on them: the player blocks (`GET /api/recordings/{id}/entries`) number unnamed voices after `drop_marginal_speakers` (`vts/services/player_transcript.py` ~line 78), while `/api/recordings/{id}/speakers` (Task 3, `recording_speakers_view` in `vts/services/speaker_resolution.py`) and the voice-resolution dialog (`speaker_matches_view`) number by first appearance over the FULL diarization, including speakers later dropped as marginal/noise. Example from Task 10's fixture: transcript "Speaker 2" = list "Speaker 3".

**Goal:** for one recording, an unnamed voice carries the same "Голос N" / "Speaker N" label on every surface: player blocks (SPA page and MCP player view), subtitles, the plain transcript text, `/speakers`, the voice dialog.

**Decision rule:** the documented rule in `speaker_matches_view` ("number by first appearance across the diarization segments, including noise, so the dialog and the transcript agree") is the intended canonical numbering. First establish with evidence which surfaces follow it and which do not (read the code paths and run them on a fixture where a marginal speaker speaks FIRST). Align every outlier to the canonical rule through ONE shared helper (no second copy of the ordering logic). If you find that the plain transcript text (the stored transcript.txt / transcript.json labels written by the pipeline) uses the other numbering, do NOT rewrite stored files: report NEEDS_CONTEXT with the evidence before changing pipeline output.

**Ruling (after NEEDS_CONTEXT):** the stored transcript text (`apply_diarization`, `rerender_transcript`) already numbers by the stored transcript entries, so that order is canonical. One helper, `voice_display_labels` in `vts/services/voice_labels.py`, numbers the stored transcript entries first, then voices absent from them in `diarization.json` order. `/speakers` and the voice dialog go through it; pipeline numbering and stored files are unchanged.

**Files (expected, verify):** `vts/services/player_transcript.py`, `vts/api/_helpers/artifact_store.py` (player blocks, subtitles), `vts/api/_helpers/serialization.py` (`_speaker_ordering_entries`), `vts/services/speaker_resolution.py`, tests under `tests/` (e.g. `tests/test_player_transcript.py`, `tests/test_player_blocks_recording.py`, `tests/test_recording_speakers.py`), and the Task 10 UI scenario `tests/ui/scenarios/record-speakers.mjs` (it currently checks row 2 against block 1 — it should become a check that the block label TEXT equals the list label for the same raw label).

**Interfaces:** no API shape changes. Player blocks keep `label` (display text) and `speaker` (raw label).

- [ ] **Step 1: Write failing tests:** `test_marginal_first_speaker_numbering_agrees` — a recording whose diarization has a marginal speaker first, then two real speakers; assert the player-block labels, the subtitles' speaker names and the `/speakers` display_labels give the same text for the same raw label. Extend `record-speakers.mjs` to assert the transcript block label text equals the speakers-list label for the same raw label.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** the shared helper and route the outliers through it.
- [ ] **Step 4: Run** the touched pytest files, `tests/mcp`, the full pytest suite (check `pgrep -af "python -m pytest"` first) and the full UI suite (incl. `mcp-player-*`). Expected: PASS.
- [ ] **Step 5: Commit** `fix: one voice numbering per recording across transcript, speakers and dialog (vts-0ze3)`.

### Task 11: Actions on the page

**Files:**
- Create: `vts/static/js/record/actions.js`.
- Modify: `side.js`/`header.js` (slot), `index.html` (the "⋮" menu markup reusing the `.btn-menu` classes and `menus-focus.js` behaviour), i18n.
- Test: `tests/ui/scenarios/record-actions.mjs`.

**Interfaces:**
- `actions.js`: `mountActions(ctx, slotEl)`. "Share" opens `openShareDialog(recordShareSource(ctx))`. Options are the page's visible tabs except log, plus subtitles. `loadText` uses the same URLs as the tabs (subtitles: `/api/recordings/<id>/subtitles`), and `pageUrl = location.origin + "/r/" + recording.id`.
- "⋮" entries (the action matrix):

  | Entry | Endpoint / function | Shown when |
  |---|---|---|
  | Rename | `renameRecording` | always |
  | Edit tags | `saveRecordingTags` (tag field: `createTagField`) | always |
  | Download media | `downloadMediaFrom("/api/recordings/<id>/media", …)` | `recording.has_media` |
  | Restart summary | `restartSummaryConfirmed(tid, "full")` | task exists and is finished (`statusPred.isFinished`), not archived |
  | Apply a prompt… | `openRestartFinalDialog(task, {onDone})` | same as above |
  | Archive | `archiveTaskConfirmed(tid)` | task exists, finished, not archived |
  | Delete | `deleteTaskConfirmed(tid)` | task exists |

  A detached recording therefore has Rename, Edit tags and Download (if media), the same reach the library card has today.
- After the actions: rename and tags re-render the header from the returned data. Restart, Apply and Archive call `ctx.refresh()`; after archive the media disappears, the page stays, and the transcript remains. A delete that returns `true` runs the Close-tab routine from Task 7, so it falls back to `goBack()`.

- [ ] **Step 1: Write the failing scenario:**
  - The matrix: three recordings (finished with task, running, detached). For each, assert exactly the expected entries are visible.
  - Rename: PATCH sent with `{display_name}`, header updated.
  - Delete confirmed on a directly opened tab: one `DELETE /api/tasks` with that id, then navigation to `/`.
  - Archive: the media element is gone after the stubbed refresh returns `has_media: false`, and the transcript is still rendered.
  - Share: the dialog lists Transcript, Subtitles and Summary, and Copy link copies `…/r/<recordingId>`.
- [ ] **Step 2: Run** it. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(ui): recording page actions (vts-0ze3)`.

### Task 12: Live processing

**Files:**
- Create: `vts/static/js/record/live.js`.
- Modify: `record.js`, `tabs.js`, `media.js` (expose `setMediaAvailable` and re-mount when media appears), `index.html` (progress strip and voice action slot above the media), i18n.
- Test: `tests/ui/scenarios/record-live.mjs`, `record-voice-action.mjs`, `record-task-deleted.mjs`.

**Interfaces:**
- `live.js`: `mountLive(ctx)`, active only when `ctx.task` is not finished.
  - Runtime: `runtime = createRuntime(task)` and `registerRuntimeView(task.id, {runtime, render: renderStrip})`. `renderStrip` shows `record.progress_step` (`{n}`/`{m}` from the runtime's steps) and an overall bar from `computeOverallProgress(runtime)`.
  - `onServerEvent("task_status" | "step", p)`, filtered to `p.task_id === task.id`: refetch the task (`GET /api/tasks/<tid>`) and the recording, rebuild the runtime in place (`Object.assign(runtime, createRuntime(fresh))`), and refresh the header, tabs and actions. A status of `deleted` sets `ctx.task = null`, drops the log tab and the task-only actions, removes the strip and keeps the transcript. `archived`/`canceled` calls `media.setMediaAvailable(false)`.
  - `transcript_segment_text`: while no transcript blocks exist, append the text to a `<pre class="record-streaming">` in the transcript panel.
  - `transcript_updated`: refetch the entries and `player.render(blocks)`. The streaming `<pre>` is removed once blocks exist.
  - `segment_summary_text`: append to the summary panel's streaming `<pre>`, replaced by the rendered summary when the summary 404 turns into 200 on the next `step`.
  - Media appearing (`recording.has_media` flips true on refresh) mounts the media element.
  - `onEventsResync`: the same refetch.
  - Voice action: shown when `task.status === "awaiting_input"` and `task.awaiting_step === "match_speakers"`. The label is `record.resolve_voices` (`{n}` = the count of `ctx.speakers.speakers` without a name and not noise; omitted when 0). Click calls `openVoiceDialog(task.id, true)`.
- i18n: `record.progress_step`, `record.resolve_voices`, `record.processing`.

- [ ] **Step 1: Write the failing scenarios** with `record-stub` `push`:
  - `record-live`: a running task with no transcript. Push `transcribe_progress` and the bar width grows. Push two `transcript_segment_text` events and the streaming text shows both. Push `transcript_updated` (the stub now serves entries) and the cues render with no streaming `<pre>`. Push `task_status` = `done` and the strip is gone and the Summary tab appears. Then force a reconnect and push `task_status` again; it is still handled.
  - `record-voice-action`: an `awaiting_input` task with two unnamed speakers shows "Resolve voices (2)", and a click opens `#voice-dialog` (the existing dialog id).
  - `record-task-deleted`: push `task_status` = `deleted`. The Log tab is gone, ⋮ has no Delete/Archive, the transcript is still rendered and there is no `pageerror`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(ui): recording page follows a running task live (vts-0ze3)`.

### Task 13: The flip — entry links, `/player` redirect, server player removed

**Files:**
- Modify: `vts/static/js/task-cards.js:451-470` (title and "Open player" link), `vts/static/js/task-runtime.js:500`, `vts/static/js/library.js:759` (search hit link), `vts/mcp/tools_registry/search.py:68`, `vts/api/routers/artifacts.py` (route `/player/{item_id}` becomes a redirect; `_player_page_html`, `_media_unavailable_block_html`, `_template` and its message dicts are deleted), i18n (the "open player" label becomes `tasks.open_recording`, keeping the old key only if still used).
- Delete: `vts/api/_templates/player.html`, `player.js`, `player_live.js`, `player.css` (and the directory if empty); `tests/ui/player-page.mjs`'s `renderPlayerPage` (keep the MCP helpers); `tests/ui/scenarios/player-behaviour.mjs`, `player-deeplink.mjs`, `player-deeplink-late-transcript.mjs`, `player-rebuild-numbering.mjs`, `player-transcript-only.mjs` (ported in Task 8); `tests/test_player_deeplink.py`; the page-rendering tests in `tests/test_player_page.py` (keep any test about blocks or titles by moving it to `tests/test_player_blocks_recording.py` if it still applies).
- Test: `tests/test_player_redirect.py` (new), `tests/ui/scenarios/record-entry-links.mjs` (new).

**Interfaces:**
- `GET /player/{item_id}` returns 302 to `/r/{item_id}` plus the original query string verbatim, with no ownership lookup (the page resolves and 404s itself). Browsers carry the `#fragment` across.
- Links: `href = buildPath("/r/" + id)` (+ `&from=library` / `?from=library` from the library), `target="_blank"`, `rel="opener"`. Search hits keep `?t=<start>`.

- [ ] **Step 1: Write the failing tests:**
  - `test_player_redirects_to_record_page_keeping_query`: `/player/<uuid>?t=12.5&as_user=a%40b.c` returns 302 with `Location: /r/<uuid>?t=12.5&as_user=a%40b.c`.
  - `test_player_redirect_needs_no_task` (a random uuid still returns 302).
  - `test_search_tool_links_the_record_page`: `search.py` output contains `/r/<recording_id>?t=`.
  - `record-entry-links.mjs`: the task card title, its menu entry and a library card title link to `/r/…` with `target=_blank` and a `rel` containing `opener` and not `noopener`; a library link carries `from=library`. Click the task title and the popup's `window.opener` is not null.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement** the links and the redirect, delete the server player, and `grep -rn "_player_page_html\|player_live\|/player/" vts tests scripts docs --include=*.py --include=*.js --include=*.mjs` until only the redirect route, its test and the MCP `ui://vts/player` names remain.
- [ ] **Step 4: Run** the full pytest suite and the full UI suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: open recordings on /r/{id}; /player redirects there (vts-0ze3)`.

### Task 14: Merge prep

- [ ] **Step 1:** `make ui-inventory`, then commit `docs/ui-inventory.md` if it changed. Run `node --check` on every new `.js`.
- [ ] **Step 2:** Fetch `main` and rebase the branch onto it. Re-read `__version__` on `main` and bump the minor version in `vts/__init__.py`. Check `git tag -l "build-<new>"` is empty. Commit `chore: release 1.14.0 — recording page (vts-0ze3)` (the number is whatever `main` + one minor is at that moment).
- [ ] **Step 3:** Run the full pytest suite (check `pgrep -af pytest` first: the test Postgres is shared), the full UI suite, and the `verifier-web` skill over `/r/{id}` in both themes and at phone width.
- [ ] **Step 4:** Hand over for review. Tagging `build-*` happens only on Victor's word.
