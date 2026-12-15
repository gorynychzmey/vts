// record/runs.js — "About processing" on the recording page (spec decision
// 16): the history of the recording's runs, newest first, then the log.
// ES module. It uses the classic scripts' globals (api, apiErrorText, t,
// applyI18n, setTaskStatusAppearance, renderRunAbout, runWorkSeconds,
// formatDuration, localizeLogText, ensurePromptsCache), which all exist by
// the time a module runs.
//
// Each run is a <details> whose summary says when it ran, how it ended and
// how long the pipeline worked on it; its body is the run's About block (a
// clone of #run-about-template). The newest is open the first time; after
// that the reader's choice per run is kept across re-renders. Every run
// writes the recording's one log, so the log is shown once, after the runs,
// read through the newest run.

// A running run's work time counts on, once a second.
const TICK_MS = 1000;

// The prompt list is read once per page for the names, whatever it holds.
let promptsAsked = false;

// The panel's own state, kept on the element across renders.
function panelState(panelEl) {
  if (!panelEl._runs) {
    const list = document.createElement("div");
    list.className = "record-runs";
    const logSection = document.createElement("section");
    logSection.className = "record-run-log";
    const heading = document.createElement("h3");
    heading.className = "about-section-title";
    heading.setAttribute("data-i18n", "record.log_heading");
    heading.textContent = t("record.log_heading");
    const pre = document.createElement("pre");
    pre.className = "record-pre record-log";
    logSection.append(heading, pre);
    panelEl.replaceChildren(list, logSection);
    panelEl._runs = {
      list, logSection, pre,
      // task id -> open, as the reader left it
      open: new Map(),
      // task id -> its <details>, reused so a re-render keeps it in place
      nodes: new Map(),
      logGeneration: 0,
      logKey: null,
      timer: null,
    };
  }
  return panelEl._runs;
}

function writeTime(details, task) {
  const work = runWorkSeconds(task);
  const text = work === null ? "" : formatDuration(work);
  const summaryTime = details.querySelector(".record-run-time");
  if (summaryTime && summaryTime.textContent !== text) summaryTime.textContent = text;
  const aboutTime = details.querySelector(".about-total-time");
  if (aboutTime && aboutTime.textContent !== text) aboutTime.textContent = text;
}

// A run whose work time counts on: the run is running and a step of it is.
// A paused, canceled or re-queued run can keep a step "running" that nobody
// works on (runWorkSeconds gates the same way).
function hasRunningStep(task) {
  if (String(task.status || "") !== "running") return false;
  return (task.steps || []).some((step) => step.status === "running" && !step.finished_at && step.started_at);
}

function makeRun(task, st) {
  const details = document.createElement("details");
  details.className = "record-run";
  details.dataset.taskId = String(task.id);
  const summary = document.createElement("summary");
  summary.className = "record-run-summary";
  const heading = document.createElement("span");
  heading.className = "record-run-heading";
  const status = document.createElement("span");
  const time = document.createElement("span");
  time.className = "record-run-time mono";
  summary.append(heading, status, time);
  // setTaskStatusAppearance owns the chip's class list.
  details._status = status;
  const body = document.createElement("div");
  body.className = "record-run-body";
  details.append(summary, body);
  // The reader's choice, whichever way it was made.
  details.addEventListener("toggle", () => st.open.set(details.dataset.taskId, details.open));
  return details;
}

function fillRun(details, task) {
  details._task = task;
  const created = task.created_at ? new Date(task.created_at).toLocaleString() : "";
  const heading = t("record.run_heading", { date: created });
  const headingEl = details.querySelector(".record-run-heading");
  if (headingEl.textContent !== heading) headingEl.textContent = heading;
  setTaskStatusAppearance(details._status, String(task.status || ""), task.queue_position, task.queue);
  // The About block is cloned once per run and filled again in place on
  // every re-read: renderRunAbout writes only the cells that changed, so a
  // reader's selection survives a live update (vts-4k1e).
  let about = details.querySelector(".record-run-body > .run-about");
  if (!about) {
    about = document.getElementById("run-about-template")?.content.firstElementChild?.cloneNode(true);
    if (about) {
      applyI18n(about);
      details.querySelector(".record-run-body").replaceChildren(about);
    }
  }
  if (about) renderRunAbout(task, about);
  writeTime(details, task);
}

async function loadLog(st, taskId) {
  const mine = ++st.logGeneration;
  let key;
  let text;
  try {
    const body = await api(`/api/tasks/${encodeURIComponent(taskId)}/log`);
    text = localizeLogText(typeof body === "string" ? body : String(body ?? ""));
    key = `text\u0000${text}`;
  } catch (err) {
    text = apiErrorText(err);
    key = `error\u0000${text}`;
  }
  if (mine !== st.logGeneration) return;
  // An unchanged log is left alone: the reader keeps their scroll and
  // selection.
  if (key === st.logKey) return;
  st.logKey = key;
  st.pre.classList.toggle("record-panel-error", key.startsWith("error"));
  st.pre.textContent = text;
}

// Keep the running runs' work time counting while the panel is on the page;
// stop when none runs.
function syncTicker(panelEl, st, runs) {
  const running = runs.some(hasRunningStep);
  if (!running) {
    clearInterval(st.timer);
    st.timer = null;
    return;
  }
  if (st.timer) return;
  st.timer = setInterval(() => {
    if (!panelEl.isConnected) {
      clearInterval(st.timer);
      st.timer = null;
      return;
    }
    for (const details of st.list.querySelectorAll("details.record-run")) {
      if (details._task && hasRunningStep(details._task)) writeTime(details, details._task);
    }
  }, TICK_MS);
}

// Render ctx.runs into `panelEl`. Called again on every re-read and locale
// switch; runs are matched by task id, so the reader's open/closed choice
// and the panel's scroll stay.
export function renderRuns(ctx, panelEl) {
  const st = panelState(panelEl);
  const runs = Array.isArray(ctx.runs) ? ctx.runs : [];
  const wanted = new Set(runs.map((task) => String(task.id)));
  for (const [id, node] of st.nodes) {
    if (wanted.has(id)) continue;
    node.remove();
    st.nodes.delete(id);
  }
  let prev = null;
  runs.forEach((task, index) => {
    const id = String(task.id);
    let details = st.nodes.get(id);
    if (!details) {
      details = makeRun(task, st);
      st.nodes.set(id, details);
      // The newest run opens the first time it is shown; the others wait to
      // be asked.
      if (!st.open.has(id)) st.open.set(id, index === 0);
      details.open = st.open.get(id);
    }
    fillRun(details, task);
    const next = prev ? prev.nextElementSibling : st.list.firstElementChild;
    if (next !== details) st.list.insertBefore(details, next);
    prev = details;
  });
  st.logSection.hidden = runs.length === 0;
  syncTicker(panelEl, st, runs);
  if (runs.length) void loadLog(st, runs[0].id);
  // A running run names prompts the user picked but has no results for yet:
  // their names come from the prompt list, read once.
  if (!promptsCache.length && !promptsAsked) {
    promptsAsked = true;
    void ensurePromptsCache().then(() => {
      if (!promptsCache.length) return;
      for (const details of st.list.querySelectorAll("details.record-run")) {
        if (details._task) fillRun(details, details._task);
      }
    });
  }
}
