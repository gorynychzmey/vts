// live-updates.js — in-place task refresh and SSE patches, queue positions.
// Classic script: shares the global scope with the files index.html loads before it.

// ---- a read of the run, and the events around it ----
//
// A runtime starts from a read of the run and follows its events. A later read
// is the truth again (takeTaskRead), except for what an event moved while it
// was on its way: the answer may be older than the event. So events number
// what they move ("status", "step:<name>"), and a read remembers the number it
// was asked at. The reads are numbered too: their answers may come in another
// order.

function noteMove(runtime, what) {
  runtime.moves = (runtime.moves || 0) + 1;
  runtime.movedAt = { ...runtime.movedAt, [what]: runtime.moves };
}

function movedSince(runtime, what, since) {
  return ((runtime.movedAt || {})[what] || 0) > since;
}

let readsAsked = 0;

// To be called as a read of `runtime`'s run is sent, for takeTaskRead.
function askRead(runtime) {
  readsAsked += 1;
  return { order: readsAsked, since: runtime.moves || 0 };
}

// What only events fill, and the step each belongs to: a read does not carry
// it, so it stays, unless the step starts anew.
const LIVE_ONLY_FIELDS = {
  download: "download", mediaPhase: "download", segment: "segment_audio",
  diarize: "diarize", llamaStatus: "prepare_llama_model",
};
// What both fill: an event may be a little ahead of the read.
const STAGE_FIELDS = { transcribe: "transcribe_segments", summary: "summarize_windows" };

// The step begins again from nothing (an edit): what it had reached is void.
function voidStepProgress(runtime, step) {
  const blank = createRuntime({});
  for (const [field, owner] of Object.entries({ ...LIVE_ONLY_FIELDS, ...STAGE_FIELDS })) {
    if (owner === step) runtime[field] = blank[field];
  }
}

// Bring a runtime to a read of its run; `asked`: see askRead. Keeps the
// object: a registered view holds it. A part the answer lacks stays as it is.
function takeTaskRead(runtime, task, asked = askRead(runtime)) {
  // A read asked for later has been taken already.
  if ((runtime.readTaken || 0) > asked.order) return;
  runtime.readTaken = asked.order;
  const { since } = asked;
  const fresh = createRuntime(task);
  const keep = (...fields) => fields.forEach((field) => { fresh[field] = runtime[field]; });

  // Changed on this page by the tag manager (setCardTags), which numbers
  // nothing.
  keep("tags");
  if (!fresh.displayName) keep("displayName");
  if (!task.capabilities) keep("capabilities");
  if (!task.options) keep("diarizeEnabled", "enabledSteps", "summaryExpected", "promptResults", "promptRefs");
  if (!task.stats) keep("stats");
  if (!task.status || movedSince(runtime, "status", since)) {
    keep("baseStatus", "awaitingStep", "failureCode", "failureError", "queue", "queuePosition", "unresolvedVoices", "updatedAt");
  } else if (task.awaiting_step === undefined) {
    keep("awaitingStep");
  }

  const moved = Object.keys(runtime.stepStatusByName).filter((step) => movedSince(runtime, `step:${step}`, since));
  if (!Array.isArray(task.steps)) {
    keep("stepStatusByName", "stepAttempts");
  } else {
    for (const step of moved) {
      fresh.stepStatusByName[step] = runtime.stepStatusByName[step];
      fresh.stepAttempts[step] = runtime.stepAttempts[step];
    }
  }
  if (moved.length || !Array.isArray(task.steps)) {
    keep("currentStepName", "failedStepName", "currentStepStartedAt");
    fresh.transcriptReady ||= runtime.transcriptReady;
    fresh.summaryReady ||= runtime.summaryReady;
  }
  if (fresh.taskStartedAt === null) keep("taskStartedAt");

  const startsAnew = (step) => {
    const attempt = runtime.stepAttempts[step] || 0;
    return (attempt > 0 && (fresh.stepAttempts[step] || 0) !== attempt)
      || (isStepFinishedStatus(runtime.stepStatusByName[step] || "") && !isStepFinishedStatus(fresh.stepStatusByName[step] || ""));
  };
  for (const [field, step] of Object.entries(LIVE_ONLY_FIELDS)) {
    if (!startsAnew(step)) keep(field);
  }
  for (const [field, step] of Object.entries(STAGE_FIELDS)) {
    const [live, read] = [runtime[field], fresh[field]];
    const same = !task.progress || !read.total || read.total === live.total;
    if (!startsAnew(step) && same && live.current > read.current) keep(field);
  }
  Object.assign(runtime, fresh);
}

// Read the run a row shows: {task, asked}, for takeTaskRead; null when the row
// shows another runtime by now or the answer is empty. Throws as api() does.
async function readTaskForRow(taskEl, taskId) {
  const runtime = taskEl._runtime;
  const asked = askRead(runtime);
  const task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
  if (taskEl._runtime !== runtime || !task) return null;
  return { task, asked };
}

// Refresh ONE task's runtime from the server and re-render it in place, WITHOUT
// rebuilding the task list. loadTasks() does `taskList.innerHTML = ""`, which
// recreates every card collapsed and loses the open transcript tab; this keeps
// the card's expanded/tab state intact (bug #3, vts-552). Mirrors the in-place
// patch patchTaskStatus already does for completed/failed tasks.
//
// A Processing row whose run is gone (404: deleted elsewhere) or has left
// Processing (cancelled or completed, its event missed) leaves the list, as
// patchTaskStatus does for a pushed status (vts-6ybt).
async function refreshTaskInPlace(taskId) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) return;
  const runtime = taskEl._runtime;
  const leaveList = () => {
    if (!taskEl.isConnected || !taskEl.classList.contains("list-row")) return false;
    void dropTaskRow(taskEl);
    updateQueueWatcherFromDom();
    return true;
  };
  let read;
  try {
    read = await readTaskForRow(taskEl, taskId);
  } catch (err) {
    if (apiStatus(err) === 404) leaveList();
    // The run's next step event reads again (patchTaskStep).
    else runtime.readFailed = true;
    return;
  }
  if (!read) return;
  const { task, asked } = read;
  // Resume with a free worker: "running" is announced before this answer
  // ("queued") arrives, and nothing would announce it again (vts-zswz).
  const moved = movedSince(runtime, "status", asked.since);
  if (task.status && !moved && statusPred.leftProcessing(task.status) && leaveList()) return;
  takeTaskRead(runtime, task, asked);
  renderTaskRuntime(taskEl);
  updateQueueWatcherFromDom();
}

// Catch a card this tab just created up with what happened before it existed.
// The server publishes task_status before answering the create/finalize
// request, and a free worker claims the task and publishes "running" in that
// same window. Those events find no card and are dropped, and the card is then
// rendered from the response — a snapshot from creation time. Nothing re-sends
// "running", so the card said "queue #1" for the whole run. Read the task once
// the card is in the DOM: any event published after that reaches the card
// itself, so between them nothing is lost.
async function reconcileCreatedTask(taskId) {
  await refreshTaskInPlace(taskId);
}

function patchTaskStatus(taskId, status, errorMessage = "", failureCode = "", queue = undefined, awaitingStep = undefined) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
  noteMove(runtime, "status");
  const before = runtime.baseStatus;
  runtime.baseStatus = String(status || "");
  // The run's row was written with it; what the page read before is older.
  runtime.updatedAt = Date.now();
  // The backend emits awaiting_step alongside the status when a task pauses for
  // review (processor.py). Without copying it here, runtime.awaitingStep kept
  // its stale value from the last full load, so the resolve-voices button's
  // gate (awaitingStep === "match_speakers") stayed false and the button never
  // appeared until a page reload (vts-552). Only overwrite when the event
  // actually carries the field, so a plain status event (running, completed)
  // does not blank a value a prior awaiting_input event set.
  if (awaitingStep !== undefined) {
    runtime.awaitingStep = typeof awaitingStep === "string" ? awaitingStep : "";
  }
  if (queue !== undefined) {
    runtime.queue = queue || null;
  }
  // specific status, not a group: failure-specific error/code parsing.
  if (runtime.baseStatus === "failed") {
    runtime.failureError = parseErrorMessage(errorMessage);
    runtime.failureCode = parseFailureCode(failureCode) || detectFailureCode(runtime.failureError);
  } else {
    runtime.failureError = "";
    runtime.failureCode = "";
  }
  if (runtime.baseStatus !== "queued") {
    runtime.queuePosition = null;
  }
  if (taskEl.classList.contains("list-row")) {
    // A run that left Processing (completed, cancelled, archived) leaves the
    // list, the same way a deleted one does: the cursors follow, and an
    // emptied list reloads (vts-6ybt).
    if (statusPred.leftProcessing(runtime.baseStatus)) {
      void dropTaskRow(taskEl);
      updateQueueWatcherFromDom();
      return;
    }
    // The event carries no voice count; the task read does. Nor does it say
    // which steps a run that a worker takes repeats: an edit may start it from
    // an earlier stage, one made in the queue unannounced (vts-jc0q). specific
    // statuses, not a group: a run back from a slot's queue goes on.
    const started = runtime.baseStatus === "running" && before !== "running" && before !== "waiting";
    if (statusPred.needsInput(runtime.baseStatus) || started) {
      void refreshTaskInPlace(taskId);
    }
  }
  // specific status, not a group: running-only timer start (see renderTaskRuntime).
  if (runtime.baseStatus === "running" && !runtime.taskStartedAt) {
    runtime.taskStartedAt = Date.now();
  }
  // specific status, not a group: only a completed run publishes a summary.
  if (runtime.baseStatus === "completed" && runtime.summaryExpected) {
    runtime.summaryReady = true;
    void refreshQueuePositions();
  }
  // specific status, not a group: isFinished() also covers canceled/archived,
  // which would add a final-data fetch this branch never did.
  if (runtime.baseStatus === "completed" || runtime.baseStatus === "failed") {
    void api(`/api/tasks/${taskId}`).then((task) => {
      if (taskEl._runtime === runtime && task) {
        if (task.stats) runtime.stats = parseTaskStats(task);
        runtime.mediaReady = Boolean(task.media_path);
        // Task-dependent capabilities are computed server-side from the task's
        // final steps; SSE patches cannot derive them, so refresh them here or
        // they stay stale until the next loadTasks().
        if (task.capabilities) runtime.capabilities = task.capabilities;
        if (task.options && Array.isArray(task.options.prompt_results)) {
          runtime.promptResults = task.options.prompt_results;
        }
        renderTaskRuntime(taskEl);
      }
    }).catch(() => {});
  }
  renderTaskRuntime(taskEl);
  updateQueueWatcherFromDom();
  if (runtime.baseStatus === "queued") {
    void refreshQueuePositions();
  }
}

function patchTaskStep(taskId, name, status) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
  const stepName = String(name || "");
  const stepStatus = String(status || "");
  const before = runtime.stepStatusByName[stepName];
  if (stepName) {
    noteMove(runtime, `step:${stepName}`);
    runtime.stepStatusByName[stepName] = stepStatus;
  }
  if (stepStatus === "running") {
    if (isStepFinishedStatus(before || "")) {
      // An edit runs it anew, from its first attempt.
      runtime.stepAttempts[stepName] = 1;
      voidStepProgress(runtime, stepName);
    } else if (before !== "running") { // else a read was faster than its event
      runtime.stepAttempts[stepName] = (runtime.stepAttempts[stepName] || 0) + 1;
    }
    runtime.currentStepName = stepName;
    runtime.failedStepName = "";
    runtime.currentStepStartedAt = Date.now();
    if (!runtime.taskStartedAt) {
      runtime.taskStartedAt = Date.now();
    }
  } else if (stepStatus === "failed") {
    runtime.currentStepName = stepName;
    runtime.failedStepName = stepName;
    // Fold the just-finished (failed) step's live duration into the running
    // total so the work-time timer stays continuous. Skipped steps take no
    // time, so they are not folded in.
    if (runtime.currentStepName === stepName && runtime.currentStepStartedAt) {
      const stepMs = Date.now() - runtime.currentStepStartedAt;
      if (stepMs > 0) {
        runtime.completedStepMs = (runtime.completedStepMs || 0) + stepMs;
      }
      runtime.currentStepStartedAt = null;
    }
  } else if (stepStatus === "completed" || stepStatus === "skipped") {
    if (runtime.currentStepName === stepName) {
      // Accumulate this step's own duration into the work-time total before
      // clearing the running marker, so the timer keeps summing per-step
      // durations across the whole run (and never counts the idle gap before
      // the next step starts). Mirrors computeCompletedStepMs.
      if (stepStatus === "completed" && runtime.currentStepStartedAt) {
        const stepMs = Date.now() - runtime.currentStepStartedAt;
        if (stepMs > 0) {
          runtime.completedStepMs = (runtime.completedStepMs || 0) + stepMs;
        }
      }
      runtime.currentStepName = "";
      runtime.currentStepStartedAt = null;
    }
  }
  if (stepStatus === "completed" && stepName === "merge_transcript") {
    runtime.transcriptReady = true;
  }
  // The recording's length is known once its media is there. A read that
  // failed is made up for: once per event, whether or not it succeeds.
  if (runtime.readFailed || (stepStatus === "completed" && !runtime.stats.recordingSeconds)) {
    runtime.readFailed = false;
    void refreshTaskInPlace(taskId);
  }
  // When a finalize step completes a new prompt_results entry has been written
  // server-side. Re-fetch the task so the results dropdown picks it up without
  // waiting for the next full poll.
  if (
    stepStatus === "completed" &&
    (stepName === "summarize_final" || stepName.startsWith("finalize:"))
  ) {
    void api(`/api/tasks/${taskId}`).then((task) => {
      if (taskEl._runtime === runtime && task && task.options) {
        if (task.capabilities) runtime.capabilities = task.capabilities;
        runtime.promptResults = Array.isArray(task.options.prompt_results)
          ? task.options.prompt_results
          : runtime.promptResults;
        // A completed result means the Results tab can open even for a
        // custom-prompt-only task (no summary_path).
        if (runtime.promptResults.some((r) => r && r.status === "completed")) {
          runtime.summaryReady = true;
        }
        renderTaskRuntime(taskEl);
      }
    }).catch(() => {});
  }
  renderTaskRuntime(taskEl);
}

// ---- runtime views ----
//
// A task's live state is a `runtime` object: the card keeps one on its element
// (taskEl._runtime), and another view of the same task (the recording page)
// keeps its own. The progress patchers below apply each event to every target,
// so a second view follows progress without a card on screen.

const runtimeViews = new Map(); // task id -> Set of {runtime, render}

// Add a view of a task's progress. `view.runtime` has the card runtime's
// shape (see task-runtime.js); `view.render()` runs after each patch.
// Returns the function that removes the view again.
function registerRuntimeView(taskId, view) {
  const id = String(taskId);
  let views = runtimeViews.get(id);
  if (!views) {
    views = new Set();
    runtimeViews.set(id, views);
  }
  views.add(view);
  return () => {
    const current = runtimeViews.get(id);
    if (!current) return;
    current.delete(view);
    if (!current.size) runtimeViews.delete(id);
  };
}

// Everything showing this task's progress: its card, if one is rendered, then
// every registered view.
function runtimeTargets(taskId) {
  const targets = [];
  const taskEl = findTaskEl(taskId);
  if (taskEl && taskEl._runtime) {
    targets.push({ runtime: taskEl._runtime, render: () => renderTaskRuntime(taskEl), card: true });
  }
  const views = runtimeViews.get(String(taskId));
  if (views) views.forEach((view) => targets.push(view));
  return targets;
}

// Apply `patch(runtime)` to every target of a task and render it. A
// registered view runs inside its own try/catch: one broken view must not
// stop the views after it, nor make the event listener throw.
function patchRuntimeTargets(taskId, patch) {
  for (const target of runtimeTargets(taskId)) {
    if (target.card) {
      patch(target.runtime);
      target.render();
      continue;
    }
    try {
      patch(target.runtime);
      target.render();
    } catch (err) {
      console.warn("a runtime view failed to update", err);
    }
  }
}

function patchTaskProgress(taskId, phase, payload) {
  patchRuntimeTargets(taskId, (runtime) => {
    const stepPhase = String(phase || "");
    // specific status, not a group: only a running task emits download progress.
    if (!runtime.currentStepName && runtime.baseStatus === "running") {
      runtime.currentStepName = "download";
    }
    runtime.download.phase = stepPhase;
    if (stepPhase === "video") {
      runtime.download.video = normalizeProgress(payload.progress);
      runtime.download.hasVideo = true;
    } else if (stepPhase === "audio") {
      runtime.download.audio = normalizeProgress(payload.progress);
      runtime.download.hasAudio = true;
    }
    const mediaTitle = typeof payload.media_title === "string" ? payload.media_title.trim() : "";
    const mediaFilename = typeof payload.media_filename === "string" ? payload.media_filename.trim() : "";
    // Discovered media metadata only fills an empty name — a user rename
    // (e.g. while the task was queued) must survive, same rule as the backend.
    if (!runtime.displayName) {
      runtime.displayName = mediaTitle || mediaFilename;
    }
  });
}

function patchSegmentProgress(taskId, current, total) {
  patchRuntimeTargets(taskId, (runtime) => {
    runtime.segment.current = Number(current) || 0;
    runtime.segment.total = Number(total) || 0;
    // specific status, not a group: only a running task emits segment progress.
    if (runtime.baseStatus === "running" && !runtime.currentStepName) {
      runtime.currentStepName = "segment_audio";
    }
  });
}

function patchTaskPhase(taskId, phase, status) {
  patchRuntimeTargets(taskId, (runtime) => {
    const phaseName = String(phase || "").toLowerCase();
    const phaseStatus = String(status || "").toLowerCase();
    if (phaseStatus === "running" && (phaseName === "video" || phaseName === "audio") && !runtime.currentStepName) {
      runtime.currentStepName = "download";
    }
    runtime.mediaPhase = phaseStatus === "running" ? phaseName : "";
  });
}

function patchLlamaModelProgress(taskId, status) {
  patchRuntimeTargets(taskId, (runtime) => {
    runtime.llamaStatus = status === "loading" ? "loading" : status === "ready" ? "ready" : "idle";
    if (runtime.llamaStatus === "loading" && !runtime.currentStepName) {
      runtime.currentStepName = "prepare_llama_model";
      runtime.currentStepStartedAt = Date.now();
    }
  });
}

function patchTranscribeProgress(taskId, current, total) {
  patchRuntimeTargets(taskId, (runtime) => {
    runtime.transcribe.current = Number(current) || 0;
    runtime.transcribe.total = Number(total) || 0;
  });
}

function patchSummaryProgress(taskId, current, total) {
  patchRuntimeTargets(taskId, (runtime) => {
    runtime.summary.current = Number(current) || 0;
    runtime.summary.total = Number(total) || 0;
  });
}

function patchDiarizeProgress(taskId, step, current, total) {
  patchRuntimeTargets(taskId, (runtime) => {
    // The step matters: only "embeddings" carries a total, so the render branch
    // reads it to decide between a percentage and a running indicator.
    runtime.diarize.step = String(step || "");
    runtime.diarize.current = Number(current) || 0;
    runtime.diarize.total = Number(total) || 0;
    if (runtime.diarize.step === "embeddings" && runtime.diarize.total > 0) {
      const reached = Math.min(1, runtime.diarize.current / runtime.diarize.total);
      runtime.diarize.peak = Math.max(runtime.diarize.peak || 0, reached);
    }
  });
}

function updateQueueWatcher(tasks) {
  const hasQueued = (tasks || []).some((task) => String(task.status || "") === "queued");
  if (hasQueued && !state.queueTimer) {
    state.queueTimer = window.setInterval(() => {
      void refreshQueuePositions();
    }, QUEUE_POLL_INTERVAL_MS);
  } else if (!hasQueued && state.queueTimer) {
    window.clearInterval(state.queueTimer);
    state.queueTimer = null;
  }
}

function updateQueueWatcherFromDom() {
  // specific status, not a group: only `queued` tasks have a queue position to
  // poll; isPending() would also spin the timer up for `waiting` tasks.
  const hasQueued = Array.from(document.querySelectorAll(".task")).some((taskEl) => {
    return taskEl._runtime && taskEl._runtime.baseStatus === "queued";
  });
  if (hasQueued && !state.queueTimer) {
    state.queueTimer = window.setInterval(() => {
      void refreshQueuePositions();
    }, QUEUE_POLL_INTERVAL_MS);
  } else if (!hasQueued && state.queueTimer) {
    window.clearInterval(state.queueTimer);
    state.queueTimer = null;
  }
}

async function refreshQueuePositions() {
  if (state.queueRefreshInFlight) {
    return;
  }
  state.queueRefreshInFlight = true;
  try {
    const positions = await api("/api/tasks/queue-positions");
    document.querySelectorAll(".task").forEach((taskEl) => {
      const runtime = taskEl._runtime;
      if (!runtime) {
        return;
      }
      const taskId = taskEl.dataset.taskId || "";
      const pos = positions[taskId];
      runtime.queuePosition = parseQueuePosition(pos !== undefined ? pos : null);
      renderTaskRuntime(taskEl);
    });
  } catch {
    // Ignore transient API errors in queue polling.
  } finally {
    state.queueRefreshInFlight = false;
  }
}

// ---- server event registry ----
//
// Listeners a view adds for server-sent events. connectEvents() creates a new
// EventSource on every reconnect, so a listener added to one source directly
// would go silent after the first drop; these are attached to every source.

const serverEventHandlers = []; // {type, listener}
const eventsResyncHandlers = [];

function serverEventListener(handler) {
  return (event) => handler(JSON.parse(event.data));
}

// Call `handler(payload)` with the parsed JSON of every `type` event, on the
// current stream and on every one after a reconnect.
// Returns a function that removes the handler again.
function onServerEvent(type, handler) {
  const entry = { type: String(type), listener: serverEventListener(handler) };
  serverEventHandlers.push(entry);
  if (state.eventSource) state.eventSource.addEventListener(entry.type, entry.listener);
  return () => {
    const at = serverEventHandlers.indexOf(entry);
    if (at !== -1) serverEventHandlers.splice(at, 1);
    if (state.eventSource) state.eventSource.removeEventListener(entry.type, entry.listener);
  };
}

// Call `handler()` after the stream reconnects, to re-read what events may
// have been missed while it was down (see resyncAfterReconnect).
function onEventsResync(handler) {
  eventsResyncHandlers.push(handler);
}

function connectEvents() {
  if (state.eventSource) {
    state.eventSource.close();
  }
  const url = new URL("/api/events", window.location.origin);
  if (state.actingAs) {
    url.searchParams.set("as_user", state.actingAs);
  }
  if (isLocalDevHost()) {
    url.searchParams.set("dev_user", state.authUser);
  }
  state.eventSource = new EventSource(url.toString(), { withCredentials: false });
  serverEventHandlers.forEach(({ type, listener }) => {
    state.eventSource.addEventListener(type, listener);
  });

  // After a break the library reads what it missed (vts-vf72).
  state.eventSource.addEventListener("open", () => scheduleLibraryCatchUp());

  state.eventSource.addEventListener("server_version", (event) => {
    const payload = JSON.parse(event.data);
    const serverVersion = String(payload.version || "");
    setVersionLabel(serverVersion || BUILD_VERSION);
    if (serverVersion && serverVersion !== BUILD_VERSION) {
      forceReloadToVersion(serverVersion);
    }
  });

  state.eventSource.addEventListener("media_progress", (event) => {
    const payload = JSON.parse(event.data);
    const phase = String((payload.data && payload.data.phase) || "");
    patchTaskProgress(payload.task_id, phase, payload.data || {});
  });
  state.eventSource.addEventListener("task_status", (event) => {
    const payload = JSON.parse(event.data);
    // Asked before the patch: a shown row that leaves Processing is dropped by
    // it, and the drop refreshes the count itself.
    const hadRow = Boolean(findTaskEl(payload.task_id));
    patchTaskStatus(payload.task_id, payload.data.status, payload.data.error, payload.data.failure_code, payload.data.queue, payload.data.awaiting_step);
    if (statusPred.leftProcessing(payload.data.status)) forgetAnnouncedRun(payload.task_id);
    // "A task the list does not show yet" is the list's question; a
    // recording page has no list, so every other task's event is just noise.
    if (!recordPageId() && !findTaskEl(payload.task_id)) {
      // A run that left Processing before its row was loaded (page 2 still
      // coming, or beyond the scroll) has no row to drop, but the count the
      // pill shows has changed.
      if (!hadRow && statusPred.leftProcessing(payload.data.status)) {
        void refreshTasksCount(state.taskPaging.epoch);
      }
      void maybeFlagNewerTask(payload.task_id, payload.data.status);
    }
    // The library listens too: a shown recording repaints its state, an
    // unseen one may have just entered the library (vts-lzad). The event
    // names the run's recording, which is what the library lists (vts-6ybt).
    scheduleLibraryLookup(payload.task_id, payload.data && payload.data.recording_id);
  });
  // Voices matched automatically name people without a pause or a status
  // change, after a run with nobody named yet was left off the filtered list.
  state.eventSource.addEventListener("transcript_updated", (event) => {
    const payload = JSON.parse(event.data);
    if (!recordPageId() && personFilterIds("tasks").length && !findTaskEl(payload.task_id)) {
      void maybeFlagNewerTask(payload.task_id);
    }
  });
  // Its runs say so too, but a recording may have none left (vts-dzin).
  state.eventSource.addEventListener("recording_deleted", (event) => {
    const payload = JSON.parse(event.data);
    scheduleLibraryLookup("", payload.data && payload.data.recording_id);
  });
  state.eventSource.addEventListener("step", (event) => {
    const payload = JSON.parse(event.data);
    patchTaskStep(payload.task_id, payload.data.name, payload.data.status);
  });
  state.eventSource.addEventListener("phase", (event) => {
    const payload = JSON.parse(event.data);
    patchTaskPhase(payload.task_id, payload.data.phase, payload.data.status);
  });
  state.eventSource.addEventListener("llama_model_progress", (event) => {
    const payload = JSON.parse(event.data);
    patchLlamaModelProgress(payload.task_id, payload.data.status);
  });
  state.eventSource.addEventListener("transcribe_progress", (event) => {
    const payload = JSON.parse(event.data);
    patchTranscribeProgress(payload.task_id, payload.data.segment_index, payload.data.total);
  });
  state.eventSource.addEventListener("segment_progress", (event) => {
    const payload = JSON.parse(event.data);
    patchSegmentProgress(payload.task_id, payload.data.current, payload.data.total);
  });
  state.eventSource.addEventListener("summary_progress", (event) => {
    const payload = JSON.parse(event.data);
    patchSummaryProgress(payload.task_id, payload.data.current, payload.data.total);
  });
  state.eventSource.addEventListener("diarize_progress", (event) => {
    const payload = JSON.parse(event.data);
    patchDiarizeProgress(
      payload.task_id,
      payload.data.step,
      payload.data.completed,
      payload.data.total
    );
  });
  state.eventSource.addEventListener("transcript_segment_text", (event) => {
    const payload = JSON.parse(event.data);
    // The first text is what puts a recording in the library. A shown row
    // has nothing to learn from a segment; its state follows task_status.
    // (The text itself streams into the recording page, record/live.js.)
    if (!findLibraryCardForTask(payload.task_id)) {
      scheduleLibraryLookup(payload.task_id);
    }
  });
  // The server is stopping (deploy or restart) and says so before closing the
  // stream, so we come back deliberately instead of waiting out onerror's
  // blind 2s backoff. Nulling state.eventSource first also stops onerror —
  // which fires as the stream drops — from scheduling a second reconnect.
  // A shutdown almost always means a new version is landing; the reconnect's
  // server_version frame triggers the reload when it does.
  state.eventSource.addEventListener("server_shutdown", () => {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
    noteLibraryMissedEvents();
    setTimeout(() => {
      connectEvents();
      void resyncAfterReconnect();
    }, 1000);
  });

  state.eventSource.onerror = () => {
    if (!state.eventSource) {
      // Already handled — server_shutdown got here first and has queued its
      // own reconnect. Doing it again would open two streams.
      return;
    }
    state.eventSource.close();
    state.eventSource = null;
    noteLibraryMissedEvents();
    setTimeout(() => {
      connectEvents();
      void resyncAfterReconnect();
    }, 2000);
  };
}

