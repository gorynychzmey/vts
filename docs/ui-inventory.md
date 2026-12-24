# UI inventory

<!-- GENERATED FILE — do not edit by hand. Regenerate with `make ui-inventory` (see scripts/gen_ui_inventory.py). -->

Every user-facing capability in VTS: what it acts on, what you can do, which states it moves through, which endpoint serves it, and where it lives in the interface. Rows are derived from the FastAPI route table, `vts/static/index.html`, the app scripts in `vts/static/js/`, `vts/static/i18n/en.js`, the `StrEnum`s in `vts/db/models.py`, and the Alembic migrations — nothing here is written from memory.

**Counts:** 65 capabilities · 131 routes (100 in the OpenAPI schema, 31 hidden) · 43 MCP tools · 534 English UI strings.

## Capabilities by entity

### Task

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| Create from URL | Video URL | -> queued | `POST /api/tasks` | New Task card (`index.html` — `#task-form`, source type “URL”) |
| Create from uploaded file(s) | Video / audio file | -> queued | `GET /api/uploads/config`<br>`POST /api/uploads/init`<br>`PATCH /api/uploads/{upload_id}`<br>`GET /api/uploads/{upload_id}/offset`<br>`POST /api/uploads/{upload_id}/finalize` | New Task card — source type “File”; resumable chunked upload with progress toast |
| Create via multipart (single request) | — | -> queued | `POST /api/tasks/upload` | **No UI** — API/script path only; the browser uses the resumable `/api/uploads/*` flow |
| List, filter and page | Processing | any | `GET /api/tasks` | Tasks card — `#task-filters` (text, source type, date range) + infinite scroll `#task-sentinel` |
| Inspect the runs of a recording | About processing | any | `GET /api/recordings/{recording_id}/runs`<br>`GET /api/tasks/{task_id}/log` | Recording page — About processing tab (`#record-panel-processing`) |
| Read one run's current state | Processing | any | `GET /api/tasks/{task_id}` | Recording page (its run: progress strip, actions) and a Processing row's in-place refresh |
| Rename | — | any | `PATCH /api/tasks/{task_id}` | **No UI** — API path; the recording page renames the recording (“Rename a recording”) |
| Pause | Pause processing after the current step | queued/running -> paused | `POST /api/tasks/pause` | Processing row — the row's one action while the run can pause |
| Resume | Resume processing from where it stopped | paused/failed/awaiting_input -> queued | `POST /api/tasks/resume` | Processing row — the row's one action (Resume, or Retry on a failed run) |
| Archive (drop media, keep text) | — | -> archived | `POST /api/tasks/archive` | **No UI** — API path; the recording page archives the recording (`menu.archive`) |
| Delete | Cancel processing | forgets one run; the recording, its files and its search chunks stay | `DELETE /api/tasks` | Recording page ⋮ menu — “Cancel processing” for a run still in Processing (confirm: `confirm.cancel_processing`) |
| Watch live progress | Step {n} of {m}: {step} | queued/waiting/running | `GET /api/events`<br>`GET /api/tasks/queue-positions`<br>`GET /api/progress-weights` | Processing rows (state line and progress bar) and the recording page's progress strip; SSE stream, polled queue positions |
| Stage files before upload (add, reorder, remove) | Drop files here or pick them from disk | - | — | New Task card — `#file-drop`; the staging list is client-side, the upload itself uses `/api/uploads/*` |

### Task artefact

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| Read raw transcript | — | enabled once produced | `GET /api/tasks/{task_id}/transcript` | **No UI** — API path; the recording page reads the recording's text (“Read a recording's tabs”) |
| Read raw transcript as subtitles | — | enabled once produced; works with or without diarization | `GET /api/tasks/{task_id}/subtitles` | **No UI** — API path; Share on the recording page offers the recording's subtitles |
| Share a result | Share | offers every ready artefact except the log | — | Recording page — Share button, opens #share-dialog |
| Copy / save open tab | Copy the open tab's content to the clipboard | transcript, clean text, summary, prompt results; disabled until the tab has a result; same text and file name as Share | — | Recording page — Copy and Save at the top right of the open result tab (`#record-tab-tools`) |
| Read processed transcript | — | enabled once produced | `GET /api/tasks/{task_id}/redacted` | **No UI** — API path; the recording page's Clean text tab reads the recording |
| Read summary | — | enabled once produced | `GET /api/tasks/{task_id}/summary` | **No UI** — API path; the recording page's Summary tab reads the recording |
| Read task log | Log | any | `GET /api/tasks/{task_id}/log` | Recording page — About processing tab, the log after the runs |
| Download original media | — | media present | `GET /api/tasks/{task_id}/media` | **No UI** — API path; the recording page's “Download media” (`menu.download_media`) reads the recording's media |
| Play media alongside transcript | Open recording | any (media, transcript and results appear as they exist) | `GET /r/{item_id}`<br>`GET /player/{item_id}`<br>`GET /api/recordings/{recording_id}/entries`<br>`GET /api/recordings/{recording_id}/media` | Recording page (`/r/{id}`, task or recording id) opened from a Processing or Library row or a search hit; the old `/player/{id}` address redirects there |
| Fetch a single prompt result | — | result exists | `GET /api/tasks/{task_id}/results/{source}/{ref}` | Backing endpoint for the Summary tab result selector — not a screen of its own |

### Recording

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| Browse the library | Library | one recording per task, outliving it; a detached one says so | `GET /api/recordings` | Library tab on the main screen: two-line rows (title, “New”, date · duration · speakers, tags), each a link to the recording page |
| Read a recording's transcript | Show in transcript | works after the originating task is deleted; windowed with around_sec | `GET /api/recordings/{recording_id}/transcript` | Library tab — 'Show in transcript' on a search hit |
| Read a recording's tabs | Transcript | read from the recording, so they work after the originating task is deleted | `GET /api/recordings/{recording_id}/text/{variant}`<br>`GET /api/recordings/{recording_id}/subtitles`<br>`GET /api/recordings/{recording_id}/results/{source}/{ref}` | Recording page — tabs (transcript, clean text, summary, prompt results); subtitles through Share |
| Rename a recording | Rename | a chosen name stops following the task; clearing it resumes | `PATCH /api/recordings/{recording_id}` | Recording page ⋮ menu — “Rename” |
| Edit tags | Edit tags | replaces the recording's whole set by names; missing tags are created | `PUT /api/tasks/{task_id}/tags`<br>`PUT /api/recordings/{recording_id}/tags` | Recording page ⋮ menu — “Edit tags” opens the tag field (the recording's endpoint; the task one is API only) |
| Search the corpus | — | returns nothing below the relevance threshold, never the nearest passages | `GET /api/search` | API and the search_transcripts MCP tool (no page yet) |
| Open a recording | Library | owner-scoped, 404 otherwise | `GET /api/recordings/{recording_id}` | Recording page (`/r/{id}`), opened from a Library row |
| Open the recording of a task | — | listed or not; 404 for another user's task or a task without a recording | `GET /api/recordings/by-task/{task_id}` | Recording page opened by a task id; the WebMCP `delete_task` tool |
| Delete everything | Delete | any -> gone, with every run, file, ASR segment and search chunk | `DELETE /api/recordings/{recording_id}` | Recording page ⋮ menu (confirm: `confirm.delete_recording`); the `delete_task` MCP and WebMCP tools |

### Tag

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| Suggest and create tags | Tags | a preset stores tag ids; saving it creates missing tags first | `GET /api/tags`<br>`POST /api/tags` | Tag field — new-task form (`#task-tags-field`), preset editor (`#preset-tags-field`), the recording page's “Edit tags” |
| Manage tags (rename, delete) | Manage tags | unused tags show no count; a rename to an existing name is a 409 shown inline; delete unlinks it from every recording | `PATCH /api/tags/{tag_id}`<br>`DELETE /api/tags/{tag_id}` | Header menu — “Manage tags” (`#tags-dialog`): name · count rows, inline rename, delete with confirmation, create field |

### Speaker (voice)

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| Resolve voices for a task | Resolve voices | awaiting_input -> queued | `GET /api/tasks/{task_id}/speaker-matches`<br>`GET /api/tasks/{task_id}/speaker-previews/{speaker_label}/{index}/audio`<br>`POST /api/tasks/{task_id}/speakers` | `#voice-resolution-dialog` — save, or save & continue the pipeline |
| Browse / create / rename / delete people | Voice registry | - | `GET /api/speakers`<br>`POST /api/speakers`<br>`PATCH /api/speakers/{speaker_id}`<br>`DELETE /api/speakers/{speaker_id}` | `#speaker-registry-dialog` (header menu -> Manage voices) |
| Merge one person into another | Merge into another person | source person removed | `POST /api/speakers/{source_id}/merge` | `#speaker-registry-dialog` — merge action on the selected person |

### Voice sample

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| List / play / delete fragments | No voice fragments yet. | - | `GET /api/speakers/{speaker_id}/samples`<br>`GET /api/speakers/samples/{sample_id}/audio`<br>`DELETE /api/speakers/{speaker_id}/samples/{sample_id}` | `#speaker-registry-dialog` — fragment list for the selected person |
| Move a fragment to another person | Move fragment | - | `GET /api/speakers/{speaker_id}/samples/{sample_id}/move-candidates`<br>`POST /api/speakers/{speaker_id}/samples/{sample_id}/move` | `#speaker-picker-dialog` — candidates sorted by similarity or alphabetically |

### Prompt

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| List, create, edit, duplicate, delete | Manage prompts | system prompts are read-only (`prompts.manage.system_readonly`) | `GET /api/prompts`<br>`POST /api/prompts`<br>`GET /api/prompts/{prompt_id}`<br>`PATCH /api/prompts/{prompt_id}`<br>`DELETE /api/prompts/{prompt_id}` | `#prompts-dialog` (header menu -> Manage prompts) |
| Read a built-in prompt's text | read-only | system prompts only | `GET /api/prompts/system/{key}/text` | `#prompts-dialog` — read-only body of a system prompt |

### Preset

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| List, create, edit, duplicate, delete | Manage presets | system / default badges | `GET /api/presets`<br>`POST /api/presets`<br>`PATCH /api/presets/{preset_id}`<br>`DELETE /api/presets/{preset_id}` | `#presets-dialog` (header menu -> Manage presets) |
| Apply to a new task / save current settings | Save as preset | - | — | New Task card — `#preset-select`, “Save as preset”, and the re-save hint for presets with deleted prompts |
| Set the default preset for new tasks | Use this preset by default for new tasks | - | `GET /api/me/default_preset`<br>`PUT /api/me/default_preset` | `#presets-dialog` — “use by default” toggle |

### Delivery connection

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| List, create, edit, delete | Connections | adapter may be missing (`delivery.adapter_missing`) | `GET /api/delivery-credentials`<br>`POST /api/delivery-credentials`<br>`GET /api/delivery-credentials/{credential_id}`<br>`PUT /api/delivery-credentials/{credential_id}`<br>`DELETE /api/delivery-credentials/{credential_id}` | `#delivery-dialog` — Connections tab |
| Test a connection | Test connection | - | `POST /api/delivery-credentials/{credential_id}/check` | `#delivery-dialog` — “Test connection”, with typed outcomes (unreachable / unauthorized / not_found / unexpected_response / timeout / not_allowed) |

### Delivery destination

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| List, create, edit, delete | Destinations | - | `GET /api/delivery-targets`<br>`POST /api/delivery-targets`<br>`GET /api/delivery-targets/{target_id}`<br>`PUT /api/delivery-targets/{target_id}`<br>`DELETE /api/delivery-targets/{target_id}` | `#delivery-dialog` — Destinations tab |
| Populate adapter-defined dropdowns | Could not load the list — the system is unavailable. | - | `GET /api/delivery-credentials/{credential_id}/options/{field}` | `#delivery-dialog` — dynamic fields (e.g. collection picker) |

### Delivery

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| Discover installed adapters | No delivery services are installed, so there is nothing to configure yet. | - | `GET /api/delivery-adapters` | `#delivery-dialog` — drives the “no plugins installed” empty state |
| Choose destinations for a task | Deliver to | - | — | New Task card — `#delivery-select-field` (hidden when no adapters are installed) |
| Review attempts / retry | Delivery | sending, retrying, waiting, delivered, failed; “Retry” only for a failed one whose destination still exists | `GET /api/recordings/{recording_id}/runs`<br>`GET /api/tasks/{task_id}/deliveries`<br>`POST /api/tasks/{task_id}/deliveries/retry` | Recording page — About processing tab, “Delivery” under each run that sent one, with “Retry” for a failed one; a standing failure is also told under the header. Also MCP (`get_delivery_status`, `retry_delivery`) |

### Session

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| Log in / log out | Log out | - | `GET /auth/login`<br>`GET /auth/callback`<br>`POST /auth/logout` | OIDC redirect; log-out button in the header |
| See who you are acting as | Signed in as: | admin suffix when applicable | `GET /api/me` | Header context line |
| Act as another user (admin) | Choose a user to act as | - | `GET /api/admin/users` | Header — user selector, admins only |

### API token

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| List, create, revoke | API tokens | - | `GET /api/me/tokens`<br>`POST /api/me/tokens`<br>`DELETE /api/me/tokens/{token_id}` | `#tokens-dialog` (header menu -> Manage API tokens); raw value shown once |

### Push subscription

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| Enable / disable browser notifications | Enable browser notifications when tasks finish | - | `GET /api/push/config`<br>`POST /api/push/status`<br>`POST /api/push/subscribe`<br>`POST /api/push/unsubscribe` | Header menu toggle (hidden when VAPID is not configured) |

### App

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| Receive a share from the OS | — | - | `GET /share`<br>`POST /share` | PWA share target — hands the shared URL to the New Task form. `/_share_inbox` in the app scripts is a service-worker cache key, not a server route: `sw.js` intercepts it and it never reaches the API |
| Switch theme (system / light / dark) | Theme: system | system / light / dark | — | Header — `#theme-toggle-btn`; client-side only, the choice is not stored server-side |
| Switch interface language | Interface language | en / ru / de | — | Header — `#locale-toggle-btn` cycles en/ru/de; client-side only, no endpoint |
| Show version / detect a new build | Version: | - | `GET /api/version` | Header version label; polled to prompt a reload |
| Read status/step vocabulary | — | - | `GET /api/status-config` | No screen — drives status chips and step names client-side |
| Install as a PWA / work offline | — | - | `GET /manifest.webmanifest`<br>`GET /sw.js` | Browser install prompt; service worker |
| Read the privacy notice | — | - | `GET /privacy` | `/privacy` page |

### Ops

| Action | Label (en) | States | Endpoint(s) | Screen |
| --- | --- | --- | --- | --- |
| Health check | — | - | `GET /healthz` | **No UI** — probes only |
| Browse the API docs | — | - | `GET /docs`<br>`GET /redoc`<br>`GET /openapi.json` | **No UI in the app** — FastAPI's own pages |

## Removed capabilities

Capabilities that were taken out on purpose. A capability leaves the table above only with an entry here (`REMOVED` in `scripts/gen_ui_inventory.py`); removing one is the owner's decision.

| Capability | Removed in | Reason | Decided by |
| --- | --- | --- | --- |
| Task / Inspect one task | `b206660` | The task About dialog was removed; the recording page's "About processing" tab shows every run. | not recorded (removed before the guard existed) |
| Task artefact / Copy / download open tab | `6bb88f9` | The expanding task card, with its copy/save toggle, was removed. Copy and Save came back on the recording page as "Task artefact / Copy / save open tab" (65d73cf). | not recorded (removed before the guard existed) |
| Task / Restart summary (full / final only) | `b6e9209` | The reprocess dialog replaced the Restart summary and Apply a prompt menu entries. | not recorded (removed before the guard existed) |

## Reachable without a screen

These capabilities exist in the API but have no control anywhere in the web UI. They are reached from scripts, the MCP server, or the browser itself.

| Entity | Action | Endpoint(s) |
| --- | --- | --- |
| Task | Create via multipart (single request) | `POST /api/tasks/upload` |
| Task | Rename | `PATCH /api/tasks/{task_id}` |
| Task | Archive (drop media, keep text) | `POST /api/tasks/archive` |
| Task artefact | Read raw transcript | `GET /api/tasks/{task_id}/transcript` |
| Task artefact | Read raw transcript as subtitles | `GET /api/tasks/{task_id}/subtitles` |
| Task artefact | Read processed transcript | `GET /api/tasks/{task_id}/redacted` |
| Task artefact | Read summary | `GET /api/tasks/{task_id}/summary` |
| Task artefact | Download original media | `GET /api/tasks/{task_id}/media` |
| App | Read status/step vocabulary | `GET /api/status-config` |
| Ops | Health check | `GET /healthz` |
| Ops | Browse the API docs | `GET /docs`<br>`GET /redoc`<br>`GET /openapi.json` |

## States

### `TaskStatus`

| Value | Label (en) |
| --- | --- |
| `queued` | queued |
| `running` | running |
| `waiting` | waiting |
| `paused` | paused |
| `completed` | completed |
| `archived` | archived |
| `failed` | failed |
| `canceled` | canceled |
| `awaiting_input` | waiting for voice labels |

### `RecordingState`

`processing`, `complete`, `incomplete`

### `StepStatus`

`pending`, `running`, `completed`, `failed`, `skipped`

### `DeliveryStatus`

`pending`, `delivering`, `delivered`, `dead`, `waiting_adapter`

### Pipeline steps

Step names a task moves through, in the order the UI declares them.

| Step | Label (en) |
| --- | --- |
| `download` | Media download |
| `extract_audio` | Audio extraction |
| `trim_initial_silence` | Initial silence trim |
| `segment_audio` | Audio segmentation |
| `detect_language` | Language detection |
| `transcribe_segments` | Segment transcription |
| `diarize` | Speaker detection |
| `merge_transcript` | Transcript merge |
| `prepare_llama_model` | Model warm-up |
| `match_speakers` | Speaker matching |
| `prepare_summary_chunks` | Splitting into parts |
| `summarize_windows` | Summaries of the parts |
| `pack_window_notes` | Merging notes |
| `summarize_final` | Final summary |

## Screens

The web UI is a single page (`vts/static/index.html`): one New Task card, one Tasks list, and a set of `<dialog>` overlays opened from the header menu or a task card.

| Dialog id | Title (en) |
| --- | --- |
| `#tokens-dialog` | API tokens |
| `#prompts-dialog` | Manage prompts |
| `#tags-dialog` | Manage tags |
| `#presets-dialog` | Manage presets |
| `#delivery-dialog` | Manage delivery |
| `#share-dialog` | Share |
| `#reprocess-dialog` | Process again |
| `#speaker-registry-dialog` | Voice registry |
| `#voice-resolution-dialog` | Resolve voices |
| `#speaker-picker-dialog` | Move fragment to a person (set at runtime) |

## MCP tools

`vts/mcp/tools_registry/` exposes the same capabilities to agents. Tools with no matching UI control are the practical reason the “no screen” list above is not a gap.

`submit_video`, `list_tasks`, `delete_task`, `get_status`, `get_transcript`, `get_prompt_result`, `wait_for_task`, `list_prompts`, `create_prompt`, `update_prompt`, `delete_prompt`, `list_presets`, `create_preset`, `update_preset`, `delete_preset`, `get_default_preset`, `set_default_preset`, `list_delivery_targets`, `list_delivery_credentials`, `create_delivery_credential`, `update_delivery_credential`, `delete_delivery_credential`, `create_delivery_target`, `update_delivery_target`, `delete_delivery_target`, `get_delivery_status`, `retry_delivery`, `search_transcripts`, `list_recordings`, `list_tags`, `tag_recording`, `list_people`, `get_recording_prompt_result`, `reprocess_recording`, `rename_recording`, `get_recording_transcript`, `show_recording`, `app_player_blocks`, `app_media_url`, `show_summary`, `show_speakers`, `app_speaker_preview_url`, `app_resolve_speakers`

## Route coverage

Machine-facing routes — the OAuth authorisation-server endpoints that MCP clients drive, plus the SPA entry point. No user ever navigates to them directly, so they carry no capability row:

- `GET /`
- `GET /.well-known/oauth-authorization-server`
- `GET /.well-known/oauth-protected-resource`
- `GET /.well-known/oauth-protected-resource/mcp`
- `GET /authorize`
- `POST /authorize`
- `GET /consent`
- `POST /consent`
- `GET /docs/oauth2-redirect`
- `GET /mcp/auth/callback`
- `POST /register`
- `POST /token`

Routes not claimed by any capability above (each is a documentation gap):

- `POST /api/recordings/{recording_id}/archive`
- `POST /api/recordings/{recording_id}/reprocess`
- `POST /api/recordings/{recording_id}/reprocess/preview`
- `POST /api/recordings/{recording_id}/seen`
- `GET /api/recordings/{recording_id}/speaker-previews/{speaker_label}/{index}/audio`
- `GET /api/recordings/{recording_id}/speakers`
- `GET /api/tasks/count`
- `DELETE /api/tasks/{task_id}/edit-lock`
- `POST /api/tasks/{task_id}/edit-lock`
- `PUT /api/tasks/{task_id}/edit-lock`
- `GET /api/tasks/{task_id}/transcript-entries`

Frontend call sites with no matching route (would be a bug):

- none

## Schema history

Migrations that introduced or changed the entities above.

| Revision | Change |
| --- | --- |
| `0001_initial` | Initial schema. |
| `0002_user_preferred_ytdlp_client` | Add per-user preferred yt-dlp player client. |
| `0003_task_status_archived` | Add archived task status. |
| `0004_task_source_title` | Add source_title to tasks. |
| `0005_task_summary_progress` | Add summary_progress to tasks. |
| `0006_drop_asr_words` | Drop asr_words table. |
| `0007_task_donor_index` | Add index on tasks(source_url, status) for donor lookup. |
| `0008_push_subscriptions` | Add push_subscriptions table for Web Push notifications. |
| `0009_api_tokens` | Add api_tokens table for personal API tokens (Bearer auth). |
| `0010_prompts` | Add prompts table for user-defined custom prompts (VOS-63). |
| `0011_presets` | Add presets table and users.default_preset (vts-hp7). |
| `0012_user_step_weights` | Add user_step_weights table (vts-8cm). |
| `0013_task_status_waiting` | Add waiting task status. |
| `0014_pgvector_extension` | Enable pgvector. |
| `0015_speakers` | Speaker registry (vts-80i). |
| `0016_voice_samples` | Voice samples with pgvector embeddings (vts-80i). |
| `0017_match_decisions` | Match decisions — record every human match/reject/override for calibration (vts-80i). |
| `0018_task_status_awaiting_input` | Add awaiting_input task status and Task.awaiting_step (vts-80i). |
| `0019_match_decision_is_noise` | Add MatchDecision.is_noise (vts-552). |
| `0020_delivery_targets` | delivery_targets |
| `0021_delivery_attempts` | delivery_attempts |
| `0022_delivery_credentials` | delivery_credentials: split the connection out of delivery_targets (vts-929) |
| `0023_delivery_variant_width` | widen delivery_attempts.variant for prompt refs (vts-as1i) |
| `0024_clear_stale_awaiting_step` | clear awaiting_step left behind on tasks that are no longer waiting (vts-47w6) |
| `0025_asr_payload_axes` | decompose asr_segments.raw_json into payload axes (vts-6qwy) |
| `0026_clear_raw_json` | clear asr_segments.raw_json now that the axes carry it (vts-6qwy) |
| `0027_recordings` | a Recording that outlives the task that produced it (vts-8w1r / VOS-130) |
| `0028_transcript_chunks` | semantic chunks of a recording, with embeddings (vts-twe7 / VOS-131) |
| `0029_recording_title_custom` | a recording owns its name (vts-lib2) |
| `0030_user_sessions` | browser sessions live in the database, not Redis (vts-akf8) |
| `0031_source_timeline` | move pre-fix transcripts onto the source media's timeline (vts-kb4z) |
| `0032_recording_state` | recordings carry their own completeness state (vts-lzad) |
| `0033_recording_content` | recordings hold their own content fields (vts-lzad) |
| `0034_recording_content_backfill` | every task has its recording, recordings hold their content (vts-lzad) |
| `0035_recording_listed_at` | recordings.listed_at: when a recording entered the library (vts-lzad) |
| `0036_drop_task_content_columns` | drop the task's content columns; the recording holds the content (vts-lzad) |
| `0037_tags` | tags on recordings (vts-qwcj) |
| `0038_match_decisions_recording` | speaker bindings belong to the recording (vts-0ze3) |
| `0039_tasks_recording` | a task is one run of a recording (vts-6ybt) |
| `0040_asr_segments_recording` | ASR segments belong to the recording (vts-6ybt) |
| `0041_recordings_options` | the recording keeps the options of its current results (vts-6ybt) |
| `0042_recordings_seen_at` | a recording is New until its owner opens it (vts-6ybt) |
| `0043_recordings_archived_at` | archive is a recording action (vts-6ybt) |
| `0044_voice_samples_recording` | a voice sample names the recording it came from (vts-pfdy) |
| `0045_one_unfinished_run` | at most one unfinished run per recording (vts-6ybt) |
| `0045b_recordings_run_input` | the recording keeps the input of its runs (vts-6ybt) |
| `0046_task_edit_lock` | the edit lock of the reprocess dialog (vts-6ybt, Stage 3b) |
| `29ea92208495_prompt_is_system_and_nullable_updated_at` | prompt is_system and nullable updated_at |

