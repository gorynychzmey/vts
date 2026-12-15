// task-actions.js — pause, resume, archive, delete, download, restart summary.
// Classic script: shares the global scope with the files index.html loads before it.

function apiBatchPost(url, body, method = "POST") {
  return api(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// After pause or resume, repaint the one row in place when it is on screen:
// loadTasks() rebuilds the list from its first page, which threw away the
// pages below it and the row the user had just acted on.
async function refreshAfterAction(taskId) {
  if (findTaskEl(taskId)) {
    await refreshTaskInPlace(taskId);
    return;
  }
  await loadTasks();
}

async function pauseTask(taskId) {
  await apiBatchPost("/api/tasks/pause", { task_ids: [taskId] });
  await refreshAfterAction(taskId);
}

async function resumeTask(taskId) {
  // awaiting_input is resumable without the dialog (can_resume stays true —
  // blocking would only add clicks for a user who wants to bind nothing), but
  // it carries a consequence: any voice never resolved stays anonymous. That
  // must be confirmed here, not just inside the dialog's own save&continue.
  const taskEl = findTaskEl(taskId);
  const status = taskEl && taskEl._runtime ? taskEl._runtime.baseStatus : "";
  if (status === "awaiting_input" && !window.confirm(t("confirm.resume_awaiting_input"))) {
    return;
  }
  await apiBatchPost("/api/tasks/resume", { task_ids: [taskId] });
  await refreshAfterAction(taskId);
}

// The by-id half of every menu action lives in a *Confirmed() function: ask,
// call the API, report the outcome — and nothing else. The card aftermath
// (drop or repaint the card, rebuild the list) stays in the wrappers below, so
// a view without a task list (the recording page) shares the action itself.

// Confirm and send the delete. {confirmed, deleted}: deleted is true only on an
// answer of "deleted".
//
// A task is one run of a recording (vts-6ybt): DELETE /api/tasks forgets that
// run and keeps the recording. The Delete on a card and on the recording page
// means "delete everything", so a task with a recording goes through the
// recording's own delete, which takes every run with it. Only a legacy task
// without a recording is deleted as a task. The task endpoint answers 200 with
// "not_found" for an id it did not delete; the recording endpoint answers 404,
// read the same way — nothing was deleted, so nothing may be dropped.
async function confirmAndDeleteTask(taskId, recordingId = "") {
  if (!window.confirm(t("confirm.delete"))) {
    return { confirmed: false, deleted: false };
  }
  if (recordingId) {
    try {
      const outcome = await api(`/api/recordings/${encodeURIComponent(recordingId)}`, {
        method: "DELETE",
      });
      return { confirmed: true, deleted: outcome?.status === "deleted" };
    } catch (err) {
      if (apiStatus(err) === 404) return { confirmed: true, deleted: false };
      throw err;
    }
  }
  const outcome = await apiBatchPost("/api/tasks", { task_ids: [taskId] }, "DELETE");
  return { confirmed: true, deleted: outcome?.results?.[String(taskId)] === "deleted" };
}

async function deleteTaskConfirmed(taskId, recordingId = "") {
  return (await confirmAndDeleteTask(taskId, recordingId)).deleted;
}

function dropOtherRunCards(taskId, recordingId) {
  if (!taskList) return;
  taskList.querySelectorAll(".task").forEach((el) => {
    const rt = el._runtime;
    if (el.dataset.taskId !== String(taskId) && rt && rt.recordingId === String(recordingId)) {
      el.remove();
    }
  });
}

async function removeTask(taskId, recordingId = "") {
  const { confirmed, deleted } = await confirmAndDeleteTask(taskId, recordingId);
  if (!confirmed) {
    return;
  }
  // The library shows the same recording under its own card, which carries no
  // data-task-id on purpose (see renderLibraryList), so findTaskEl below never
  // reaches it: deleting from the library left the card standing until a manual
  // refresh (reported 2026-10-11). Dropped only on an answer of "deleted" — the
  // endpoint answers 200 with "not_found" for an id it did not delete, and a
  // card removed on that would be a lie about the user's data.
  if (deleted) {
    dropLibraryCardForTask(taskId);
    // A recording's delete takes EVERY run of it (vts-6ybt): the other runs'
    // cards on screen describe rows that are gone, and the Library card is
    // found by the recording — its source_task_id may be another run, or none.
    if (recordingId) {
      dropLibraryCardForTask(recordingId);
      dropOtherRunCards(taskId, recordingId);
    }
  }
  // Drop the one card instead of loadTasks(). loadTasks() is loadFirstPage(),
  // which blanks the list and re-fetches ONE page: a user standing in the
  // second twenty lost every card below the first page, including the
  // neighbourhood of the row they had just acted on (measured: 20 cards gone
  // for one deletion).
  const taskEl = findTaskEl(taskId);
  if (!taskEl) {
    // Not on screen — nothing to preserve, and the list may genuinely need
    // rebuilding (e.g. the card was filtered out).
    await loadTasks();
    return;
  }
  // The same path a row takes when its run leaves Processing (dropTaskRow).
  //
  // When it was the last row on screen: updateHeadTail() would now read an
  // empty list and null the cursor, and a null tail is what BOTH
  // #task-load-more (hidden) and loadNextPage() (returns at once) read as
  // "there is no next page" — so every row below would be unreachable until
  // something unrelated rebuilt the list. The reachable way in is a page fetch
  // that already failed, after which this is the only row left. The full path
  // costs one request on a screen that has nothing to preserve anyway, and it
  // restores the empty-state line that renderTasks() ends on.
  //
  // Otherwise the cursors are derived from the first and last row in the DOM,
  // so they must be recomputed: deleting the tail would otherwise leave paging
  // asking for rows after a task that no longer exists.
  await dropTaskRow(taskEl);
}

function buildMediaFilename(taskId, sourceTitle, serverFilename) {
  const ext = serverFilename ? serverFilename.replace(/^.*(\.[^.]+)$/, "$1") : "";
  const base = sourceTitle && sourceTitle.trim()
    ? sourceTitle.trim().replace(/[\\/:*?"<>|]/g, "_").replace(/\s+/g, " ").slice(0, 200)
    : String(taskId || "media").replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 36) || "media";
  return base + ext;
}

// Download the media behind `path` (an API path) under a name built from the
// title, or from `fallbackId` when there is none.
async function downloadMediaFrom(path, fallbackId, sourceTitle, btn) {
  if (btn) btn.classList.add("loading");
  try {
    const headers = { "X-Forwarded-User": state.authUser };
    const resp = await fetch(buildPath(path), { headers });
    if (!resp.ok) {
      return;
    }
    const disposition = resp.headers.get("Content-Disposition") || "";
    const match = disposition.match(/filename\*?=['"]?(?:UTF-8'')?([^'";]+)['"]?/i);
    const serverFilename = match ? decodeURIComponent(match[1]) : "";
    const filename = buildMediaFilename(fallbackId, sourceTitle, serverFilename);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
  } finally {
    if (btn) btn.classList.remove("loading");
  }
}

async function downloadMedia(taskId, sourceTitle, btn) {
  await downloadMediaFrom(`/api/tasks/${encodeURIComponent(taskId)}/media`, taskId, sourceTitle, btn);
}

// True once the user confirmed and the archive call went through (it throws
// on an error answer).
async function archiveTaskConfirmed(taskId) {
  if (!window.confirm(t("confirm.archive"))) {
    return false;
  }
  await apiBatchPost("/api/tasks/archive", { task_ids: [taskId] });
  return true;
}

async function archiveTask(taskId) {
  if (!(await archiveTaskConfirmed(taskId))) {
    return;
  }
  // An archived task STAYS in the list — there is no default status filter, so
  // the row keeps its position and only its status changes. Rebuilding the
  // whole list to repaint one badge is what threw away the pages below the
  // first; refreshing the single card leaves the user where they were.
  if (findTaskEl(taskId)) {
    await refreshTaskInPlace(taskId);
    return;
  }
  await loadTasks();
}

// The server's answer ({status}), or null when the user declined.
async function restartSummaryConfirmed(taskId, mode = "full") {
  const confirmKey = mode === "final_only" ? "confirm.restart_summary_final" : "confirm.restart_summary";
  if (!window.confirm(t(confirmKey))) {
    return null;
  }
  const result = await apiBatchPost(
    "/api/tasks/" + encodeURIComponent(taskId) + "/restart_summary", { mode });
  return result && typeof result === "object" ? result : { status: "" };
}

async function restartSummary(taskId, mode = "full") {
  const result = await restartSummaryConfirmed(taskId, mode);
  if (result === null) {
    return;
  }
  // A task the worker still holds answers "restarting", not "queued": the
  // reset is deferred until the worker lets go, which takes a second or two.
  // loadTasks() would re-render the card with the status it still has
  // (running / waiting), so the click would look like it did nothing. Paint
  // the pending state on the status line instead; the SSE task_status event
  // overwrites it with `queued` as soon as the worker gets there (vts-gouq).
  if (result && result.status === "restarting") {
    const statusEl = findTaskEl(taskId)?.querySelector(".task-status");
    if (statusEl) {
      statusEl.textContent = t("status.restarting");
    }
    return;
  }
  await loadTasks();
}

function findTaskEl(taskId) {
  // Scoped to the TASK list. Searching the whole document made the Library
  // shadow it: a recording card is built by renderTaskCard and carries its
  // source task's id, so once the Library had loaded, appendTaskCard's dedupe
  // guard saw every task as "already rendered" and added none — the task list
  // stayed empty while the count said 97.
  return taskList ? taskList.querySelector(`[data-task-id="${taskId}"]`) : null;
}

// Resync after the SSE stream dropped and came back, WITHOUT rebuilding the
// list. While the stream was down we missed events, so what is on screen may
// be stale — but loadFirstPage() fixes that by destroying the view: it does
// `taskList.innerHTML = ""`, so every expanded card collapses, its open tab is
// lost, and pages scrolled in via infinite scroll are dropped back to the
// first page. On a flaky connection that fired every couple of seconds
// (vts-9zs).
//
// Instead, refresh the cards that are actually on screen in place — the same
// approach refreshTaskInPlace() already uses for a single task — and pull in
// anything created while we were disconnected via the existing loadNewer()
// path, which prepends rather than rebuilds.
//
// Views that registered with onEventsResync() re-read their own state first.
// A recording page has no task list, so it stops there.
async function resyncAfterReconnect() {
  // Each on its own: one failing (sync or async) must not stop the others.
  eventsResyncHandlers.forEach((handler) => {
    void Promise.resolve()
      .then(() => handler())
      .catch((err) => console.warn("resync handler failed", err));
  });
  if (recordPageId()) return;
  // The task list's rows only: the Library's cards are `.task` too.
  const cards = Array.from(taskList.querySelectorAll(".task"));
  if (!cards.length) {
    // Nothing on screen to preserve, so the cheap path is also the correct
    // one (first load, or the list genuinely empty).
    await loadFirstPage();
    return;
  }
  // Re-read the first page and patch the matching cards in place. Deliberately
  // NOT refreshTaskInPlace() per card: that helper blanks runtime.awaitingStep
  // when the response omits the field, which is safe for the one task it was
  // written for but would silently disable controls (the resolve-voices
  // button) across the whole list if any response came back partial. Patching
  // from the list keeps the cards' DOM — and their expanded state — intact.
  let fresh;
  const pageSize = state.taskPaging.pageSize;
  try {
    // The list's own filters and view: a run that is no longer in Processing
    // must not come back as a row.
    const params = appendFilterParams(new URLSearchParams({ limit: String(pageSize) }));
    fresh = await api(`/api/tasks?${params.toString()}`);
  } catch {
    return; // still offline; the next reconnect will try again
  }
  if (!Array.isArray(fresh)) return;
  fresh.forEach((task) => {
    if (!task || !task.id) return;
    const el = findTaskEl(task.id);
    if (!el || !el._runtime) return;
    patchTaskStatus(
      task.id,
      task.status,
      task.error || "",
      task.failure_code || "",
      task.queue,
      typeof task.awaiting_step === "string" ? task.awaiting_step : undefined,
    );
  });
  // A row the fresh page should hold and does not left Processing while the
  // stream was down (it completed, or was cancelled). The fresh page covers
  // everything from its last row up — or the whole list when it is not full.
  const freshIds = new Set(fresh.map((task) => String(task && task.id)));
  const last = fresh[fresh.length - 1];
  const covers = (el) => fresh.length < pageSize
    || !isNewerThan(last.created_at, last.id, cursorOf(el));
  const gone = cards.filter((el) => !freshIds.has(el.dataset.taskId) && covers(el));
  for (const el of gone) await dropTaskRow(el);
  // Anything on the fresh page we don't have a row for entered Processing
  // while the stream was down; put it in its place rather than rebuilding.
  const known = new Set(cards.map((el) => el.dataset.taskId));
  fresh
    .filter((task) => task && task.id && !known.has(String(task.id)))
    .forEach((task) => insertTaskRowInOrder(task));
  updateHeadTail();
  void refreshQueuePositions();
}

