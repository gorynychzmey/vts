// task-actions.js — pause and resume (the rows' actions), media download by id, findTaskEl, the resync after a reconnect.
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

// `refresh` repaints what showed the run, whatever the answer: by default its
// row in the list; the recording page passes its own re-read.
async function resumeTask(taskId, { refresh = () => refreshAfterAction(taskId) } = {}) {
  // awaiting_input is resumable without the dialog (can_resume stays true —
  // blocking would only add clicks for a user who wants to bind nothing), but
  // it carries a consequence: any voice never resolved stays anonymous. That
  // must be confirmed here, not just inside the dialog's own save&continue.
  const taskEl = findTaskEl(taskId);
  const status = taskEl && taskEl._runtime ? taskEl._runtime.baseStatus : "";
  if (status === "awaiting_input" && !window.confirm(t("confirm.resume_awaiting_input"))) {
    return;
  }
  let failure;
  try {
    const answer = await apiBatchPost("/api/tasks/resume", { task_ids: [taskId] });
    failure = resumeFailureText(answer?.results?.[String(taskId)]);
  } catch (err) {
    failure = apiErrorText(err);
  }
  if (failure) showToast(t("resume.failed", { reason: failure }));
  await refresh();
}

// Why a run was not resumed, from its result in a 200 answer; "" when it was
// (or when the answer names no result for it).
function resumeFailureText(result) {
  const outcome = String(result || "queued");
  if (outcome === "queued") return "";
  if (outcome === "not_found") return t("resume.gone");
  if (outcome === "error") return reprocessRefusalText("apply_failed");
  const reason = outcome.replace(/^cannot_resume:/, "");
  // A refusal's code, or the status that cannot be resumed.
  const text = reprocessRefusalText(reason);
  return text === reason ? t("resume.now", { status: statusText(reason) }) : text;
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

function findTaskEl(taskId) {
  // Scoped to the TASK list. Searching the whole document let the Library
  // shadow it: a library entry once carried its source task's id, so once the
  // Library had loaded, appendTaskCard's dedupe guard saw every task as
  // "already rendered" and added none — the task list stayed empty while the
  // count said 97.
  return taskList ? taskList.querySelector(`[data-task-id="${taskId}"]`) : null;
}

// Resync after the SSE stream dropped and came back, WITHOUT rebuilding the
// list. While the stream was down we missed events, so what is on screen may
// be stale — but loadFirstPage() fixes that by destroying the view: it does
// `taskList.innerHTML = ""`, so pages scrolled in via infinite scroll are
// dropped back to the first page and the reader loses their place. On a flaky connection that fired every couple of seconds
// (vts-9zs).
//
// Instead, refresh the rows that are actually on screen in place — the same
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
  // The Processing list's rows only (taskList), not the Library's.
  const cards = Array.from(taskList.querySelectorAll(".task"));
  if (!cards.length) {
    // Nothing on screen to preserve, so the cheap path is also the correct
    // one (first load, or the list genuinely empty).
    await loadFirstPage();
    return;
  }
  // Re-read the first page and patch the matching rows in place. Deliberately
  // NOT refreshTaskInPlace() per row: that helper blanks runtime.awaitingStep
  // when the response omits the field, which is safe for the one task it was
  // written for but would silently disable controls (the resolve-voices
  // action) across the whole list if any response came back partial. Patching
  // from the list keeps the rows' DOM intact.
  let fresh;
  const { pageSize, epoch } = state.taskPaging;
  const revisions = new Map(cards.map((el) => [el, statusRevision(el._runtime)]));
  try {
    // The list's own filters and view: a run that is no longer in Processing
    // must not come back as a row.
    const params = appendFilterParams(new URLSearchParams({ limit: String(pageSize) }));
    fresh = await api(`/api/tasks?${params.toString()}`);
  } catch {
    return; // still offline; the next reconnect will try again
  }
  if (!Array.isArray(fresh)) return;
  // The list was loaded anew meanwhile (another filter, another user): the
  // answer describes one that is no longer on screen.
  if (epoch !== state.taskPaging.epoch) return;
  let exhausted = fresh.length < pageSize;
  // More new runs than one page: read on down to the top row, or the ones in
  // between would be missing from the list (vts-li5u). `met`: it was reached.
  let met;
  const top = cursorOf(cards[0]);
  for (;;) {
    const lowest = fresh[fresh.length - 1];
    met = exhausted || !isNewerThan(lowest.created_at, lowest.id, top);
    if (met) break;
    let page;
    try {
      const params = appendFilterParams(new URLSearchParams({
        limit: String(pageSize), order: "desc", before_ts: lowest.created_at, before_id: lowest.id,
      }));
      page = await api(`/api/tasks?${params.toString()}`);
    } catch {
      break;
    }
    if (epoch !== state.taskPaging.epoch) return;
    if (!Array.isArray(page)) break;
    fresh = fresh.concat(page);
    exhausted = page.length < pageSize;
  }
  // An event since the request is newer than this answer.
  const unmoved = (el) => statusRevision(el._runtime) === revisions.get(el);
  fresh.forEach((task) => {
    if (!task || !task.id) return;
    const el = findTaskEl(task.id);
    if (!el || !el._runtime || !unmoved(el)) return;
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
  // stream was down (it completed, or was cancelled). The fresh answer covers
  // everything from its last row up — or the whole list when it is not full.
  const freshIds = new Set(fresh.map((task) => String(task && task.id)));
  const last = fresh[fresh.length - 1];
  const covers = (el) => exhausted
    || !isNewerThan(last.created_at, last.id, cursorOf(el));
  const gone = cards.filter((el) => !freshIds.has(el.dataset.taskId) && covers(el) && unmoved(el));
  for (const el of gone) await dropTaskRow(el);
  // Dropping the last row loaded the list anew.
  if (epoch !== state.taskPaging.epoch) return;
  // Anything on the fresh page we don't have a row for entered Processing
  // while the stream was down; put it in its place rather than rebuilding.
  const known = new Set(cards.map((el) => el.dataset.taskId));
  const entered = fresh.filter((task) => task && task.id && !known.has(String(task.id)));
  if (met) {
    entered.forEach((task) => insertTaskRowInOrder(task));
    updateHeadTail();
  } else {
    // The runs below these could not be read: the banner's load brings them
    // all, from the top row up.
    entered.filter((task) => !findTaskEl(task.id)).forEach((task) => announceRun(task));
    showNewTasksBanner();
  }
  void refreshQueuePositions();
}

