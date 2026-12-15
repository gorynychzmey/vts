// list-rows.js — the Processing list's two-line rows (vts-6ybt).
// Classic script: shares the global scope with the files index.html loads before it.
//
// A row does not expand. Line 1 is the status dot, the title (a link to the
// recording page, stretched over the whole row) and at most one action: the
// one the user is expected to take. Line 2 says where the run is: the step and
// overall progress, the queue position, the error, or what it waits for.
// Everything else lives on the recording page.

const taskRowTemplate = document.getElementById("task-row-template");

// The recording page for an id (a task id or a recording id; the page takes
// both). `from: "library"` makes the page's way back name the Library.
function recordingPageHref(id, { from } = {}) {
  const path = "/r/" + encodeURIComponent(String(id || ""));
  return buildPath(from === "library" ? `${path}?from=library` : path);
}

const ROW_ACTION_ICONS = {
  pause: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 6v12M16 6v12" /></svg>',
  resume: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m8 6 10 6-10 6z" /></svg>',
  voices: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a3 3 0 0 1 3 3v4a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3z"/><path d="M6 11a6 6 0 0 0 12 0"/><path d="M12 17v4"/></svg>',
  retry: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12a9 9 0 1 0 2.64-6.36L3 8"/><path d="M3 3v5h5"/></svg>',
};

// The one action a row offers, by precedence; null when the user has nothing
// to do here (the run is moving on its own, or it has finished).
function rowAction(runtime) {
  const status = runtime.baseStatus;
  if (statusPred.canPause(status)) {
    return { kind: "pause", label: t("processing.pause"), tooltip: t("action.pause") };
  }
  // specific status, not a group: canResume also covers failed and
  // awaiting_input, which get their own action below.
  if (status === "paused") {
    return { kind: "resume", label: t("processing.resume"), tooltip: t("action.resume") };
  }
  if (statusPred.needsInput(status) && runtime.awaitingStep === "match_speakers") {
    const n = Number(runtime.unresolvedVoices);
    const label = Number.isInteger(n) && n > 0
      ? t("record.resolve_voices", { n })
      : t("action.resolve_voices");
    return { kind: "voices", label, tooltip: t("action.resolve_voices") };
  }
  // specific status, not a group: a failed run is resumable, and resuming it
  // is the retry.
  if (status === "failed") {
    return { kind: "retry", label: t("action.retry"), tooltip: t("action.retry") };
  }
  return null;
}

function runRowAction(rowEl) {
  const runtime = rowEl._runtime;
  const action = runtime ? rowAction(runtime) : null;
  if (!action) return;
  if (action.kind === "pause") void pauseTask(runtime.id);
  else if (action.kind === "resume" || action.kind === "retry") void resumeTask(runtime.id);
  else if (action.kind === "voices") void openVoiceDialog(runtime.id, true);
}

// The step a run stands at. A paused or waiting run has no step running, so
// it names the step it resumes at: the first enabled step not finished yet.
function rowStepLine(runtime) {
  const step = resolveActiveStep(runtime)
    || runtime.enabledSteps.find((name) => !isStepFinishedStatus(runtime.stepStatusByName[name] || ""));
  return stepLineText(runtime, step || "");
}

// Line 2: the state of the run in words, and whether the progress bar shows.
function rowStateLine(runtime) {
  const status = runtime.baseStatus;
  // specific statuses, not groups: each one has its own wording.
  if (status === "queued") {
    return { text: statusWords(status, runtime.queuePosition, runtime.queue), progress: false };
  }
  if (status === "running" || status === "waiting") {
    return { text: rowStepLine(runtime), progress: true };
  }
  if (status === "paused") {
    return { text: t("processing.paused_line", { line: rowStepLine(runtime) }), progress: false };
  }
  if (statusPred.needsInput(status)) {
    return {
      text: runtime.awaitingStep === "match_speakers" ? t("record.waiting_voices") : statusText(status),
      progress: false,
    };
  }
  if (status === "failed") {
    return { text: resolveFailureMessage(runtime), progress: false };
  }
  return { text: statusText(status), progress: false };
}

function renderTaskRowRuntime(rowEl) {
  const runtime = rowEl && rowEl._runtime;
  const elements = rowEl && rowEl._elements;
  if (!runtime || !elements) return;

  for (const cls of Array.from(rowEl.classList)) {
    if (cls.startsWith("status-")) rowEl.classList.remove(cls);
  }
  rowEl.classList.add(`status-${runtime.baseStatus}`);
  const statusLabel = statusWords(runtime.baseStatus, runtime.queuePosition, runtime.queue);
  elements.statusEl.setAttribute("title", statusLabel);
  elements.statusEl.setAttribute("aria-label", statusLabel);

  const name = displayNameFor(runtime.displayName, runtime.sourceUrl);
  elements.titleText.textContent = name;
  elements.titleLink.href = recordingPageHref(runtime.id);

  const action = rowAction(runtime);
  elements.actionBtn.hidden = !action;
  if (action) {
    if (elements.actionBtn.dataset.kind !== action.kind) {
      elements.actionIcon.innerHTML = ROW_ACTION_ICONS[action.kind];
      elements.actionBtn.dataset.kind = action.kind;
    }
    // Into the inner span: the button also holds the icon.
    elements.actionLabel.textContent = action.label;
    elements.actionBtn.setAttribute("data-tooltip", action.tooltip);
  }

  const line = rowStateLine(runtime);
  elements.stateEl.textContent = line.text;
  elements.progressWrap.hidden = !line.progress;
  if (line.progress) {
    const overall = computeOverallProgress(runtime);
    elements.progressWrap.classList.toggle("indeterminate", overall.indeterminate);
    elements.progressFill.style.width = `${Math.round(overall.value * 100)}%`;
    elements.progressText.textContent = overall.text;
    elements.progressWrap.setAttribute("aria-valuenow", String(Math.round(overall.value * 100)));
  }
  renderTaskTags(rowEl);
}

function renderTaskRow(task) {
  const node = taskRowTemplate.content.cloneNode(true);
  const root = node.querySelector(".list-row");
  applyI18n(root);
  root.dataset.taskId = task.id;
  root.dataset.createdAt = task.created_at;
  root._elements = {
    statusEl: root.querySelector(".task-dot"),
    titleLink: root.querySelector(".list-row-link"),
    titleText: root.querySelector(".list-row-title"),
    actionBtn: root.querySelector(".list-row-action"),
    actionIcon: root.querySelector(".list-row-action-icon"),
    actionLabel: root.querySelector(".list-row-action-label"),
    stateEl: root.querySelector(".list-row-state"),
    progressWrap: root.querySelector(".list-row-progress"),
    progressFill: root.querySelector(".list-row-progress-fill"),
    progressText: root.querySelector(".list-row-progress-text"),
  };
  root._runtime = createRuntime(task);
  root._elements.actionBtn.addEventListener("click", (event) => {
    // The row is a link; the button sits above it and must not open the page.
    event.preventDefault();
    event.stopPropagation();
    runRowAction(root);
  });
  renderTaskRowRuntime(root);
  return root;
}

// Put a row that just entered Processing where the list's order puts it:
// newest first by (created_at, id). False when it is already shown.
function insertTaskRowInOrder(task) {
  if (!task || !task.id || findTaskEl(task.id)) return false;
  const row = renderTaskRow(task);
  const rows = Array.from(taskList.querySelectorAll(".task"));
  const before = rows.find((el) => isNewerThan(task.created_at, task.id, cursorOf(el)));
  taskList.insertBefore(row, before || null);
  updateHeadTail();
  updateSentinel();
  updateQueueWatcherFromDom();
  void refreshTasksCount(state.taskPaging.epoch);
  return true;
}

// Take a row off the list when its run left Processing (or was deleted).
// The cursors come from the first and last row on screen, so they are
// recomputed; when that was the last row, the list is reloaded instead — an
// empty list has no cursor to page from (see removeTask).
async function dropTaskRow(taskEl) {
  if (!taskEl) return;
  taskEl.remove();
  if (!taskList.querySelector(".task")) {
    await loadTasks();
    return;
  }
  updateHeadTail();
  updateSentinel();
  void refreshTasksCount(state.taskPaging.epoch);
}
