// live-updates.js — in-place task refresh and SSE patches, queue positions.
// Classic script: shares the global scope with the files index.html loads before it.

// Refresh ONE task's runtime from the server and re-render it in place, WITHOUT
// rebuilding the task list. loadTasks() does `taskList.innerHTML = ""`, which
// recreates every card collapsed and loses the open transcript tab; this keeps
// the card's expanded/tab state intact (bug #3, vts-552). Mirrors the in-place
// patch patchTaskStatus already does for completed/failed tasks.
async function refreshTaskInPlace(taskId) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) return;
  let task;
  try {
    task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
  } catch {
    return;
  }
  const runtime = taskEl._runtime;
  if (taskEl._runtime !== runtime || !task) return;
  runtime.baseStatus = String(task.status || runtime.baseStatus);
  runtime.awaitingStep = typeof task.awaiting_step === "string" ? task.awaiting_step : "";
  if (task.capabilities) runtime.capabilities = task.capabilities;
  if (task.stats) runtime.stats = parseTaskStats(task);
  runtime.mediaReady = Boolean(task.media_path);
  runtime.transcriptReady = Boolean(task.transcript_path);
  runtime.summaryReady = Boolean(task.summary_path);
  // The "(N)" on a row's "Resolve voices" button (vts-6ybt).
  runtime.unresolvedVoices = Number.isInteger(task.unresolved_voices) ? task.unresolved_voices : null;
  if (task.options && Array.isArray(task.options.prompt_results)) {
    runtime.promptResults = task.options.prompt_results;
  }
  renderTaskRuntime(taskEl);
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
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) return;
  const runtime = taskEl._runtime;
  const statusBefore = runtime.baseStatus;
  let task;
  try {
    task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
  } catch {
    return;
  }
  if (taskEl._runtime !== runtime || !task) return;
  // Fill only steps no event has reported: an event that arrived during the
  // fetch is newer than the response.
  (Array.isArray(task.steps) ? task.steps : []).forEach((step) => {
    const stepName = String((step && step.name) || "");
    if (stepName && !(stepName in runtime.stepStatusByName)) {
      runtime.stepStatusByName[stepName] = String(step.status || "");
    }
  });
  if (!runtime.currentStepName) {
    const runningStep = findStep(task, "running");
    if (runningStep) {
      runtime.currentStepName = runningStep.name;
      runtime.currentStepStartedAt = parseIsoMs(runningStep.started_at);
    }
  }
  if (!runtime.taskStartedAt) runtime.taskStartedAt = computeTaskStartedAt(task);
  if (!runtime.completedStepMs) runtime.completedStepMs = computeCompletedStepMs(task);
  // Same reasoning for the status: if an event moved it while the request was
  // in flight, the response may predate that event and must not undo it.
  // An answer without a status says nothing about one; it must not be read as
  // a change to "" (which would take a Processing row off the list).
  if (runtime.baseStatus === statusBefore && task.status && String(task.status) !== statusBefore) {
    patchTaskStatus(
      taskId,
      task.status,
      task.error || "",
      task.failure_code || "",
      task.queue,
      typeof task.awaiting_step === "string" ? task.awaiting_step : undefined,
    );
  } else {
    renderTaskRuntime(taskEl);
  }
}

function patchTaskStatus(taskId, status, errorMessage = "", failureCode = "", queue = undefined, awaitingStep = undefined) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
  runtime.baseStatus = String(status || "");
  refreshAboutLive(taskId, { status: String(status || "") });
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
    if (!statusPred.inProcessing(runtime.baseStatus)) {
      void dropTaskRow(taskEl);
      updateQueueWatcherFromDom();
      return;
    }
    // The event carries no voice count; the task read does.
    if (statusPred.needsInput(runtime.baseStatus)) {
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
        // Restart capabilities are computed server-side from the task's final
        // steps; SSE patches cannot derive them, so refresh them here or the
        // restart buttons stay disabled until the next loadTasks().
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
  // The speakers panel is loaded lazily on expand, which assumes the speakers
  // already exist by then. They do not when the card was expanded WHILE
  // diarization was still running: /speaker-matches answered empty, the panel
  // stayed hidden, and nothing reloaded it when the task later paused — the
  // user had to reload the page to bind anyone. Pull it in here, on the event
  // that means the speakers now exist. Only for an expanded card: a collapsed
  // one loads on expand as before, and firing a request per paused task would
  // undo the laziness this panel was built with.
  if (
    runtime.awaitingStep === "match_speakers"
    && statusPred.needsInput(runtime.baseStatus)
    && !taskEl.classList.contains("list-row")
  ) {
    const body = taskEl.querySelector(".task-body");
    const expanded = body && !body.classList.contains("hidden");
    if (expanded && !(Array.isArray(taskEl._speakerRows) && taskEl._speakerRows.length)) {
      void loadSpeakerPanel(taskEl, taskId);
    }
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
  if (stepName) {
    runtime.stepStatusByName[stepName] = stepStatus;
  }
  if (stepStatus === "running") {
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
  refreshAboutLive(taskId);
}

// Redraw ONLY what actually moved in the open dialog, and only for the task it
// is showing. Re-rendering the whole dialog would rebuild the facts table under
// the reader's cursor for a change that touches one row of it (vts-4k1e).
function refreshAboutLive(taskId, { status } = {}) {
  if (!aboutDialogTask || !taskAboutDialog?.open) return;
  if (String(aboutDialogTask.id) !== String(taskId)) return;
  if (status) {
    // Keep the captured object in step with what is on screen: reopening the
    // dialog, or a later step event, must not resurrect the old status.
    aboutDialogTask.status = status;
    const statusEl = taskAboutDialog.querySelector(".about-status");
    if (statusEl) statusEl.textContent = statusText(String(status));
  }
  renderAboutSteps(aboutDialogTask);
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

function appendStreamingText(taskId, readyFlag, panelKey, promptKey, text, separator) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  // A row has no text panels: the text streams into the recording page.
  const panel = taskEl._elements && taskEl._elements[panelKey];
  if (!panel) {
    return;
  }
  const runtime = taskEl._runtime;
  if (!runtime[readyFlag]) {
    runtime[readyFlag] = true;
    renderTaskRuntime(taskEl);
  }
  if (panel.textContent === t(promptKey)) {
    panel.textContent = "";
  }
  const nearBottom = panel.scrollHeight - (panel.scrollTop + panel.clientHeight) <= 24;
  panel.textContent += String(text || "") + separator;
  if (nearBottom) {
    panel.scrollTop = panel.scrollHeight;
  }
}

function appendTranscriptSegment(taskId, text) {
  appendStreamingText(taskId, "transcriptReady", "transcriptPanel", "tab.prompt_transcript", text, " ");
  bumpStreamingChars(taskId, "transcriptPanel", "transcriptChars", text, " ");
}

function appendRedactedSegment(taskId, text) {
  appendStreamingText(taskId, "redactedReady", "redactedPanel", "tab.prompt_redacted", text, "\n");
  bumpStreamingChars(taskId, "redactedPanel", "redactedChars", text, "\n");
}

/** Grow the card's character count as segments stream in.
 *
 *  The size chips are rendered from `runtime.stats`, which only changes when a
 *  task update arrives — so during a long transcription the transcript chip sat
 *  frozen at its first value while text was visibly still arriving. The segment
 *  events carry the text, so the count can follow them.
 *
 *  Deliberately an ESTIMATE that the server later corrects: it counts what this
 *  client received, and a reconnect or a missed event would undercount. Every
 *  task update overwrites it with the authoritative figure from stats, so any
 *  drift is transient and self-healing — which is the right trade for a number
 *  whose job is to show that something is happening.
 */
function bumpStreamingChars(taskId, panelKey, field, text, joiner) {
  const taskEl = findTaskEl(taskId);
  const runtime = taskEl && taskEl._runtime;
  // Like appendStreamingText: only a view with the text panel counts it.
  if (!runtime || !(taskEl._elements && taskEl._elements[panelKey])) return;
  const added = String(text || "").length;
  if (!added) return;
  const stats = runtime.stats || (runtime.stats = {});
  const previous = Number.isInteger(stats[field]) ? stats[field] : 0;
  // The joiner is real text in the assembled artefact, so count it too — but
  // not before the first segment, where nothing is being joined to.
  stats[field] = previous + added + (previous > 0 ? String(joiner || "").length : 0);
  renderTaskSizes(taskEl);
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
function onServerEvent(type, handler) {
  const entry = { type: String(type), listener: serverEventListener(handler) };
  serverEventHandlers.push(entry);
  if (state.eventSource) state.eventSource.addEventListener(entry.type, entry.listener);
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
    patchTaskStatus(payload.task_id, payload.data.status, payload.data.error, payload.data.failure_code, payload.data.queue, payload.data.awaiting_step);
    // "A task the list does not show yet" is the list's question; a
    // recording page has no list, so every other task's event is just noise.
    if (!recordPageId() && !findTaskEl(payload.task_id)) {
      void maybeFlagNewerTask(payload.task_id, payload.data.status);
    }
    // The library listens too: a shown recording repaints its state, an
    // unseen one may have just entered the library (vts-lzad).
    scheduleLibraryLookup(payload.task_id);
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
    appendTranscriptSegment(payload.task_id, payload.data.text);
    // The first text is what puts a recording in the library. A shown card
    // has nothing to learn from a segment; its state follows task_status.
    if (!findLibraryCardForTask(payload.task_id)) {
      scheduleLibraryLookup(payload.task_id);
    }
  });
  state.eventSource.addEventListener("segment_summary_text", (event) => {
    const payload = JSON.parse(event.data);
    appendRedactedSegment(payload.task_id, payload.data.text);
  });
  // Universal "transcript is whole again" signal (vts-at8): fired on first
  // assembly (merge_transcript) AND on rerender after speaker resolve/save.
  // Re-render the raw transcript in place if that tab is open — this is the
  // path that keeps OTHER open tabs/sessions in sync; the resolve/save
  // initiator also refreshes locally (idempotent, just faster for them).
  state.eventSource.addEventListener("transcript_updated", (event) => {
    const payload = JSON.parse(event.data);
    const taskEl = findTaskEl(payload.task_id);
    if (taskEl && getActiveTabName(taskEl) === "transcript") {
      void loadTabContent(taskEl, payload.task_id, "transcript");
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
    setTimeout(() => {
      connectEvents();
      void resyncAfterReconnect();
    }, 2000);
  };
}

