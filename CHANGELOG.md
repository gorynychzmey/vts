# Changelog

All notable changes to this project are documented in this file.

## 1.15.12 — How long it takes, and who is in it

- A running recording shows about how much time is left, and the progress bar
  moves evenly: both follow how long each step has recently taken on this server
  and how long the recording is. Nothing is shown while a run waits for the GPU
  or before the server has enough finished runs to go by. (vts-jc0q)
- The Processing list and the library can be filtered by people from the voice
  registry, by all of them or any. `GET /api/tasks`, `/api/tasks/count` and
  `/api/recordings` take `person` and `person_match`. (vts-tjn4)
- A recording whose media is gone can be processed again from its saved text:
  a new summary, other prompts, a delivery. Steps that need the sound are
  refused with a reason. (vts-y1g8)
- A run edited after its summary had been made no longer shows the old summary's
  progress until the new one begins. (vts-jc0q)
- Old scripts are no longer kept after an update in browsers without import maps
  (Safari before 16.4), and the header menu reacts sooner on a slow connection.
  (vts-0n03)

## 1.15.11 — One look, and pauses that hold

- Text sizes, spacing, corners and button heights are now consistent across the
  whole interface; the presets dialog no longer runs off the edge of narrow
  phones, and the names of voice samples are readable there. (vts-9q0k)
- A pause pressed just as a recording starts waiting for speaker names no longer
  stops it after the names are saved, even if Redis was unavailable in between.
  (vts-3we4)
- A pause pressed at that moment holds when changed settings, stored just
  before, make the run go on instead of waiting. It was lost, and the run went
  through to the end. (vts-vvjo)
- Removed `features_donor_clone`, which was off by default and never matched. An
  environment that still sets it is ignored. (vts-m7m4)

## 1.15.10 — Nothing is missed when a connection breaks

- A Redis that is back after an interruption but refuses to write, for example
  because its disk is full, no longer restarts the worker and interrupts the
  runs in progress. A pause asked for before takes effect once Redis writes
  again. (vts-cjpm)
- Retrying a delivery, and waiting for a run through MCP, no longer hang while
  Redis takes the connection and never answers. (vts-h2xu)
- Joining uploaded files of different audio formats no longer holds up the
  other runs. (vts-h2xu)
- A recording whose deletion fails keeps its running work: the worker is asked
  to stop only once the deletion is stored, which is also quicker to answer
  while Redis does not. (vts-h2xu)
- Deleting a reprocessing that is being worked on no longer reports an error
  when only the request to the worker is lost: the worker finishes the deletion
  within seconds all the same. (vts-h2xu)
- A paused reprocessing whose deletion fails is shown as failed and can be
  deleted again. It stayed paused, and the worker tried again every five
  seconds for up to an hour. (vts-rqc5)
- An open page notices within about half a minute that Redis has stopped
  answering, connects again and shows what it missed. It stayed without updates
  until it was reloaded. (vts-h2xu)
- A connection to Redis that broke while it was idle for more than 30 seconds is
  replaced before the next command. The command failed, and Redis counted as unavailable for a moment.
  (vts-rqsw)
- A listener's "hm" takes far fewer words out of the speaker's sentence: the
  punctuation of the text shows whose they are. Applies to transcripts made from
  now on. (vts-f7xi)
- With `features_donor_clone` (off by default), a finished upload of another
  user is never reused: uploads were compared by file name only. (vts-m7m4)
- A shared browser no longer keeps the media of a recording or the voice samples
  after the user has signed out. (vts-o8u0)
- The Processing list and the library no longer lose recordings that arrive
  while the new ones are being loaded, the Processing list also none that
  arrive while the connection is interrupted. (vts-li5u)
- The library shows what it missed while the connection was interrupted: new
  recordings are announced, changed and deleted ones are updated in place. It
  stayed as it was until the page was reloaded. (vts-vf72)
- The banner for new tasks counts only those that match the filters of the list,
  also for a date outside UTC. (vts-i340)
- "Process again" says in the language of the interface why a destination or a
  combination of settings is refused. The API adds a `code` (`error_code` in the
  preview) to the unchanged English text. (vts-i9ao)
- A tag name with emoji can use all 64 characters. (vts-1qvg)
- The live check counts waiting behind another recording as time in the queue.
  (vts-2pp9)
- `GET /api/tasks/{id}/transcript-entries`, an undocumented address that nothing
  used, is gone: use `/api/recordings/{id}/entries`. The MCP tools
  `get_transcript` and `get_prompt_result` are deprecated in favour of their
  recording versions. (vts-rp8g, vts-xm9y)
- The documentation no longer describes `trusted_proxy.cidrs`, a setting that
  does not exist. (vts-4g94)

## 1.15.9 — A command that says what does not work

- `python -m vts.status`, run in a container of the installation, prints one
  JSON object: whether the database, Redis, the worker and the speech, speaker
  and language model services answer, what is queued and running, and which
  runs failed. It holds no titles, file names, addresses or error texts, so
  scripts and monitoring can read it. (vts-sf93.11)
- The worker leaves a sign of life in Redis every 10 seconds, so a worker that
  is gone or stuck can be told from a long queue. (vts-sf93.11)
- A Redis that takes the connection and never answers no longer hangs the task
  list. Deleting a queued run or saving the names of voices no longer reports an
  error then, a run whose voices were named goes on, and one being worked on
  stops within seconds of its deletion. (vts-rsj7)
- Assigning the words of a long recording to its speakers no longer holds up
  the other runs. (vts-rsj7)
- A run that is cancelled, or meets a database error, while it waits for the
  graphics card no longer keeps its place taken: before, all later runs could
  wait until the worker was restarted. (vts-bvzf)

## 1.15.8 — Names of voices, and interruptions of Redis

- A run that fails during a short interruption of Redis is still put right at
  once: a failed reprocessing shows the previous version again without waiting
  for the worker's next start. (vts-hirx)
- An interruption of Redis, however long, no longer restarts the worker and
  interrupts the runs in progress. They go on, also when Redis takes the
  connection and never answers, and an edit from the reprocessing dialog that
  was waiting for the end of a step is still applied. Within seconds of Redis
  being back, queued runs start, and a pause or a delete that the worker had not
  seen takes effect. (vts-8p5y, vts-4kuv)
- Names given to voices always match the transcript: a save that fails, or is
  interrupted, leaves the transcript as it was, and one made while the
  recording's previous version comes back is no longer lost without a word. If
  the results have changed since the voices were opened, the names are not
  saved and the message says so. (vts-63dt)
- Saving voices no longer holds up a retry, a change of settings, archiving or
  deletion of the recording while the voice samples and the search index are
  computed. The names are stored, and the run that waited for them goes on,
  before the index is; should computing it fail, the search finds the text
  from before until the recording is next indexed. (vts-63dt)
- A run that goes on after its voices were named is no longer canceled by a
  request left over from an earlier deletion that was refused. (vts-63dt)
- When the deletion of a paused or waiting reprocessing is refused because its
  files cannot be reached, the run stays paused or waiting. It read "failed"
  and no longer asked for the names of the voices. A second request to delete
  it at the same time is refused as well, not answered "deleted". (vts-63dt)
- A recording can be archived although a version made by an earlier failure is
  damaged, once a later retry has put its files in order without it. While the
  damaged version may still be needed, archiving is refused as before.
  (vts-63dt)
- After a retry was interrupted, the MCP voices view lists the voices of the
  version the recording shows, and the pages show that version as soon as the
  API starts again, not only after a restart of the worker. (vts-63dt)

## 1.15.7 — A compact form for new tasks, and interrupted work put right

- The form for a new task is compact: the source, the preset and one line that
  says what will be done. "Customize" opens all the settings in place; "+" still
  starts the task at once. The form opens by itself when the server refuses a
  setting. (vts-esuy)
- After a preset was saved with "Save changes", the form keeps the saved
  settings also when the presets cannot be read again.
- A recording no longer ends up with the files of another version when a change
  of settings, a retry or a deletion is interrupted, by a restart or a full
  disk; its files are put right before anything else uses them, at the latest
  when the worker starts. If a change
  could not be applied, the message says whether it is stored and will be
  applied. (vts-isid)
- Archiving puts the files right first, and is refused with the reason where
  that is impossible or a change still waits. It could keep the wrong
  transcript. Media that an interrupted archiving left behind is removed at the
  next start of the worker. (vts-3lb4)
- Names given to voices are no longer lost after an interrupted change of
  settings or retry. Where a failed reprocessing must be retried first, the
  dialog says so.
- A failed or canceled reprocessing can be deleted although a newer run is
  unfinished or files of the previous version are damaged. With a full disk the
  deletion is refused with the reason, and the run can still be resumed; so it
  is while the data disk is not there, which used to cost the previous version.
- Changing, retrying or deleting a run of a long recording no longer holds up
  the server for everybody else. A disk that does not answer no longer keeps the
  worker from starting its queue or from closing its connections.
- Voice samples that an interrupted run did not cut are cut when it goes on, and
  a sample that cannot be cut does not fail the run. (vts-xc5l)
- Deleting a recording without tasks shows at once in other open tabs.
  (vts-dzin)
- MCP clients find the authorization server: the address that a refused request
  names answered 404. (vts-9daj)
- For those who build the image: `requirements.txt` now holds the exact version
  of every library, compiled from `requirements.in`. `PUSH_IMAGES=false` makes
  `build.sh` build and test without publishing; `PYTEST_VERSION` and
  `PYTEST_ASYNCIO_VERSION` are no longer read. (vts-12zk)

## 1.15.6 — Small defects

- Files with old tags are processed again. A title in an encoding other than
  UTF-8, as many old MP3 and WAV files have it, stopped the extraction of the
  sound. (vts-r29y)
- A download that was interrupted while its file was being repaired is not
  taken for a finished one. (vts-jsd5)
- A push server that answers without end, or very slowly, holds the worker for
  45 seconds at most, and the content of its answer is not read. (vts-sgen)
- A run that is complete stays complete when the connection to the database
  breaks at that very moment; it used to be shown as failed. (vts-2la1)
- A transcript edit that the database refuses puts the files back also when the
  database cannot be reached any more. (vts-tidn)
- The filter by person, and the number of runs per person, follow the current
  names. A recording whose voice was first given to one person and then to
  another was still found under the first. (vts-g4sv)
- The metrics tell whether the model cleaned a part of the transcript or only
  repeated it: `fillers_in_source`, `filler_removed_pct` and `literal_pct` of
  `summarize.segment`. (vts-k3sq)

## 1.15.5 — Deliveries to public addresses only, if wanted (vts-y2f6)

- The new setting `delivery.allow_private_addresses` (default `true`) set to
  `false` refuses deliveries to private addresses, for installations whose users
  are not all trusted. The delivery plugin does the check:
  `vts-outline` from 0.3.0 on. Plugins of other authors decide for themselves;
  the delivery contract 1.5 gives them the function for it.
- Downloads and push messages no longer go to Teredo and IPv4-translated
  addresses either: like 6to4, they can lead to any IPv4 address.

## 1.15.4 — Small defects

- A push subscription belongs to its user. Knowing its address was enough to
  end another user's notifications or to take them over; now only the user can
  end them, and only the browser itself can pass them on. After a user switch
  the notifications button shows the state of the current user, where it used
  to say "on" for everybody and turn the notifications off at a press.
  (vts-4rz8)
- Deleting a recording while it is being processed leaves no files behind. The
  worker could finish writing a part of the transcript after the directory was
  removed, and so create it again. (vts-4hcf)
- A picked preset stays picked. Saving or deleting any preset in "Manage
  presets" put the default preset's settings into the new-task form, and
  opening the dialog ticked the default prompt again. After a task was sent the
  form went back to the bare defaults while its pill still named the preset, so
  the next task ran with other settings; it now gets the preset's. (vts-8qlj)
- Deleting a prompt or a delivery destination that the new-task form had
  selected no longer leaves the preset marked as changed, and deleting the last
  destination no longer leaves it selected out of sight, which made the server
  refuse the next task. (vts-2seh)
- Notifications are sent to public https addresses only. The address comes from
  the browser, and any signed-in user could name a service inside the server's
  network instead. A stored subscription with another address is removed. The
  address, which is a secret, no longer appears in the log, and a push server
  that does not finish its answer no longer holds up a run. (vts-ktsy)
- Several files joined into one recording play in full and in step with the
  transcript:
  - Videos in different containers (mp4 and mkv), or from different devices,
    could lie over each other or minutes apart. AVI with B-frames failed.
    (vts-mu9k)
  - Joined FLAC showed the length of the first file only, and a part with
    another sample rate was not played at all. (vts-oyww)
  - m4a, wav and ogg parts with different sample rates played too fast or too
    slow. Such a set is now joined as 16 kHz mono, as sets of mixed formats
    are.
  - A clip trimmed on a phone brought back what was cut from its start, so the
    transcript of everything after it ran ahead of the player. Its cut-off
    pictures may still show for a moment, now without their sound, and the
    transcript keeps time with the player. (vts-ine0)
- The transcript of a video whose sound starts later than its picture, or has
  gaps, keeps time with the player, a single file
  included. (vts-ine0)
- The transcript of a file with several sound tracks is of the first track, the
  one the player plays. (vts-1hy7)

## 1.15.3 — A finished run keeps its deliveries (vts-1dhr)

- A delivery is no longer lost when the worker is stopped, as by an update,
  just after a run has finished: it is queued together with the completion. A
  finished run is not taken up again, so nothing would have sent it later.
- Pausing a run in its last seconds no longer turns the finished run back to
  "paused", with its deliveries waiting for "Resume".
- A Redis outage right after a run has finished no longer marks it as failed.

## 1.15.2 — The summary is shown again (vts-x3cs)

- A finished summary is shown again. Since 1.15.0 a summary made by the
  "Summary" prompt as the new-task form orders it had no tab on the recording
  page, and so no Copy, Save or Share. MCP and a delivery of "summary" did not
  find it either, and now do. Existing recordings are fixed without a
  migration. A client that asks explicitly for `system:summary` gets exactly
  that result when a recording has two, and the current one is under
  `summary`. (vts-6ybt)
- A personal API token (`vts_…`) works on `/mcp` when login is on, as
  `docs/AUTH.md` promised; it was refused with 401. The web pages open for a
  valid token too.
- MCP can report a task that waits for its voices to be named. One such task
  broke the answer of `list_tasks`, `get_status` and `wait_for_task`.
- `python -m vts.cli.create_api_token` creates a user and a token for a service
  account, and `scripts/live_check.py` walks a running server the way a person
  does, from a link to a copied transcript (`docs/live-check.md`).
- Security: two MCP tools, `get_delivery_status` and `retry_delivery`, did not
  check that the task belongs to the caller. On a server with several users one
  user could read the delivery errors of another's task and have its failed
  deliveries sent again. Both now answer 404, as every other tool does. The web
  API was not affected.
- Queue positions are answered for the caller's own tasks only; the place in the
  queue still counts everybody's.
- "Retry" for a result that could not be delivered sends only that result. If
  another result had failed on its way to the same destination and arrived with
  a later run, it was sent there a second time. `POST
  /api/tasks/{id}/deliveries/retry` and the MCP tool `retry_delivery` take an
  optional `delivery_id` for this; calls without it work as before. The MCP
  tool refuses an empty `delivery_id` or `target_id` instead of retrying all.
- A preset keeps "Don't stop for review": saving one dropped the choice without a
  word, and so did creating a task from a preset over `POST /api/tasks` or the
  MCP tool `submit_video`, which now takes `speaker_no_manual_stop` as well. In
  a preset saved before this version the box has to be ticked once more.
  (vts-64a9)
- A set of video files with cover art is joined into the video. The joined file
  held the covers instead of the picture when they were larger than it, and was
  damaged when the files list their streams in a different order.
- A YouTube video is no longer stored as a recording without video because the
  first player client that answered served audio formats only: the other clients
  are asked first.
- A set of files whose upload the previous version was interrupted in, while
  joining them, is finished with every part under its own name when the parts
  differ in size. Otherwise the page asks to upload them again: the parts could
  be joined in a wrong order.
- Pressing "Create task" again while the task is being sent no longer creates a
  second one, for a link as for files. The form says that it is sending until
  the server has answered.
- An upload in parts that gets nowhere stops with the error after about a minute
  and a half of further tries instead of repeating for ever, and a short network
  outage no longer ends it. A link the server does not answer is given up after
  two minutes; the message says to look in the list before sending again.
- Switching to another user while a task is being sent sends nothing more: an
  unfinished upload is dropped and the form says so. The form is free for the new
  user, and what did become a task is taken out of it.
- The new-task form no longer waits for ever for a setting that never loads:
  after 15 seconds it says what is missing, and the next press sends without it.
  A link does not wait for the upload settings.
- After switching to another user, a late answer for the previous one no longer
  fills the tags, connections and destinations.
- "Don't stop for review" is honoured for a file upload, not only for a link: the
  page did not send it and the upload endpoints did not read it. (vts-j7f6)
- An mp3 fetched from a link is kept as .mp3 (stream copy, not re-encoded)
  instead of Matroska .mka, which Safari and iOS are not known to play. Audio
  already stored as .mka is now served as audio/x-matroska. (vts-r6wh)
- A set of audio files with cover art is accepted: the picture no longer counts
  as video ("contains video, but the set is an audio set"). Such a set is joined
  into audio only, which also lets .m4a files with a PNG cover finish. (vts-qb8s)
- The recording page shows where a result was sent and whether it arrived:
  "About processing" lists each run's deliveries with their state, the reason of
  a failure in plain words and a link to the delivered document. A failed
  delivery is also told under the header, with "Retry". (vts-zhg6)
- In "Process again" an open "Deliver to" or prompt list no longer covers
  "Start from" and "Start"; a press meant for Start could tick a destination
  instead. (vts-em3p)
- A saved or shared result is named after the recording and the tab, such as
  "Board meeting - Summary.md", instead of an id. The name is safe on Windows,
  macOS and Android, and keeps Cyrillic and umlauts. (vts-r00m)
- "Create task" pressed before the form had loaded no longer sends a task
  without your prompts, and loading no longer removes typed tags or overwrites
  chosen settings. The task is sent once the data has arrived; if some of it
  could not be read, the form says what before it sends without it. (vts-kmkv)
- A multi-file upload whose finalize was interrupted and retried could end up
  with the files under each other's names, joined in the wrong order, or with
  one of them lost. (vts-ts0w)
- Files moved on the new-task form are now joined in the order set there; it was
  ignored. An untouched list is sorted as before (recording time, file date,
  name), and the form says so. API clients can send `order` to
  `POST /api/uploads/init`. (vts-porp)
- A link to a source without video (a podcast, a direct .mp3 or .ogg) no
  longer fails when "Audio only" is not ticked: it is found out after the first
  download and processed as audio. A video without sound now says so instead of
  showing an ffmpeg command. (vts-n4sq)

## 1.15.1 — Kept versions expire and lose their audio (vts-wzoc)

- The previous results a reprocessing keeps are removed 60 days after they
  were made. `versions.retention_days` (`VTS_VERSIONS_RETENTION_DAYS`) sets
  another number of days; `0` keeps them forever.
- The working audio in those versions, usually their largest part, is removed as
  soon as the new run completes. Transcripts, results, speaker names and the
  short speaker clips stay for the days above.
- The recording page has "Copy" and "Save" again for the open result tab
  (transcript, clean text, summary, prompt results); they were lost in 1.15.0.
- yt-dlp 2026.12.12 (fixes "cannot access local variable 'new_player_ytcfg'").
- Processing again from Download no longer hands the audio's `.probe.json`
  file to ffmpeg.
- A part of a video that cannot be fetched is tried again and then fails the
  download, instead of being left out silently. A download that is restarted
  begins from the start.

Worth knowing when upgrading:

- The removal is final and starts with the upgrade: set
  `versions.retention_days` first if you want to keep versions longer. A
  recording with an unfinished run, a failed one included, keeps all its
  versions until that run is completed, deleted or archived.
- Versions made by 1.15.0 lose their working audio too, also with `0`. It is
  made again from the source when a run needs it.

## 1.15.0 — Processing, Library and processing again (vts-6ybt)

- **Two tabs.** *Processing* is the current queue; a recording that is done
  moves to the *Library* and is marked *New* until you open it. Rows no longer
  expand: a row opens the recording's page, which has the steps and the log.
- **Process again.** A finished recording can be processed again with other
  settings, from the stage you choose. The previous results are kept as a
  version and come back in full if the new run fails or is cancelled. An
  unfinished run can be changed in place with "Change settings…". This replaces
  "Restart summary" and "Apply a prompt…".
- **MCP:** `reprocess_recording` replaces `regenerate_summary`.
- Archive is an action of the recording: it frees the media and keeps the text
  and results. Media is no longer deleted after a while.

Worth knowing when upgrading:

- With "no manual stop", recognised voices are bound to their people even when
  another voice stays unknown. Before, one unknown voice left all of them
  unnamed.
- During a first run the prompt tabs are already there and say when their
  result appears.
- Every reprocessing keeps the previous version on disk, and Archive does not
  free those versions.
- Run exactly one worker. A deployment with separate web and worker units
  stops the worker before it upgrades.

## Unreleased notes (1.2 → 1.6)

Releases between 1.2 and 1.6 were shipped without individual entries here;
the highlights below cover the user-facing subsystems added in that range.
See `git log` for the full detail.

### Delivery (vts-ouq, vts-929, vts-j2kh, vts-9y7, vts-j8gz)

Finished results can be pushed to an external system automatically.

- Configure **connections** (credentials) and **destinations** (where a result
  goes) in the web UI; a task can deliver any of its results, including the
  output of a user prompt.
- Adapters are pluggable and live out of tree. The adapter contract is
  versioned (major = breaking, minor = additive) and validated at load time;
  a plugin loader installs adapters from GitHub Releases.
- Delivery runs asynchronously with retries and backoff; per-task delivery
  status and a manual retry are exposed over HTTP and MCP.

### Multi-file upload (vts-vm0)

Several files can be uploaded and processed as a single recording. Order is
resolved from `creation_time`, then mtime, then natural filename order, and is
shown in the UI along with the source file list. Audio sets are stream-copied
where possible; incompatible video sets are rejected at validation.

### Speaker diarization and registry (vts-4rt, vts-552, vts-5xz, vts-4nx)

Optional per-task diarization labels who is speaking, and a persistent speaker
registry matches recurring voices across recordings. Unresolved speakers pause
the task in `awaiting_input` for a manual decision. Requires a diarization
sidecar; registry matching needs sidecar `1.1.0+`.

### Task list filtering (vts-rhx)

The task list can be filtered by name, date range and source type.

## 1.1.8 — Task option presets (vts-hp7)

Save a named bundle of task-creation options (language, audio-only,
transcript, prompt selection) as a preset and apply it when creating a task.

- A system read-only "Default" preset reproduces the form's out-of-the-box
  options; users create/edit/delete their own presets.
- The create form has a preset dropdown that fills the options on selection,
  with a single save button (Save as preset / Save changes) and a re-save
  hint when a preset references deleted prompts.
- A manager dialog supports create, edit, delete, duplicate (including
  duplicating system presets into editable user copies), and "make default".
- Each user has one active default preset (`users.default_preset`), which may
  be a system or a user preset; deleting the active default falls back to the
  system "Default".
- HTTP: `GET/POST/PATCH/DELETE /api/presets`, `GET/PUT /api/me/default_preset`.
  MCP: preset CRUD tools plus a `preset` parameter on `submit_video` that the
  server expands (preset options as the base; explicit fields override;
  deleted-prompt refs filtered).

(1.1.6 / 1.1.7 were UI fixes for the restart dialog and prompt selector,
plus MCP/HTTP cleanups — see git history.)

## 1.1.5 — Restart final stage with a different prompt set (vts-2or)

The task-card "Restart final summary only" action now opens a dialog with a
prompt multiselect, prefilled with the task's current set. Restarting reuses
the already-processed transcript (windows + pack) and regenerates the whole
finalize stage for the chosen set. Prompts removed from the set have their
results discarded; the task's set and its results stay consistent.

- HTTP: `POST /api/tasks/restart_summary` accepts an optional `prompts` list
  (only with `mode="final_only"`, non-empty); it swaps the task's prompt set,
  clears old finalize results, rebuilds the finalize step tail, and re-queues.
- The final-restart gate no longer requires the built-in summary to be in the
  set — any task with a completed processed transcript can restart its final
  stage.

## 1.1.0 — Custom prompts (VOS-63)

Users can now create custom prompts and choose, per task, which prompts to
apply to the transcript. Each selected prompt runs independently as its own
final pass over the prepared transcript and produces a separately stored
result. The built-in summary is now one selectable prompt among the set.

### ⚠️ Breaking changes

**Task creation no longer accepts a boolean `summary`.** Both the HTTP API
and the MCP tools now take a `prompts` list of `{source, id}` references
instead.

- **HTTP `POST /api/tasks`** and **`POST /api/tasks/upload`**: the `summary`
  (and alias `do_summary`) field is removed. Send
  `prompts: [{"source": "system", "id": "summary"}, ...]` instead. An empty
  list means "transcript only". For uploads, `prompts` is a JSON-encoded
  string form field.
- **MCP `submit_video`**: the `summary: bool` parameter is replaced by
  `prompts: list[{source, id}]` (defaults to the built-in summary when
  omitted).
- **MCP `get_summary` is removed.** Use `get_prompt_result(task_id, ref)`
  instead; pass `ref = "system:summary"` to fetch the built-in summary.

Old tasks created before this release continue to work: a missing `prompts`
key is interpreted from the legacy `summary` flag (`summary=false` → no
prompts, otherwise → the built-in summary).

### Added

- `prompts` table for per-user custom prompts; Alembic migration `0010_prompts`.
- HTTP prompt management: `GET/POST/PATCH/DELETE /api/prompts`,
  `GET /api/prompts/{id}` (detail), `GET /api/prompts/system/{key}/text`.
- HTTP `GET /api/tasks/{id}/results/{source}/{ref}` to read any prompt's result.
- MCP tools: `list_prompts`, `create_prompt`, `update_prompt`,
  `delete_prompt`, `get_prompt_result`.
- Web UI: a prompt multiselect on the task form, a prompt manager panel
  (create / edit / delete / duplicate, including duplicating built-in
  prompts), and a results dropdown to view each prompt's output.
- Pipeline: dynamic finalize stage — one step per selected prompt
  (`finalize:{source}:{id}`; the built-in summary keeps the
  `summarize_final` step name), each result saved separately.

### Notes

- Progress weights (`STEP_WEIGHT_SECONDS`) were not recalibrated in this
  release; finalize steps reuse the summary final-call estimate. Follow-up
  tracked in bd `vts-b6t`.
