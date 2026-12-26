// list-rows.js — the two-line rows of the Processing and Library lists (vts-6ybt).
// Classic script: shares the global scope with the files index.html loads before it.
//
// A row does not expand. Line 1 is the status dot, the title (a link to the
// recording page, stretched over the whole row) and at most one action: the
// one the user is expected to take. Line 2 says where the run is: the step and
// overall progress, the queue position, the error, or what it waits for.
// Everything else lives on the recording page.

const taskRowTemplate = document.getElementById("task-row-template");
const recordingRowTemplate = document.getElementById("recording-row-template");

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

// Take a run's action (rowAction). `options` goes to resumeTask: a view that is
// not the list says there how it repaints itself.
async function performRunAction(runtime, action, options) {
  if (action.kind === "pause") await pauseTask(runtime.id);
  else if (action.kind === "resume" || action.kind === "retry") await resumeTask(runtime.id, options);
  else if (action.kind === "voices") await openVoiceDialog(runtime.id, true);
}

// One action at a time per row: a second click while the first request is in
// flight would send it twice (a double Resume re-queues the run twice).
async function runRowAction(rowEl) {
  const runtime = rowEl._runtime;
  const action = runtime ? rowAction(runtime) : null;
  if (!action || rowEl._actionBusy) return;
  rowEl._actionBusy = true;
  try {
    await performRunAction(runtime, action);
  } finally {
    rowEl._actionBusy = false;
  }
}

// The step a run stands at. A paused or waiting run has no step running, so
// it names the step it resumes at: the first enabled step not finished yet.
function rowStepLine(runtime) {
  const step = resolveActiveStep(runtime)
    || runtime.enabledSteps.find((name) => !isStepFinishedStatus(runtime.stepStatusByName[name] || ""));
  return stepLineText(runtime, step || "");
}

// HH:MM of a timestamp in ms, local time, 24-hour; "" when there is none.
function clockTime(ms) {
  if (!Number.isFinite(ms)) return "";
  const at = new Date(ms);
  return `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
}

// Line 2: the state of the run in words, and whether the progress bar shows.
// A running run also says when it started: the expanding card's work-time
// timer moved to About processing, and the row keeps the one time a glance
// needs (vts-6ybt).
function rowStateLine(runtime) {
  const status = runtime.baseStatus;
  // specific statuses, not groups: each one has its own wording.
  if (status === "queued") {
    return { text: statusWords(status, runtime.queuePosition, runtime.queue), progress: false };
  }
  if (status === "running") {
    const started = clockTime(runtime.taskStartedAt);
    const line = rowStepLine(runtime);
    return {
      text: started ? t("processing.running_line", { line, time: started }) : line,
      progress: true,
    };
  }
  if (status === "waiting") {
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
  // What the tags beside them get depends on the text, on the bar being there,
  // on its percentage's length (a monospaced font) and on the time left.
  // Events that change none of them measure nothing.
  const overall = line.progress ? computeOverallProgress(runtime) : null;
  const timeLeft = runTimeLeftText(runtime);
  const widthKey = `${line.text}\u0000${overall ? overall.text.length : ""}\u0000${timeLeft}`;
  if (rowEl._tagsWidthKey !== widthKey) {
    rowEl._tagsWidthKey = widthKey;
    scheduleTagRefit(rowEl);
  }
  elements.stateEl.textContent = line.text;
  elements.progressWrap.hidden = !line.progress;
  if (elements.timeLeftEl.textContent !== timeLeft) elements.timeLeftEl.textContent = timeLeft;
  rowEl.classList.toggle("has-time-left", Boolean(timeLeft) || keepsTimeLeftPlace(runtime));
  if (overall) {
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
    timeLeftEl: root.querySelector(".list-row-time-left"),
  };
  // One row per recording: a run's row takes the place of another run's
  // (makeRoomForRun).
  if (task.recording_id) root.dataset.recordingId = String(task.recording_id);
  root._runtime = createRuntime(task);
  root._elements.actionBtn.addEventListener("click", (event) => {
    // The row is a link; the button sits above it and must not open the page.
    event.preventDefault();
    event.stopPropagation();
    void runRowAction(root);
  });
  renderTaskRowRuntime(root);
  return root;
}

// The Processing list shows one row per recording: the server lists only a
// recording's one unfinished run, but a row shown earlier may be another run
// of it whose removal was not heard (a failed run deleted, then a new run
// started). A run's row is put in only after the recording's other rows go.
// False when a newer run of the recording is already shown: that row stays,
// and this run's does not go in.
function makeRoomForRun(task) {
  const recordingId = String((task && task.recording_id) || "");
  if (!recordingId || !taskList) return true;
  const others = Array.from(taskList.querySelectorAll(`.task[data-recording-id="${CSS.escape(recordingId)}"]`))
    .filter((el) => el.dataset.taskId !== String(task.id));
  if (others.some((el) => !isNewerThan(task.created_at, task.id, cursorOf(el)))) return false;
  others.forEach((el) => el.remove());
  return true;
}

// Put a run's row where the list's order puts it: newest first by
// (created_at, id). False when it is already shown (or a newer run of its
// recording is).
function placeTaskRow(task) {
  if (!task || !task.id || findTaskEl(task.id) || !makeRoomForRun(task)) return false;
  const row = renderTaskRow(task);
  const rows = Array.from(taskList.querySelectorAll(".task"));
  const before = rows.find((el) => isNewerThan(task.created_at, task.id, cursorOf(el)));
  taskList.insertBefore(row, before || null);
  return true;
}

// Put in the row of a run that just entered Processing. False as placeTaskRow.
function insertTaskRowInOrder(task) {
  if (!placeTaskRow(task)) return false;
  // On screen now, however it got here.
  if (state.taskPaging.newIds.delete(String(task.id))) showNewTasksBanner();
  updateHeadTail();
  updateSentinel();
  updateQueueWatcherFromDom();
  void refreshTasksCount(state.taskPaging.epoch);
  return true;
}

// Take a row off the list when its run left Processing (or was deleted).
// The cursors come from the first and last row on screen, so they are
// recomputed; when that was the last row, the list is reloaded instead — an
// empty list has no cursor to page from.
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

// ---- Tags on a row ---------------------------------------------------------
// A row's tags get what line 2 leaves free (the CSS gives the box no width of
// its own), and a chip is shown whole or not at all: a chip cut mid-word reads
// as a different tag. The ones that do not fit are counted in a "+N" chip, and
// when not even that fits the tags stay out of the way of the text.

// Rows are not observed one by one: an element that is display:none (a
// tag-less row, a row on the hidden tab) reports no size at all, not even on
// removal, so a per-row observer could never let go of it. The two lists are
// watched instead, once: a width change (rotation, the tab becoming visible)
// refits every row, and a row added later is fitted as it arrives.
function refitRowTags(list) {
  list.querySelectorAll(".list-row .task-tags:not(.hidden)").forEach(fitRowTags);
}

function watchRowList(list) {
  if (!list || list._rowsWatched || typeof ResizeObserver !== "function") return;
  list._rowsWatched = true;
  new ResizeObserver(() => refitRowTags(list)).observe(list);
  new MutationObserver((records) => {
    for (const record of records) {
      record.addedNodes.forEach((node) => {
        if (node.nodeType !== 1) return;
        node.querySelectorAll(".task-tags:not(.hidden)").forEach(fitRowTags);
      });
    }
  }).observe(list, { childList: true });
  // Web fonts change chip and text widths once they load, and each script is a
  // file of its own: the first Russian word brings one long after the start.
  if (document.fonts && document.fonts.ready) {
    void document.fonts.ready.then(() => refitRowTags(list));
    document.fonts.addEventListener("loadingdone", () => refitRowTags(list));
  }
}

// Line 2 of a row changed: fit its tags again if that left them another width.
// Once per frame for all such rows, the widths read together before any chip
// is touched, so a burst of events costs one layout.
const tagRefitRows = new Set();

function scheduleTagRefit(rowEl) {
  if (!tagRefitRows.size) requestAnimationFrame(refitChangedRowTags);
  tagRefitRows.add(rowEl);
}

function refitChangedRowTags() {
  const boxes = [...tagRefitRows]
    .map((rowEl) => rowEl.querySelector(".task-tags:not(.hidden)"))
    .filter((box) => box && box.isConnected);
  tagRefitRows.clear();
  boxes.filter((box) => box.clientWidth !== box._fittedRoom).forEach((box) => fitRowTags(box));
}

watchRowList(document.getElementById("task-list"));
watchRowList(document.getElementById("library-list"));

// Also called when a row's tags change; a row not on the page yet is fitted
// when the list receives it.
function fitRowTags(box) {
  const chips = Array.from(box.querySelectorAll(":scope > .tag-chip:not(.tag-more)"));
  box.querySelectorAll(":scope > .tag-more").forEach((el) => el.remove());
  box.removeAttribute("title");
  for (const chip of chips) chip.style.display = "";
  const room = box.clientWidth;
  box._fittedRoom = room;
  if (!chips.length || !room) return;
  const gap = parseFloat(getComputedStyle(box).columnGap) || 0;
  const widths = chips.map((chip) => chip.getBoundingClientRect().width);
  const span = (count) => widths.slice(0, count).reduce((sum, w) => sum + w, 0) + gap * Math.max(0, count - 1);
  if (span(chips.length) <= room) return;
  const more = buildTagChip("+0");
  more.classList.add("tag-more");
  box.appendChild(more);
  const label = more.querySelector(".tag-chip-label");
  let shown = chips.length - 1;
  for (; shown >= 0; shown -= 1) {
    label.textContent = `+${chips.length - shown}`;
    const used = span(shown) + (shown ? gap : 0) + more.getBoundingClientRect().width;
    if (used <= room) break;
  }
  chips.forEach((chip, i) => { if (i >= shown) chip.style.display = "none"; });
  if (shown < 0) more.style.display = "none";
  // Hovering the box names every tag.
  box.title = chips.map((chip) => chip.textContent.trim()).join(", ");
}

// ---- Library rows ----------------------------------------------------------
// A recording, not a run: no status dot and no action. Line 1 is the title
// and "New" while the owner has not opened it; line 2 is what a library is
// scanned by — date, duration, who speaks — plus one note when the recording
// is not simply there (still processing, incomplete, archived, a rerun that
// failed), then tags. The row carries no task id: task-list lookups key off
// data-task-id.

const ROW_SPEAKERS_SHOWN = 3;

function recordingRowSpeakers(names) {
  const list = Array.isArray(names) ? names.filter(Boolean) : [];
  if (!list.length) return "";
  const shown = list.slice(0, ROW_SPEAKERS_SHOWN).join(", ");
  const more = list.length - ROW_SPEAKERS_SHOWN;
  return more > 0 ? `${shown} ${t("library.more_speakers", { n: more })}` : shown;
}

// Archived first: an archived recording has lost its media whatever state its
// last run left it in.
function recordingRowNote(recording) {
  if (recording.archived_at) return t("library.state_archived");
  if (recording.state === "processing") return t("library.state_processing");
  // A failed rerun is parked: the recording shows its previous version again
  // while the run waits in Processing for Retry (vts-6ybt). The server says so
  // from the run's own markers.
  if (recording.newest_run?.parked) return t("library.state_rerun_failed");
  if (recording.state === "incomplete") return t("library.state_incomplete");
  return "";
}

// Line 2 as two parts: the lead (date, duration, speakers) may be cut with an
// ellipsis on a narrow screen, the note (processing / incomplete / archived)
// never is — it is what says the recording is not simply there.
function recordingRowMeta(recording) {
  const parts = [];
  const when = recording.recorded_at || recording.listed_at;
  const date = when ? formatLocaleDate(when) : "";
  if (date) parts.push(date);
  if (typeof recording.duration_sec === "number" && recording.duration_sec > 0) {
    parts.push(formatDuration(recording.duration_sec));
  }
  const speakers = recordingRowSpeakers(recording.speaker_names);
  if (speakers) parts.push(speakers);
  return { lead: parts.join(" · "), note: recordingRowNote(recording) };
}

// Fill the meta element: its text is "lead · note" (the separator belongs to
// the note's span, so a row without a note has none).
function paintRecordingRowMeta(metaEl, recording) {
  const { lead, note } = recordingRowMeta(recording);
  const leadEl = document.createElement("span");
  leadEl.className = "list-row-meta-lead";
  leadEl.textContent = lead;
  const parts = [leadEl];
  if (note) {
    const noteEl = document.createElement("span");
    noteEl.className = "list-row-meta-note";
    noteEl.textContent = lead ? ` · ${note}` : note;
    parts.push(noteEl);
  }
  metaEl.replaceChildren(...parts);
}

// Also the live repaint of a shown row and the repaint after a locale switch:
// everything is set, nothing appended.
function paintRecordingRow(root, recording) {
  root._recording = recording;
  root.dataset.recordingId = String(recording.id || "");
  if (recording.source_task_id) root.dataset.sourceTaskId = String(recording.source_task_id);
  else delete root.dataset.sourceTaskId;
  // The newest run may be another: a rerun in Processing, or a failed one
  // parked. Its events find the row by it (findLibraryCardForTask).
  if (recording.newest_run && recording.newest_run.id) root.dataset.newestRunId = String(recording.newest_run.id);
  else delete root.dataset.newestRunId;
  const link = root.querySelector(".list-row-link");
  root.querySelector(".list-row-title").textContent = displayNameFor(recording.title, recording.source_url);
  link.href = recordingPageHref(recording.id, { from: "library" });
  // Seen on the server ends the local mark, so a recording that becomes new
  // again (a finished reprocessing) shows it again.
  if (recording.seen_at) root._seenLocally = false;
  root.querySelector(".list-row-new").hidden = Boolean(recording.seen_at) || Boolean(root._seenLocally);
  paintRecordingRowMeta(root.querySelector(".list-row-meta"), recording);
  scheduleTagRefit(root);
  renderTaskTags(root);
}

// Opening the page is what marks a recording seen (the page tells the
// server). The row follows at once rather than at the next load — except for
// an admin acting as the user, which does not count as the owner opening it,
// and a recording still processing or whose newest run is in Processing (a
// failed one waiting for Retry included), which the page does not mark.
function noteRecordingRowOpened(root) {
  const recording = root._recording;
  if (!recording || state.actingAs || recording.state === "processing") return;
  const newest = recording.newest_run;
  if (newest && statusPred.inProcessing(String(newest.status || ""))) return;
  root._seenLocally = true;
  root.querySelector(".list-row-new").hidden = true;
}

function renderRecordingRow(recording) {
  const node = recordingRowTemplate.content.cloneNode(true);
  const root = node.querySelector(".list-row");
  applyI18n(root);
  const link = root.querySelector(".list-row-link");
  link.addEventListener("click", () => noteRecordingRowOpened(root));
  // A middle click opens the link in a new tab too, but fires no `click`
  // (a right click also fires auxclick and opens nothing).
  link.addEventListener("auxclick", (event) => {
    if (event.button === 1) noteRecordingRowOpened(root);
  });
  paintRecordingRow(root, recording);
  return root;
}

// Library rows compose line 2 from translated words; repaint them in place.
onPageI18n(() => {
  document.querySelectorAll(".recording-row").forEach((row) => {
    if (row._recording) paintRecordingRow(row, row._recording);
  });
});
