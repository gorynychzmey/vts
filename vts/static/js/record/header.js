// record/header.js — the recording page's header: title, meta line, the way
// back to the list and "Close tab".
// ES module. It uses the classic scripts' globals (t, statusText,
// setTaskStatusAppearance, displayNameFor, formatDuration, buildTagChip).

// Which list the page was opened from: the link says so (?from=library),
// the task list otherwise.
function backView() {
  return new URLSearchParams(window.location.search).get("from") === "library" ? "library" : "tasks";
}

// Tell the list which view to open with. library.js reads this key when it
// loads; a storage that refuses the write just leaves the list on Tasks.
function rememberListView() {
  try {
    localStorage.setItem("vts.mainView", backView());
  } catch {
    // Private mode or blocked storage.
  }
}

// Go to the list in this tab, on the view the page was opened from.
export function goBack() {
  rememberListView();
  window.location.assign("/");
}

// Close the tab; a tab the script may not close (opened by typing its URL)
// goes back to the list instead. The browser returns to the opener on its
// own when it can; focusing it first helps where it does not.
export function closeTab() {
  try {
    window.opener?.focus();
  } catch {
    // An opener on another origin, or one already gone.
  }
  window.close();
  setTimeout(() => {
    if (!window.closed) goBack();
  }, 150);
}

// Wire the back link and the Close button once; renderHeader() may run again.
export function initHeaderControls() {
  const back = document.getElementById("record-back");
  const label = back?.querySelector("[data-i18n]");
  if (label) {
    const key = backView() === "library" ? "record.back_library" : "record.back_processing";
    label.setAttribute("data-i18n", key);
    label.textContent = t(key);
  }
  // A plain link to "/": the click only stores the view first, so a middle
  // click or "open in new tab" still works as a link does.
  back?.addEventListener("click", rememberListView);
  document.getElementById("record-close")?.addEventListener("click", closeTab);
}

// The status the meta line shows: the task's own status while there is a
// task; a detached recording says whether it ended complete.
function statusChip(ctx) {
  const chip = document.createElement("span");
  if (ctx.task && ctx.task.status) {
    // The cards' own helper: it also words a queued or waiting task's place.
    const position = Number.isFinite(ctx.task.queue_position) ? ctx.task.queue_position : null;
    setTaskStatusAppearance(chip, String(ctx.task.status), position, ctx.task.queue || null);
    chip.classList.add("record-status");
    return chip;
  }
  chip.className = "task-status record-status";
  const life = String(ctx.recording.state || "");
  if (life === "complete") {
    chip.classList.add("status-completed");
    chip.textContent = statusText("completed");
  } else if (life === "incomplete") {
    chip.textContent = t("library.state_incomplete");
  } else {
    chip.textContent = t("library.state_processing");
  }
  return chip;
}

export function recordingName(recording) {
  return displayNameFor(recording.title, recording.source_url);
}

// Title, meta line, the archived note and the tab title, from
// ctx = {recording, task, speakers, deleted}.
export function renderHeader(ctx) {
  const { recording } = ctx;
  const name = recordingName(recording);
  document.title = name || t("app.name");
  const title = document.getElementById("record-title");
  if (title) title.textContent = name;

  const meta = document.getElementById("record-meta");
  if (!meta) return;
  const parts = [statusChip(ctx)];
  if (typeof recording.duration_sec === "number" && recording.duration_sec > 0) {
    const duration = document.createElement("span");
    duration.className = "record-duration mono";
    duration.textContent = formatDuration(recording.duration_sec);
    parts.push(duration);
  }
  // How many people speak: the diarized voices that are not noise. Neither
  // without diarization nor before the speakers are known.
  const speakers = document.createElement("span");
  speakers.className = "record-speakers";
  const view = ctx.speakers;
  const people = view && view.diarized ? view.speakers.filter((s) => !s.is_noise).length : 0;
  speakers.hidden = people === 0;
  if (people) speakers.textContent = t("record.speakers_count", { n: people });
  parts.push(speakers);
  (Array.isArray(recording.tags) ? recording.tags : [])
    .filter((tag) => tag && typeof tag.name === "string")
    .forEach((tag) => parts.push(buildTagChip(tag.name)));
  meta.replaceChildren(...parts);
  // An archived recording says what archiving left (vts-6ybt); a deleted one
  // says it was deleted instead.
  const archived = document.getElementById("record-archived");
  if (archived) archived.hidden = !recording.archived_at || Boolean(ctx.deleted);
}
