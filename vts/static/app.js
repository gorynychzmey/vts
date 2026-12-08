// Inline meta-line icons. `title` (not aria-label) so the meaning is reachable
// on hover for a sighted user, and an <svg role="img"> with a <title> child is
// what a screen reader announces — the count beside it is a bare number, so the
// icon has to carry the noun. 2px stroke on no fill, matching every other icon
// in this UI after the prototype pass.
const ICON_FILES_INLINE =
  '<svg class="stat-icon" viewBox="0 0 24 24" role="img" aria-label="files">' +
  '<title>files</title>' +
  '<path d="M8 3h7l4 4v10a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/>' +
  '<path d="M15 3v4h4"/><path d="M5 7v12a2 2 0 0 0 2 2h9"/></svg>';
const ICON_SPEAKERS_INLINE =
  '<svg class="stat-icon" viewBox="0 0 24 24" role="img" aria-label="speakers">' +
  '<title>speakers</title>' +
  '<circle cx="9" cy="8" r="3"/><path d="M3.5 19a5.5 5.5 0 0 1 11 0"/>' +
  '<circle cx="17" cy="8.5" r="2.5"/><path d="M16 13.5a4.5 4.5 0 0 1 4.5 4.5"/></svg>';

const ICON_EDIT = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.58z"/></svg>';
const ICON_DELETE = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/></svg>';
const ICON_DUPLICATE = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
// Two arrows converging into one — "merge these people into one person".
const ICON_MERGE = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 3v4a5 5 0 0 0 5 5h6M6 21v-4a5 5 0 0 1 5-5h6"/><path d="M14 9l3 3-3 3"/></svg>';
// Arrow leaving a box — "move this fragment somewhere else".
const ICON_MOVE = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><path d="M10 4H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5"/><path d="M14 4h6v6"/><path d="M20 4l-8 8"/></svg>';
const taskList = document.getElementById("task-list");
const taskTemplate = document.getElementById("task-template");
const form = document.getElementById("task-form");
function getSourceType() {
  const checked = document.querySelector('input[name="source-type"]:checked');
  return checked ? checked.value : "url";
}
const authUserLabel = document.getElementById("auth-user");
const adminControls = document.getElementById("admin-controls");
const adminSelect = document.getElementById("admin-user-select");
const adminApplyBtn = document.getElementById("admin-apply-btn");
const adminResetBtn = document.getElementById("admin-reset-btn");
const appVersionLabel = document.getElementById("app-version");
const refreshBtn = document.getElementById("refresh-btn");
const promptSelect = document.getElementById("prompt-select");

// Task-list filter state (vts-rhx). Hoisted next to the other early module
// state because loadFirstPage() reads it during bootstrap; a `const` declared
// down with the filter code would be in its temporal dead zone by then.
const FILTERS_STORAGE_KEY = "vts.taskFilters";

const filterInputs = {
  q: document.getElementById("filter-q"),
  type: document.getElementById("filter-type"),
  from: document.getElementById("filter-from"),
  to: document.getElementById("filter-to"),
};

// Tag filters (vts-qwcj), one per list. `field` is the tag field built with the
// tag code further down (createTagField needs its constants); the state lives
// up here because currentFilters() runs from bootstrap on.
const tagFilters = {
  tasks: { field: null, match: "all" },
  library: { field: null, match: "all" },
};

// Delivery state (vts-j2kh). Declared up here, not next to the delivery code
// far below: bootstrap's loadPresets() -> applyPresetOptions() reads it, and a
// `const` declared later would be in its temporal dead zone at that point.
const deliveryState = {
  adapters: [],
  incompatible: {},
  credentials: [],
  targets: [],
  variants: [],
};
// The user's tags from GET /api/tags, [{id, name, count}] (vts-qwcj). Up here
// for the same reason as deliveryState: bootstrap's loadPresets() ->
// applyPresetOptions() maps a preset's tag ids to names through it.
let tagsCache = [];
// False until GET /api/tags has answered with a list: before that, tag ids
// cannot be mapped to names, and a save must not treat "none shown" as "none".
let tagsLoadedOk = false;
const presetSelect = document.getElementById("preset-select");
const presetSaveBtn = document.getElementById("preset-save-btn");
const presetDanglingHint = document.getElementById("preset-dangling-hint");
const presetResaveBtn = document.getElementById("preset-resave-btn");
const BUILD_VERSION = String(window.__VTS_BUILD_VERSION__ || "0.0.0");
const VERSION_CHECK_INTERVAL_MS = 300000;
const QUEUE_POLL_INTERVAL_MS = 5000;
const LOG_POLL_INTERVAL_MS = 2000;
const ARCHIVED_LOG_MARKER = "__VTS_LOG_ARCHIVED__";

// Mirrors server-side vts/pipeline/types.py DAG_HEAD (the static, non-finalize
// part of the pipeline). The finalize tail is built dynamically per selected
// prompt in getEnabledSteps (one finalize step per options.prompts entry).
const DAG_HEAD = [
  "download",
  "extract_audio",
  "trim_initial_silence",
  "segment_audio",
  "detect_language",
  "transcribe_segments",
  // Runs unconditionally (self-gates on options.diarize internally, same as the
  // server step) — always present in task.steps, so it must be in the static
  // head, not the options-gated summary tail.
  "diarize",
  "merge_transcript",
  "prepare_llama_model",
  "prepare_summary_chunks",
  "summarize_windows",
  "pack_window_notes"
];
// Transcript-only head: the steps that run regardless of whether any prompt is
// selected. The summary-head steps below only run when >=1 prompt is selected.
const TRANSCRIPT_HEAD = [
  "download",
  "extract_audio",
  "trim_initial_silence",
  "segment_audio",
  "detect_language",
  "transcribe_segments",
  "diarize",
  "merge_transcript"
];
// Back-compat alias kept for any legacy references (full static summary path).
const DAG_STEPS = [...DAG_HEAD, "summarize_final"];
// Relative per-step weights (in seconds) — medians recomputed over completed
// pipeline runs on 2026-06-28 (n=56–64 runs per step).
const STEP_WEIGHT_SECONDS = {
  download: 5.5,
  extract_audio: 2.0,
  trim_initial_silence: 0.3,
  segment_audio: 1.2,
  detect_language: 2.6,
  transcribe_segments: 174.8,
  // No completed-run samples yet (feature just wired into the DAG); a small
  // placeholder keeps the progress bar sane until server-side weights accrue
  // real medians (see getStepWeight's serverStepWeights fallback chain).
  diarize: 1.0,
  merge_transcript: 0.1,
  prepare_llama_model: 6.3,
  prepare_summary_chunks: 0.1,
  summarize_windows: 74.8
};
// Fallback = median summarize_final over completed runs (recomputed 2026-06-28).
const FINAL_SUMMARY_WEIGHT_FALLBACK_SECONDS = 514.4;

let serverStepWeights = null;
let serverFinalFallback = null;
let uploadConfig = null;

window.__VTS_I18N = window.__VTS_I18N || {};
const I18N = window.__VTS_I18N || {};
const SUPPORTED_LOCALES = new Set(["en", "ru", "de"]);
const pendingLocaleLoads = new Map();

function detectLocale() {
  const candidates = [];
  if (typeof navigator !== "undefined" && Array.isArray(navigator.languages)) {
    candidates.push(...navigator.languages);
  }
  if (typeof navigator !== "undefined" && navigator.language) {
    candidates.push(navigator.language);
  }
  for (const candidate of candidates) {
    const normalized = String(candidate || "").toLowerCase();
    if (!normalized) {
      continue;
    }
    const short = normalized.split(/[-_]/)[0];
    if (SUPPORTED_LOCALES.has(short)) {
      return short;
    }
  }
  return "en";
}

function localeScriptUrl(locale) {
  const safeLocale = String(locale || "").toLowerCase();
  return `/static/i18n/${safeLocale}.js?v=${encodeURIComponent(BUILD_VERSION)}`;
}

function loadLocaleScript(locale) {
  const safeLocale = String(locale || "").toLowerCase();
  if (!SUPPORTED_LOCALES.has(safeLocale)) {
    return Promise.resolve(false);
  }
  if (I18N[safeLocale]) {
    return Promise.resolve(true);
  }
  const pending = pendingLocaleLoads.get(safeLocale);
  if (pending) {
    return pending;
  }
  const promise = new Promise((resolve) => {
    const script = document.createElement("script");
    script.src = localeScriptUrl(safeLocale);
    script.async = true;
    script.onload = () => resolve(Boolean(I18N[safeLocale]));
    script.onerror = () => resolve(false);
    document.head.appendChild(script);
  });
  pendingLocaleLoads.set(safeLocale, promise);
  return promise.finally(() => {
    pendingLocaleLoads.delete(safeLocale);
  });
}

async function ensureI18nLoaded() {
  // An explicit choice outranks navigator.languages; absence means "detect".
  let stored = null;
  try {
    stored = localStorage.getItem("vts_locale");
  } catch (err) {
    stored = null;
  }
  const preferred = SUPPORTED_LOCALES.has(stored) ? stored : detectLocale();
  const localeLoaded = await loadLocaleScript(preferred);
  if (preferred !== "en") {
    await loadLocaleScript("en");
  }
  if (localeLoaded) {
    state.locale = preferred;
    return;
  }
  state.locale = "en";
  await loadLocaleScript("en");
}

const state = {
  locale: "en",
  authUser: localStorage.getItem("vts_auth_user") || "demo@example.com",
  actingAs: localStorage.getItem("vts_as_user") || "",
  me: null,
  eventSource: null,
  versionTimer: null,
  durationTimer: null,
  queueTimer: null,
  queueRefreshInFlight: false,
  taskPaging: {
    head: null, tail: null, pageSize: 10,
    loading: false, exhausted: false, newIds: new Set(), epoch: 0,
    // Tasks this tab just created. The server publishes task_status BEFORE
    // returning the HTTP response, so for a slow create (a chunked upload)
    // the SSE event arrives while the request is still in flight — with no
    // card in the DOM yet, it was flagged as "new tasks (1)" instead of
    // appearing at the top of the list (vts-3iw).
    ownIds: new Set(),
  }
};

function interpolate(template, params = {}) {
  return String(template).replace(/\{([a-zA-Z0-9_]+)\}/g, (full, key) => {
    const value = params[key];
    return value === undefined || value === null ? full : String(value);
  });
}

function t(key, params = {}) {
  const localeDict = I18N[state.locale] || I18N.en || {};
  const fallbackDict = I18N.en || {};
  const raw = localeDict[key] ?? fallbackDict[key] ?? key;
  return interpolate(raw, params);
}

function statusText(status) {
  const key = `status.${status}`;
  const translated = t(key);
  return translated === key ? String(status || "") : translated;
}

function stepText(stepName) {
  const name = String(stepName || "");
  // Dynamic per-prompt finalize steps ("finalize:<source>:<id>") have no static
  // i18n key. Render a human label with the resolved prompt name instead of the
  // raw "finalize:user:<uuid>".
  if (name.startsWith("finalize:")) {
    const rest = name.slice("finalize:".length);
    const idx = rest.indexOf(":");
    const source = idx >= 0 ? rest.slice(0, idx) : rest;
    const id = idx >= 0 ? rest.slice(idx + 1) : "";
    if (source && id) {
      return t("step.finalize_prompt", { name: aboutResolvePromptName(source, id) });
    }
  }
  const key = `steps.${name}`;
  const translated = t(key);
  return translated === key ? name : translated;
}

// The pipeline writes "YYYY-MM-DD HH:MM:SS,mmm" at the start of each log line,
// in the SERVER's zone — which in practice is UTC, because the `timezone`
// setting that would change it is not configured. Reading "13:37" for something
// that happened at 15:37 local time makes the log hard to line up with anything
// the user remembers.
//
// Converted for DISPLAY only; the file on disk stays as written, so grepping it
// and correlating with other server logs still works. Deliberately anchored to
// the start of a line: the same pattern can appear inside a message (a quoted
// filename, an ffmpeg dump) and rewriting that would corrupt content rather
// than relabel it.
const LOG_TS_RE = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2}),(\d{3})/gm;

function logTimestampsToLocal(text) {
  return text.replace(LOG_TS_RE, (whole, y, mo, d, h, mi, sec, ms) => {
    // Date.UTC, not `new Date(string)`: parsing "2026-08-18 13:37:02" without a
    // zone is implementation-defined and Safari reads it as LOCAL, which would
    // silently shift the timestamps by the offset instead of correcting them.
    const at = Date.UTC(+y, +mo - 1, +d, +h, +mi, +sec, +ms);
    if (!Number.isFinite(at)) return whole;
    const local = new Date(at);
    const pad = (n, w = 2) => String(n).padStart(w, "0");
    return (
      `${local.getFullYear()}-${pad(local.getMonth() + 1)}-${pad(local.getDate())} ` +
      `${pad(local.getHours())}:${pad(local.getMinutes())}:${pad(local.getSeconds())},${pad(local.getMilliseconds(), 3)}`
    );
  });
}

function localizeLogText(text) {
  const value = String(text || "");
  if (value.trim() === ARCHIVED_LOG_MARKER) {
    return t("log.archived");
  }
  return logTimestampsToLocal(value);
}

function applyI18n(root = document) {
  const scope = root || document;
  const applyAttr = (attr, updater) => {
    if (scope instanceof Element && scope.hasAttribute(attr)) {
      updater(scope);
    }
    scope.querySelectorAll(`[${attr}]`).forEach((el) => updater(el));
  };
  applyAttr("data-i18n", (el) => {
    el.textContent = t(el.getAttribute("data-i18n") || "");
  });
  applyAttr("data-i18n-placeholder", (el) => {
    el.setAttribute("placeholder", t(el.getAttribute("data-i18n-placeholder") || ""));
  });
  applyAttr("data-i18n-title", (el) => {
    const text = t(el.getAttribute("data-i18n-title") || "");
    // Render through the styled bubble, not the browser's native tooltip: the
    // native one never appears on touch (it needs hover), which is why the
    // bubble exists. `title` stays as the pre-JS/assistive fallback, but is
    // dropped once the bubble is in place so the two don't both show on hover.
    el.setAttribute("data-tooltip", text);
    el.removeAttribute("title");
  });
  applyAttr("data-i18n-aria-label", (el) => {
    el.setAttribute("aria-label", t(el.getAttribute("data-i18n-aria-label") || ""));
  });
}

function applyI18nToPage() {
  document.documentElement.lang = state.locale;
  // The tab title is not a [data-i18n] node; it carries the product name, which
  // differs per locale while the rename is rolled out (de: Ohrchiv).
  document.title = t("app.name");
  applyI18n(document);
}

function setVersionLabel(version) {
  if (!appVersionLabel) {
    return;
  }
  const value = String(version || "").trim();
  appVersionLabel.textContent = value ? `v${value}` : "-";
}

function formatDuration(seconds) {
  const safe = Math.max(0, Math.floor(seconds));
  const h = Math.floor(safe / 3600);
  const m = Math.floor((safe % 3600) / 60);
  const s = safe % 60;
  if (h > 0) {
    return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

// "2 hours ago" for the token list: an absolute timestamp answers "when
// exactly", but the question a token row raises is "is this still in use" —
// and a relative age answers that at a glance. Falls back to the locale date
// once the age stops being useful as a relative figure.
function formatRelativeTime(value) {
  const ts = parseIsoMs(value);
  if (!ts) return "";
  const seconds = Math.floor((Date.now() - ts) / 1000);
  // A clock skew (or a server slightly ahead) must not render "in -3 minutes".
  if (seconds < 60) return t("time.just_now");
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return t("time.minutes_ago", { count: minutes });
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return t("time.hours_ago", { count: hours });
  const days = Math.floor(hours / 24);
  if (days < 30) return t("time.days_ago", { count: days });
  return new Date(ts).toLocaleDateString();
}

function parseIsoMs(value) {
  if (!value) {
    return null;
  }
  const ts = Date.parse(value);
  return Number.isFinite(ts) ? ts : null;
}

// Only http(s) URLs are safe to assign as an anchor href. Guards against a
// task whose source_url is e.g. "javascript:..." producing a clickable title
// that runs script in the user's own session (vts-dcc self-XSS).
function isHttpUrl(value) {
  return typeof value === "string" && /^https?:\/\//i.test(value);
}

function buildPath(path) {
  const url = new URL(path, window.location.origin);
  if (state.actingAs) {
    url.searchParams.set("as_user", state.actingAs);
  }
  return url.pathname + url.search;
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  const response = await fetch(buildPath(path), { ...options, headers });
  if (response.status === 401 && path.startsWith("/api/")) {
    const here = window.location.pathname + window.location.search;
    window.location.href = "/auth/login?next=" + encodeURIComponent(here);
    return new Promise(() => {});  // never resolves; navigation pending
  }
  if (!response.ok) {
    const text = await response.text();
    throw new Error(`${response.status}: ${text}`);
  }
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return response.json();
  }
  return response.text();
}

// An API error as a sentence for the user. api() throws "NNN: <body>" (the
// helpers apiStatus/apiErrorBody/apiErrorDetail parse that), and the panels
// that showed err.message printed it raw: '404: {"detail":"Not Found"}'.
function apiErrorText(err) {
  const status = apiStatus(err);
  if (!status) {
    // fetch() itself failed (TypeError): no answer from the server at all.
    return err instanceof TypeError ? t("error.network") : String((err && err.message) || err || "");
  }
  if (status === 404) return t("error.not_found");
  if (status >= 500) return t("error.server", { status });
  const detail = apiErrorDetail(err);
  // A detail that is still JSON or HTML is no better than the raw body.
  if (detail && !/^[\[{<]/.test(detail.trim())) return detail;
  return t("error.request", { status });
}

function stopLogPolling(taskEl) {
  if (!taskEl) {
    return;
  }
  if (taskEl._logPollTimer) {
    window.clearInterval(taskEl._logPollTimer);
    taskEl._logPollTimer = null;
  }
  taskEl._logPollInFlight = false;
  taskEl._forceLogScroll = false;
}

function stopAllLogPolling() {
  document.querySelectorAll(".task").forEach((taskEl) => {
    stopLogPolling(taskEl);
  });
}

async function refreshTaskLog(taskEl, taskId) {
  if (!taskEl || !taskEl.isConnected || taskEl._logPollInFlight || !taskEl._elements) {
    return;
  }
  const panel = taskEl._elements.logPanel;
  if (!panel || !panel.classList.contains("active")) {
    return;
  }
  taskEl._logPollInFlight = true;
  try {
    const text = await api(`/api/tasks/${taskId}/log`);
    if (!taskEl.isConnected) {
      return;
    }
    if (typeof text !== "string") {
      return;
    }
    if (text === taskEl._lastLogRaw) {
      return;
    }
    const renderedText = localizeLogText(text);
    const nearBottom = panel.scrollHeight - (panel.scrollTop + panel.clientHeight) <= 24;
    panel.textContent = renderedText;
    taskEl._lastLogRaw = text;
    taskEl._lastLogText = renderedText;
    if (nearBottom || taskEl._forceLogScroll) {
      panel.scrollTop = panel.scrollHeight;
    }
    taskEl._forceLogScroll = false;
  } catch (error) {
    if (!taskEl.isConnected) {
      return;
    }
    panel.textContent = apiErrorText(error);
    taskEl._lastLogRaw = "";
    taskEl._lastLogText = "";
  } finally {
    taskEl._logPollInFlight = false;
  }
}

function startLogPolling(taskEl, taskId) {
  stopLogPolling(taskEl);
  taskEl._forceLogScroll = true;
  void refreshTaskLog(taskEl, taskId);
  taskEl._logPollTimer = window.setInterval(() => {
    if (!taskEl.isConnected || !taskEl._elements || !taskEl._elements.logPanel?.classList.contains("active")) {
      stopLogPolling(taskEl);
      return;
    }
    void refreshTaskLog(taskEl, taskId);
  }, LOG_POLL_INTERVAL_MS);
}

function getActiveTabName(taskEl) {
  if (!taskEl) {
    return "";
  }
  const activeBtn = taskEl.querySelector(".tab-btn.active");
  return activeBtn ? String(activeBtn.dataset.tab || "") : "";
}

function getTabPanel(taskEl, tabName) {
  if (!taskEl || !tabName) {
    return null;
  }
  return taskEl.querySelector(`.tab-content.${tabName}`);
}

function getTabButton(taskEl, tabName) {
  if (!taskEl || !tabName) {
    return null;
  }
  return taskEl.querySelector(`.tab-btn[data-tab="${tabName}"]`);
}

function isTabEnabled(taskEl, tabName) {
  const btn = getTabButton(taskEl, tabName);
  return Boolean(btn && !btn.disabled);
}

function getFirstEnabledTab(taskEl) {
  // Read the strip rather than a hardcoded list: the prompt tabs are inserted
  // between "summary" and "log", and a task whose only ready result is a user
  // prompt must be able to fall back onto it.
  const buttons = taskEl ? [...taskEl.querySelectorAll(".tab-btn")] : [];
  for (const btn of buttons) {
    const tabName = String(btn.dataset.tab || "");
    if (tabName && !btn.disabled) {
      return tabName;
    }
  }
  return "";
}

function ensureActiveTabSelection(taskEl) {
  if (!taskEl) {
    return "";
  }
  const currentTab = getActiveTabName(taskEl);
  if (currentTab && isTabEnabled(taskEl, currentTab)) {
    return currentTab;
  }
  const fallbackTab = getFirstEnabledTab(taskEl);
  if (!fallbackTab) {
    return "";
  }
  taskEl.querySelectorAll(".tab-btn").forEach((item) => item.classList.remove("active"));
  taskEl.querySelectorAll(".tab-content").forEach((item) => item.classList.remove("active"));
  getTabButton(taskEl, fallbackTab)?.classList.add("active");
  getTabPanel(taskEl, fallbackTab)?.classList.add("active");
  return fallbackTab;
}

function getTabDownloadSpec(tabName) {
  if (tabName === "transcript") {
    return { prefix: "transcript", ext: "txt" };
  }
  if (tabName === "summary") {
    return { prefix: "summary", ext: "md" };
  }
  if (tabName === "log") {
    return { prefix: "log", ext: "log" };
  }
  // Prompt results are markdown like the summary; the tab name already carries
  // the prompt identity, so it doubles as the filename stem.
  if (isPromptTabName(tabName)) {
    return { prefix: tabName, ext: "md" };
  }
  return { prefix: "content", ext: "txt" };
}

function buildTabFilename(taskId, tabName) {
  const spec = getTabDownloadSpec(tabName);
  const idPart = String(taskId || "")
    .replace(/[^a-zA-Z0-9_-]/g, "")
    .slice(0, 12);
  const safeId = idPart || "task";
  return `${spec.prefix}-${safeId}.${spec.ext}`;
}

function downloadTextFile(fileName, text) {
  const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = fileName;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

async function copyTextToClipboard(text) {
  if (!text) {
    return false;
  }
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return true;
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.style.position = "fixed";
  textarea.style.left = "-9999px";
  document.body.appendChild(textarea);
  textarea.focus();
  textarea.select();
  const ok = typeof document.execCommand === "function" ? document.execCommand("copy") : false;
  textarea.remove();
  return ok;
}

// Subtitles view (vts-fkyq / VOS-128): the raw transcript can be read as
// running text or as a WebVTT subtitle track. The choice is per task card and
// lives on the element rather than in storage — it is a way of looking at the
// open transcript, not a saved preference.
function isSubtitlesView(taskEl) {
  return Boolean(taskEl && taskEl._subtitlesView);
}

function updateSubtitlesToggle(taskEl) {
  const btn = taskEl?.querySelector(".tab-subtitles-btn");
  if (!btn) {
    return;
  }
  // The toggle only makes sense on the transcript tab; other tabs are not
  // timed text and have nothing to render as cues.
  const onTranscript = Boolean(taskEl.querySelector(".tab-content.transcript.active"));
  btn.hidden = !onTranscript;
  const on = isSubtitlesView(taskEl);
  btn.classList.toggle("active", on);
  btn.setAttribute("aria-pressed", on ? "true" : "false");
  const label = t(on ? "action.subtitles_off" : "action.subtitles");
  btn.setAttribute("title", label);
  btn.setAttribute("aria-label", label);
}

async function toggleSubtitlesView(taskEl, taskId) {
  taskEl._subtitlesView = !isSubtitlesView(taskEl);
  updateSubtitlesToggle(taskEl);
  await loadTabContent(taskEl, taskId, "transcript");
}

// Where a card reads its content from (vts-lzad). A library card shows a
// RECORDING, which outlives the task that produced it, so its tabs read the
// recording's own routes; a task card keeps the task routes. One mapping for
// every reader (tabs, subtitles, share) so the two kinds cannot drift apart.
// `variant` is a task-route suffix: transcript | subtitles | redacted |
// summary | results/{source}/{id}.
const RECORDING_CONTENT_PATHS = {
  transcript: "text/raw",
  subtitles: "subtitles",
  redacted: "text/redacted",
  summary: "text/summary",
};

function cardRecordingId(taskEl) {
  if (!taskEl || taskEl.dataset.cardKind !== "recording") {
    return "";
  }
  return String((taskEl._runtime && taskEl._runtime.recordingId) || "");
}

function cardContentUrl(taskEl, taskId, variant) {
  const recordingId = cardRecordingId(taskEl);
  if (!recordingId) {
    return `/api/tasks/${taskId}/${variant}`;
  }
  const suffix = variant.startsWith("results/") ? variant : RECORDING_CONTENT_PATHS[variant];
  return `/api/recordings/${encodeURIComponent(recordingId)}/${suffix}`;
}

async function loadTabContent(taskEl, taskId, tabName) {
  if (tabName === "log") {
    const panel = getTabPanel(taskEl, "log");
    const text = await api(`/api/tasks/${taskId}/log`).catch((err) => apiErrorText(err));
    const rawValue = String(text || "");
    const value = localizeLogText(rawValue);
    if (panel) {
      const nearBottom = panel.scrollHeight - (panel.scrollTop + panel.clientHeight) <= 24;
      panel.textContent = value;
      if (nearBottom || taskEl._forceLogScroll) {
        panel.scrollTop = panel.scrollHeight;
      }
      taskEl._forceLogScroll = false;
    }
    taskEl._lastLogRaw = rawValue;
    taskEl._lastLogText = value;
    return value;
  }
  if (tabName === "summary") {
    // The summary tab renders the vendor prompt specifically. It used to be the
    // generic "results" view fronted by a dropdown; user prompts now have their
    // own tabs, so this is just one more result.
    //
    // Resolve the ref against the task's own prompts rather than hard-coding
    // {source:"system", id:"summary"}: on a task whose vendor prompt is the
    // modern row, that literal matched nothing in prompt_results, so this fell
    // through to the legacy /summary endpoint and rendered its 404
    // ("Summary is not ready") while the duplicate tab showed the real text.
    const refs = Array.isArray(taskEl._runtime && taskEl._runtime.promptRefs)
      ? taskEl._runtime.promptRefs
      : [];
    const ref = refs.find((r) => isSystemPromptRef(r)) || { source: "system", id: "summary" };
    return loadPromptResult(taskEl, taskId, ref, "summary");
  }
  if (isPromptTabName(tabName)) {
    const ref = promptTabRef(taskEl, tabName);
    if (!ref) {
      return "";
    }
    return loadPromptResult(taskEl, taskId, ref, tabName);
  }
  // The transcript tab has two views: running text (default) and subtitles.
  // Both are the same transcript, so the toggle only picks which endpoint to
  // read — the server derives the WebVTT track on demand from the same blocks
  // the player uses, which keeps speaker names correct after a rename.
  const endpoint =
    tabName === "transcript"
      ? (isSubtitlesView(taskEl) ? "subtitles" : "transcript")
      : tabName === "redacted"
        ? "redacted"
        : "";
  if (!endpoint) {
    return "";
  }
  const text = await api(cardContentUrl(taskEl, taskId, endpoint)).catch((err) => apiErrorText(err));
  const value = String(text || "");
  const panel = getTabPanel(taskEl, tabName);
  if (panel) {
    panel.textContent = value;
  }
  return value;
}

// Flag which sides of the tab strip have content scrolled out of view, so CSS
// can fade that edge. Without it a strip that overflows just looks truncated —
// nothing indicates it can be scrolled (Diana, on mobile; it applies to a
// desktop card with many prompt tabs too).
function updateTabsScrollHints(tabsBar) {
  if (!tabsBar) {
    return;
  }
  // 1px of slack: scrollWidth/clientWidth are integers but the used widths are
  // fractional, so an unscrollable strip can report a 0.5px difference.
  const max = tabsBar.scrollWidth - tabsBar.clientWidth;
  const left = tabsBar.scrollLeft;
  tabsBar.dataset.scrollStart = left > 1 ? "1" : "0";
  tabsBar.dataset.scrollEnd = max - left > 1 ? "1" : "0";
}

// Bound once per card. ResizeObserver covers the cases a scroll listener misses:
// the card being expanded, the window resizing, and a prompt tab being added.
function bindTabsScrollHints(tabsBar) {
  if (!tabsBar || tabsBar._scrollHintsBound) {
    return;
  }
  tabsBar._scrollHintsBound = true;
  tabsBar.addEventListener("scroll", () => updateTabsScrollHints(tabsBar), { passive: true });
  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(() => updateTabsScrollHints(tabsBar));
    ro.observe(tabsBar);
  }
  updateTabsScrollHints(tabsBar);
}

// A prompt ref -> the tab name used in `data-tab`, the panel's CSS class and
// the download filename. Tabs are addressed as `.tab-content.<name>` and
// `[data-tab="<name>"]`, so the name has to survive both a CSS class selector
// and an attribute selector: user prompt ids are UUIDs and system ids are
// slugs, but neither is guaranteed class-safe, so anything outside [a-z0-9_-]
// is escaped rather than trusted.
function promptTabName(ref) {
  const source = String(ref && ref.source ? ref.source : "");
  const id = String(ref && ref.id ? ref.id : "");
  const safe = `${source}-${id}`.replace(/[^a-zA-Z0-9_-]/g, "_");
  return `prompt_${safe}`;
}

function isPromptTabName(tabName) {
  return String(tabName || "").startsWith("prompt_");
}

// The {source,id} behind a prompt tab, read back off the button rather than
// re-derived from the name — promptTabName is lossy (it escapes), so it cannot
// be inverted.
function promptTabRef(taskEl, tabName) {
  const btn = getTabButton(taskEl, tabName);
  if (!btn) {
    return null;
  }
  const source = String(btn.dataset.promptSource || "");
  const id = String(btn.dataset.promptId || "");
  return source && id ? { source, id } : null;
}

// Status of a prompt ref within runtime.promptResults ("" when the pipeline has
// not reported on it yet).
function promptResultStatus(taskEl, ref) {
  const entries = taskEl && taskEl._runtime && Array.isArray(taskEl._runtime.promptResults)
    ? taskEl._runtime.promptResults
    : [];
  const hit = entries.find(
    (e) => e && String(e.source) === ref.source && String(e.id) === ref.id,
  );
  return hit ? String(hit.status || "") : "";
}

// Build/refresh one tab per selected USER prompt, keeping "Log" last.
//
// system:summary is deliberately excluded: it already has its own "Summary"
// tab, and it appears in prompt_results alongside the user prompts, so
// including it here would render the same result twice.
//
// Tabs follow runtime.promptRefs (selection order, stable from creation) and
// take only their enabled/disabled state from prompt_results, so a tab does not
// jump position when its prompt finishes. Existing buttons are reused rather
// than rebuilt: recreating them on every poll would drop the click handler
// bound here and reset the strip's scroll position mid-read.
function syncPromptTabs(taskEl, taskId) {
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const tabsBar = taskEl.querySelector(".tabs");
  if (!tabsBar) {
    return;
  }
  // Exclude the vendor prompt by its is_system FLAG, not by source: since
  // vts-kujy it is served as source:"user" with a generated uuid, so the old
  // source check stopped excluding it and it got a second tab beside the
  // built-in "Summary" one — two tabs rendering the same result.
  const refs = (Array.isArray(taskEl._runtime.promptRefs) ? taskEl._runtime.promptRefs : [])
    .filter((ref) => ref && ref.source === "user" && !isSystemPromptRef(ref));
  const logBtn = getTabButton(taskEl, "log");
  const wanted = new Set(refs.map((ref) => promptTabName(ref)));

  // Drop tabs whose prompt is no longer selected (restart with a new preset).
  for (const btn of [...tabsBar.querySelectorAll(".tab-btn")]) {
    const name = String(btn.dataset.tab || "");
    if (isPromptTabName(name) && !wanted.has(name)) {
      btn.remove();
      getTabPanel(taskEl, name)?.remove();
    }
  }

  for (const ref of refs) {
    const tabName = promptTabName(ref);
    let btn = getTabButton(taskEl, tabName);
    if (!btn) {
      btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tab-btn";
      btn.dataset.tab = tabName;
      btn.dataset.promptSource = ref.source;
      btn.dataset.promptId = ref.id;
      // NO data-i18n here: applyI18n assigns textContent, and these labels are
      // user-authored prompt names that carry no translation key anyway.
      btn.addEventListener("click", async () => {
        if (btn.disabled) {
          return;
        }
        await activateTaskTab(taskEl, taskId, tabName);
      });
      // Keep "Log" last (Victor): insert before it rather than appending.
      tabsBar.insertBefore(btn, logBtn || null);
    }
    let panel = getTabPanel(taskEl, tabName);
    if (!panel) {
      panel = document.createElement("pre");
      panel.className = `tab-content ${tabName}`;
      const logPanel = getTabPanel(taskEl, "log");
      logPanel?.parentNode?.insertBefore(panel, logPanel);
    }
    const label = promptDisplayName({
      source: ref.source,
      id: ref.id,
      name: aboutResolvePromptName(ref.source, ref.id),
    });
    if (btn.textContent !== label) {
      btn.textContent = label;
    }
    const ready = promptResultStatus(taskEl, ref) === "completed";
    btn.disabled = !ready;
    // Same "explain why it is dead" treatment the built-in tabs get.
    btn.title = ready ? label : `${label}${t("results.pending")}`;
    btn.setAttribute("aria-label", btn.title);
  }

  bindTabsScrollHints(tabsBar);
  updateTabsScrollHints(tabsBar);
}

// Load one prompt result into its tab panel.
//
// The legacy /summary fallback is kept for system:summary specifically: a
// summary-only task can finish with summary_path set before prompt_results is
// populated, and the per-result endpoint 404s for an entry that is not there
// yet (vts-b6l). User prompts have no such legacy path — an absent result just
// means the tab is still disabled.
async function loadPromptResult(taskEl, taskId, ref, tabName) {
  const panel = getTabPanel(taskEl, tabName);
  const source = String(ref && ref.source ? ref.source : "");
  const id = String(ref && ref.id ? ref.id : "");
  const known = promptResultStatus(taskEl, { source, id }) !== "";
  let text;
  if (source === "system" && id === "summary" && !known) {
    text = await api(cardContentUrl(taskEl, taskId, "summary")).catch((err) => apiErrorText(err));
  } else {
    text = await api(cardContentUrl(
      taskEl, taskId, `results/${encodeURIComponent(source)}/${encodeURIComponent(id)}`
    )).catch((err) => apiErrorText(err));
  }
  const out = String(text || "");
  if (panel) {
    panel.textContent = out;
  }
  return out;
}

async function getActiveTabPayload(taskEl, taskId) {
  const tabName = getActiveTabName(taskEl);
  if (!tabName) {
    return { tabName: "", text: "" };
  }
  let text = String(getTabPanel(taskEl, tabName)?.textContent || "");
  const promptKey = `tab.prompt_${tabName}`;
  const promptValue = t(promptKey);
  if (!text || text === promptValue) {
    text = await loadTabContent(taskEl, taskId, tabName);
  } else if (tabName === "log") {
    text = await loadTabContent(taskEl, taskId, tabName);
  }
  return { tabName, text: String(text || "") };
}

// ---------------------------------------------------------------------------
// Sharing a result (vts-qv6l / VOS-127).
//
// The dialog asks ONE question — which artifact — and then hands that artifact
// to the OS share sheet as a FILE. There is deliberately no "via Telegram /
// WhatsApp / mail" choice: navigator.share({files}) opens the system sheet
// where the user picks the app, and the web link forms those services expose
// (t.me/share/url, wa.me, mailto:) carry text in a URL and cannot take a file at
// all. Transcripts measured 83-159 KB on prod, far past what a URL survives, so
// sharing text was not an option to begin with.

// The artifacts this task can currently share, read off the tab strip rather
// than a hardcoded list: prompt tabs are dynamic, and a disabled tab is one
// whose artifact is not ready.
function collectShareOptions(taskEl) {
  const options = [];
  const buttons = taskEl ? [...taskEl.querySelectorAll(".tab-btn")] : [];
  for (const btn of buttons) {
    const tabName = String(btn.dataset.tab || "");
    // The log is diagnostics, not a result — nothing to share with a person.
    if (!tabName || btn.disabled || tabName === "log") {
      continue;
    }
    if (isPromptTabName(tabName)) {
      // A prompt tab's label is the prompt's own name, which is what the user
      // recognises it by.
      options.push({ tab: tabName, label: (btn.textContent || "").trim() || tabName });
      continue;
    }
    const key = `share.${tabName}`;
    const label = t(key);
    options.push({ tab: tabName, label: label === key ? tabName : label });
  }
  // The transcript can also be shared as subtitles — the same artifact in the
  // other view, so it is a share choice rather than a second tab.
  const transcript = options.find((o) => o.tab === "transcript");
  if (transcript) {
    const at = options.indexOf(transcript) + 1;
    options.splice(at, 0, { tab: "transcript", view: "subtitles", label: t("share.subtitles") });
  }
  return options;
}

function shareOptionKey(option) {
  return option.view ? `${option.tab}:${option.view}` : option.tab;
}

// Whether this browser can hand a File to the system share sheet. Checked with
// a real File because canShare({files}) is narrower than share() itself — a
// browser can support sharing text and still refuse files.
function canShareFiles() {
  if (typeof navigator === "undefined" || typeof navigator.share !== "function") {
    return false;
  }
  if (typeof navigator.canShare !== "function") {
    return false;
  }
  try {
    const probe = new File(["x"], "probe.txt", { type: "text/plain" });
    return navigator.canShare({ files: [probe] });
  } catch {
    return false;
  }
}

// The text behind one share option, fetched the same way the tab itself would
// load it — so sharing never invents a second path to the same artifact.
async function loadShareContent(taskEl, taskId, option) {
  if (option.view === "subtitles") {
    const text = await api(cardContentUrl(taskEl, taskId, "subtitles")).catch((err) => apiErrorText(err));
    return String(text || "");
  }
  const wasSubtitles = isSubtitlesView(taskEl);
  if (option.tab === "transcript" && wasSubtitles) {
    // The tab is currently showing subtitles; the plain transcript is wanted
    // here, so read it directly rather than disturbing the visible view.
    const text = await api(cardContentUrl(taskEl, taskId, "transcript")).catch((err) => apiErrorText(err));
    return String(text || "");
  }
  const panel = getTabPanel(taskEl, option.tab);
  const shown = String(panel?.textContent || "");
  const placeholder = t(`tab.prompt_${option.tab}`);
  if (shown && shown !== placeholder) {
    return shown;
  }
  return String((await loadTabContent(taskEl, taskId, option.tab)) || "");
}

function shareFileName(taskId, option) {
  if (option.view === "subtitles") {
    const idPart = String(taskId || "").replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 12) || "task";
    return `subtitles-${idPart}.vtt`;
  }
  return buildTabFilename(taskId, option.tab);
}

function shareMimeType(fileName) {
  if (fileName.endsWith(".vtt")) {
    return "text/vtt";
  }
  if (fileName.endsWith(".md")) {
    return "text/markdown";
  }
  return "text/plain";
}

// Share the chosen artifact as a file, falling back to a download where the
// browser cannot. Returns "shared" | "downloaded" | "" (nothing to share).
async function shareTabArtifact(taskEl, taskId, option, preparedText = null) {
  // Content is normally prepared while the dialog is open. Keeping all
  // asynchronous loading before the final click means navigator.share() is
  // invoked immediately inside that click's transient user activation.
  const text = preparedText === null
    ? await loadShareContent(taskEl, taskId, option)
    : preparedText;
  if (!text) {
    return "";
  }
  const fileName = shareFileName(taskId, option);
  const type = shareMimeType(fileName);
  if (canShareFiles()) {
    try {
      const file = new File([text], fileName, { type });
      // Re-check with the real file: canShareFiles() probes with a tiny stub,
      // and a browser may still refuse this one (size or type).
      if (navigator.canShare({ files: [file] })) {
        await navigator.share({ files: [file], title: fileName });
        return "shared";
      }
    } catch (err) {
      // AbortError means the user dismissed the sheet — that is a completed
      // interaction, not a failure to fall back from.
      if (err && err.name === "AbortError") {
        return "shared";
      }
    }
  }
  downloadTextFile(fileName, text);
  return "downloaded";
}

async function copyActiveTabContent(taskEl, taskId) {
  const payload = await getActiveTabPayload(taskEl, taskId);
  if (!payload.text) {
    return;
  }
  try {
    await copyTextToClipboard(payload.text);
  } catch {
    // Ignore clipboard failures (e.g. browser permissions).
  }
}

async function saveActiveTabContent(taskEl, taskId) {
  const payload = await getActiveTabPayload(taskEl, taskId);
  if (!payload.text) {
    return;
  }
  const fileName = buildTabFilename(taskId, payload.tabName);
  downloadTextFile(fileName, payload.text);
}

async function activateTaskTab(taskEl, taskId, tabName) {
  const tab = String(tabName || "");
  if (!tab) {
    return;
  }
  if (!isTabEnabled(taskEl, tab)) {
    return;
  }
  const panel = taskEl.querySelector(`.tab-content.${tab}`);
  if (!panel) {
    return;
  }
  taskEl.querySelectorAll(".tab-btn").forEach((item) => item.classList.remove("active"));
  taskEl.querySelectorAll(".tab-content").forEach((item) => item.classList.remove("active"));
  const activeBtn = taskEl.querySelector(`.tab-btn[data-tab="${tab}"]`);
  if (activeBtn) {
    activeBtn.classList.add("active");
  }
  panel.classList.add("active");
  updateSubtitlesToggle(taskEl);
  if (tab === "log") {
    startLogPolling(taskEl, taskId);
    return;
  }
  stopLogPolling(taskEl);
  if (tab === "transcript" || tab === "summary" || tab === "redacted" || isPromptTabName(tab)) {
    await loadTabContent(taskEl, taskId, tab);
  }
}

function forceReloadToVersion(version) {
  const target = new URL("/", window.location.origin);
  target.searchParams.set("v", version);
  target.searchParams.set("ts", String(Date.now()));
  window.location.replace(target.toString());
}

async function checkServerVersion() {
  try {
    const response = await fetch(`/api/version?ts=${Date.now()}`, {
      method: "GET",
      cache: "no-store"
    });
    if (!response.ok) {
      return;
    }
    const payload = await response.json();
    const serverVersion = String(payload.version || "");
    setVersionLabel(serverVersion || BUILD_VERSION);
    if (serverVersion && serverVersion !== BUILD_VERSION) {
      forceReloadToVersion(serverVersion);
    }
  } catch {
    // Ignore transient network errors.
  }
}

function startVersionWatcher() {
  if (state.versionTimer) {
    window.clearInterval(state.versionTimer);
  }
  state.versionTimer = window.setInterval(checkServerVersion, VERSION_CHECK_INTERVAL_MS);
}

function startDurationTicker() {
  if (state.durationTimer) {
    window.clearInterval(state.durationTimer);
  }
  state.durationTimer = window.setInterval(() => {
    document.querySelectorAll(".task").forEach((taskEl) => renderTaskRuntime(taskEl));
  }, 1000);
}

function isLocalDevHost() {
  const host = window.location.hostname;
  return host === "localhost" || host === "127.0.0.1" || host === "::1";
}

// Mirrors vts/pipeline/types.py finalize_step_name.
function finalizeStepName(source, id) {
  if (source === "system" && id === "summary") {
    return "summarize_final";
  }
  return `finalize:${source}:${id}`;
}

// Mirrors vts/services/task_progress.py selected_prompt_refs: returns the list
// of {source, id} the pipeline will finalize. Prefers the explicit
// options.prompts list; falls back to legacy options.summary semantics.
function selectedPromptRefs(options) {
  if (Array.isArray(options.prompts)) {
    const refs = [];
    for (const entry of options.prompts) {
      let source = "";
      let id = "";
      if (typeof entry === "string") {
        const idx = entry.indexOf(":");
        source = idx >= 0 ? entry.slice(0, idx) : entry;
        id = idx >= 0 ? entry.slice(idx + 1) : "";
      } else if (entry && typeof entry === "object") {
        source = String(entry.source || "");
        id = String(entry.id || "");
      }
      if ((source === "system" || source === "user") && id) {
        refs.push({ source, id });
      }
    }
    return refs;
  }
  // Legacy fallback: no prompts list -> one summary unless summary disabled.
  if (options.summary === false) {
    return [];
  }
  return [{ source: "system", id: "summary" }];
}

// Mirrors server build_dag_steps: head + one finalize step per selected prompt.
// The summary-head steps (prepare_llama_model..pack_window_notes) only run when
// at least one prompt is selected (server gates them on selected_prompt_refs).
function getEnabledSteps(task) {
  const options = task.options || {};
  const transcriptEnabled = options.transcript !== false;
  if (!transcriptEnabled) {
    return ["download"];
  }
  const refs = selectedPromptRefs(options);
  if (refs.length === 0) {
    // No prompts selected: no summarization work, so omit the summary-head and
    // any finalize steps.
    return [...TRANSCRIPT_HEAD];
  }
  const tail = refs.map((ref) => finalizeStepName(ref.source, ref.id));
  return [...DAG_HEAD, ...tail];
}

function buildStepStatusMap(task) {
  const map = {};
  const steps = Array.isArray(task && task.steps) ? task.steps : [];
  steps.forEach((step) => {
    const name = String(step && step.name ? step.name : "");
    if (!name) {
      return;
    }
    map[name] = String(step && step.status ? step.status : "");
  });
  return map;
}

function isStepFinishedStatus(status) {
  return status === "completed" || status === "skipped";
}

function estimateFinalSummaryWeight(runtime) {
  const summaryTotal = Number(runtime && runtime.summary ? runtime.summary.total : 0);
  const hasWindows = Number.isFinite(summaryTotal) && summaryTotal > 1;
  const perWindow = (serverStepWeights && Number.isFinite(Number(serverStepWeights.summarize_windows)))
    ? Number(serverStepWeights.summarize_windows)
    : STEP_WEIGHT_SECONDS.summarize_windows;
  if (hasWindows) {
    return perWindow;
  }
  return Number.isFinite(serverFinalFallback) ? serverFinalFallback : FINAL_SUMMARY_WEIGHT_FALLBACK_SECONDS;
}

// Diarization runs over the same audio as transcription and takes about as
// long: on production tasks that diarized, 0.65-2.2x, median ~1.0. It has no
// median of its own to read, because on every task that does not ask for it
// the step completes in 0 s and drags that median to nothing — which left a
// 1-second placeholder against ~240 s of transcription, and a diarized task at
// 100% the moment transcription ended.
const DIARIZE_TO_TRANSCRIBE = 1.0;

function getStepWeight(runtime, stepName) {
  if (stepName === "summarize_final" || stepName.startsWith("finalize:")) {
    return estimateFinalSummaryWeight(runtime);
  }
  if (stepName === "diarize") {
    // Not asked for: the step is empty, so it must not hold back the bar.
    return runtime && runtime.diarizeEnabled
      ? getStepWeight(runtime, "transcribe_segments") * DIARIZE_TO_TRANSCRIBE
      : 0;
  }
  const serverVal = serverStepWeights ? Number(serverStepWeights[stepName]) : NaN;
  if (Number.isFinite(serverVal) && serverVal > 0) {
    return serverVal;
  }
  const value = STEP_WEIGHT_SECONDS[stepName];
  if (Number.isFinite(value) && value > 0) {
    return value;
  }
  return 1;
}

function getTotalEnabledWeight(runtime) {
  return runtime.enabledSteps.reduce((sum, step) => sum + getStepWeight(runtime, step), 0);
}

function findStep(task, wantedStatus) {
  return (task.steps || []).find((step) => step.status === wantedStatus) || null;
}

function computeTaskStartedAt(task) {
  const startedTimes = (task.steps || []).map((step) => parseIsoMs(step.started_at)).filter((value) => value !== null);
  if (startedTimes.length === 0) {
    return null;
  }
  return Math.min(...startedTimes);
}

// Sum of the already-finished steps' own durations, in ms. Mirrors the
// backend's _processing_seconds_for_task: work time is the sum of per-step
// durations, NOT the span from the first start to the last finish — a task can
// sit paused / awaiting input for hours between steps, and that idle gap is not
// work. Only finished steps count here; the still-running step's elapsed time
// is added live by the timer tick (see updateTaskRuntimeView).
function computeCompletedStepMs(task) {
  let total = 0;
  for (const step of task.steps || []) {
    const started = parseIsoMs(step.started_at);
    const finished = parseIsoMs(step.finished_at);
    if (started === null || finished === null) {
      continue;
    }
    const stepMs = finished - started;
    if (stepMs > 0) {
      total += stepMs;
    }
  }
  return total;
}

function normalizeProgress(value) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) {
    return 0;
  }
  return Math.max(0, Math.min(1, numeric));
}

function parseQueuePosition(value) {
  const numeric = Number(value);
  return Number.isInteger(numeric) && numeric > 0 ? numeric : null;
}

function parseFailureCode(value) {
  const code = String(value || "").trim();
  return code || "";
}

function parseErrorMessage(value) {
  const text = String(value || "").trim();
  return text || "";
}

function parseNonNegativeInt(value) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric) || numeric < 0) {
    return null;
  }
  return Math.floor(numeric);
}

function parseTaskStats(task) {
  const stats = task && typeof task === "object" ? task.stats : null;
  return {
    processingSeconds: parseNonNegativeInt(stats && stats.processing_seconds),
    transcriptChars: parseNonNegativeInt(stats && stats.transcript_chars),
    summaryChars: parseNonNegativeInt(stats && stats.summary_chars),
    redactedChars: parseNonNegativeInt(stats && stats.redacted_chars),
    mediaSeconds: parseNonNegativeInt(stats && stats.media_seconds),
    mediaBytes: parseNonNegativeInt(stats && stats.media_bytes),
    // null when diarization did not run, 0 when it ran and found nobody —
    // parseNonNegativeInt keeps both distinguishable (null vs 0).
    speakerCount: parseNonNegativeInt(stats && stats.speaker_count),
    // How many files the user actually uploaded. Not from `stats` (which
    // describes the single concatenated media file) but from the options the
    // finalize step already writes for every multi-file upload — so this works
    // retroactively on tasks created before this line existed, with no
    // migration. Single-file and link tasks have no source_files at all.
    sourceFileCount: Array.isArray(task && task.options && task.options.source_files)
      ? task.options.source_files.length
      : 0
  };
}

function detectFailureCode(errorMessage) {
  const text = String(errorMessage || "").toLowerCase();
  if (!text) {
    return "";
  }
  if (
    text.includes("this live event will begin in a few moments") ||
    text.includes("this live event has not started") ||
    text.includes("premieres in")
  ) {
    return "download_live_not_started";
  }
  return "";
}

function resolveFailureMessage(runtime) {
  if (runtime.baseStatus !== "failed") {
    return "";
  }
  const failureCode = runtime.failureCode || detectFailureCode(runtime.failureError);
  let baseMessage = "";
  if (failureCode === "download_live_not_started") {
    baseMessage = t("failure.download_live_not_started");
  } else {
    baseMessage = t("failure.generic");
  }
  if (!runtime.failureError || failureCode === "download_live_not_started") {
    return baseMessage;
  }
  return t("failure.with_error", { message: baseMessage, error: runtime.failureError });
}

function formatMetricNumber(value) {
  return new Intl.NumberFormat(state.locale || "en").format(value);
}

function formatMetricChars(value) {
  if (!Number.isInteger(value) || value < 0) {
    return t("stats.unknown");
  }
  return t("stats.chars", { count: formatMetricNumber(value) });
}

function formatMetricDuration(seconds) {
  if (!Number.isInteger(seconds) || seconds < 0) {
    return t("stats.unknown");
  }
  return formatDuration(seconds);
}

function formatMegabytes(bytes) {
  // One decimal place, locale-aware. 1 MB = 1024*1024 bytes (binary MB,
  // matching what file managers report). Any nonzero size floors to 0.1 so a
  // tiny-but-present file never reads as "0.0 MB".
  const mb = bytes / (1024 * 1024);
  const rounded = mb > 0 ? Math.max(0.1, mb) : 0;
  return new Intl.NumberFormat(state.locale || "en", {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1
  }).format(rounded);
}

// Compact "duration · size MB" line under the task link, filled in as the
// media file becomes available. Hidden until at least one metric is known.
function renderTaskStats(taskEl) {
  const runtime = taskEl._runtime;
  const elements = taskEl._elements;
  if (!runtime || !elements || !elements.statsEl) {
    return;
  }
  const stats = runtime.stats || {};
  const parts = [];
  if (Number.isInteger(stats.mediaSeconds) && stats.mediaSeconds > 0) {
    parts.push(t("stats.media_duration", { duration: formatDuration(stats.mediaSeconds) }));
  }
  if (Number.isInteger(stats.mediaBytes) && stats.mediaBytes > 0) {
    parts.push(t("stats.media_size", { size: formatMegabytes(stats.mediaBytes) }));
  }
  // Icons instead of a word for the two counts (Victor, 2026-08-18): the meta
  // line is scanned, not read, and "файлов: 3 · спикеров: 2" spends most of its
  // width on labels. Built as HTML fragments here because the line is assembled
  // by joining strings; see renderTaskStats' use of innerHTML below, which is
  // safe precisely because every part is either a literal icon or a number that
  // went through parseNonNegativeInt.
  if (stats.sourceFileCount > 1) {
    parts.push(`${ICON_FILES_INLINE}<span class="stat-num">${stats.sourceFileCount}</span>`);
  }
  // Diarization only. `null` means it never ran — showing "0 speakers" there
  // would claim a result the pipeline never produced.
  if (Number.isInteger(stats.speakerCount) && stats.speakerCount > 0) {
    parts.push(`${ICON_SPEAKERS_INLINE}<span class="stat-num">${stats.speakerCount}</span>`);
  }
  // A leading separator only when the source line is actually showing, so the
  // meta row reads as one sentence ("youtube.com/… · 29:59 · 386,5 МБ") instead
  // of starting with a stray "·" on an upload with no source line.
  // Both conditions: an upload with no custom name hides the element, but a
  // link task whose url is empty leaves it visible-but-blank — and a leading
  // "·" against nothing is exactly what that looks like on the card.
  const sourceShowing =
    !!elements.sourceEl &&
    !elements.sourceEl.classList.contains("hidden") &&
    !!elements.sourceEl.textContent.trim();
  const text = parts.join(" · ");
  if (elements.statsTextEl) {
    // innerHTML, not textContent: the file/speaker parts carry an inline SVG.
    // Every interpolated value is a literal icon constant or an integer from
    // parseNonNegativeInt, so nothing user-controlled reaches this.
    elements.statsTextEl.innerHTML = sourceShowing && text ? `· ${text}` : text;
  }
  elements.statsEl.classList.toggle("hidden", parts.length === 0);
}

// Size of each produced artefact, as chips at the bottom of the card. Rendered
// from whatever exists RIGHT NOW, so a running task shows the raw transcript as
// soon as it lands and gains the summary chip later — the same numbers the
// About dialog reports, from the same stats object, so the two cannot disagree.
//
// Only the three pipeline artefacts. A user prompt's result is NOT shown: each
// already has its own tab, and one chip per prompt would grow this row without
// bound on a task with many of them.
function renderTaskSizes(taskEl) {
  const row = taskEl?._elements?.sizeRowEl;
  const runtime = taskEl?._runtime;
  if (!row || !runtime) return;
  const stats = runtime.stats || {};
  const chips = [
    ["stats.chip_raw", stats.transcriptChars],
    ["stats.chip_processed", stats.redactedChars],
    ["stats.chip_summary", stats.summaryChars],
  ].filter(([, value]) => Number.isInteger(value) && value > 0);

  row.textContent = "";
  // Hidden entirely until something exists: a row of "n/a" chips on a queued
  // task is noise, and it would make every card taller for nothing.
  row.classList.toggle("hidden", chips.length === 0);
  if (!chips.length) return;

  for (const [key, value] of chips) {
    const chip = document.createElement("span");
    chip.className = "task-size-chip";
    const label = document.createElement("span");
    label.className = "task-size-label";
    label.textContent = t(key);
    const num = document.createElement("span");
    num.className = "task-size-value mono";
    num.textContent = formatMetricNumber(value);
    // No unit on the card (Victor, 2026-08-18). Repeated across all three chips
    // it was most of the row's width — "Zeichen" three times in German pushed
    // them onto three lines while the numbers, the actual information, got a
    // third of the space. The label already says which quantity this is, and the
    // unit never varies. An icon was considered and rejected: there is no
    // glyph for "character" that a user would recognise rather than learn.
    // The About dialog, which has room and states each figure once, keeps it.
    chip.append(label, num);
    row.appendChild(chip);
  }
}

// Shared formatter for the completed-run numbers (total time + char counts).
// Used by the About-task dialog. Returns localized display strings.
function formatResultStats(runtime) {
  const stats = runtime.stats || {};
  return {
    time: formatMetricDuration(stats.processingSeconds),
    raw: formatMetricChars(stats.transcriptChars),
    processed: formatMetricChars(stats.redactedChars),
    summary: formatMetricChars(stats.summaryChars)
  };
}

function resolveTaskMessage(runtime) {
  // Card message line now carries ONLY the failure text. The success stats
  // moved into the About-task dialog (formatResultStats).
  return resolveFailureMessage(runtime);
}

const taskAboutDialog = document.getElementById("task-about-dialog");
// The task the open About dialog is showing, or null when it is closed.
let aboutDialogTask = null;

// Resolve a {source,id} prompt ref to a display-name-bearing object. Prefers a
// name carried in prompt_results, else looks the user prompt up in promptsCache
// (so a still-running task whose prompt_results aren't populated yet shows the
// human name, not a GUID), else falls back to the id.
function aboutResolvePromptName(source, id) {
  const cached = promptsCache.find((p) => p.source === source && p.id === id);
  const name = cached ? cached.name : id;
  return promptDisplayName({ source, id, name });
}

function aboutPromptRefs(options) {
  // Prefer prompt_results (carries names); fall back to selected refs.
  const results = Array.isArray(options.prompt_results) ? options.prompt_results : null;
  if (results && results.length) {
    return results.map((r) => ({
      source: r.source,
      id: r.id,
      name: r.name || aboutResolvePromptName(r.source, r.id),
    }));
  }
  return selectedPromptRefs(options).map((r) => ({
    source: r.source,
    id: r.id,
    name: aboutResolvePromptName(r.source, r.id),
  }));
}

function aboutPromptNames(options) {
  return aboutPromptRefs(options).map((r) => promptDisplayName(r));
}

function aboutPromptTimings(task) {
  // One row per selected prompt: display name + finalize-step duration.
  const options = task.options || {};
  const stepByName = {};
  (task.steps || []).forEach((s) => { if (s && s.name) stepByName[s.name] = s; });
  const refs = aboutPromptRefs(options);
  return refs.map((ref) => {
    const step = stepByName[finalizeStepName(ref.source, ref.id)];
    const start = step ? parseIsoMs(step.started_at) : null;
    const end = step ? parseIsoMs(step.finished_at) : null;
    const duration = (start !== null && end !== null && end >= start)
      ? formatDuration((end - start) / 1000)
      : "—";
    return { name: promptDisplayName(ref), duration };
  });
}

// Render a boolean value as an icon (✓ for yes, — for no) into `el`, with an
// accessible label so screen readers still hear yes/no.
const ABOUT_ICON_YES = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M5 13l4 4L19 7"/></svg>';
const ABOUT_ICON_NO = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M6 12h12"/></svg>';

function setAboutBool(el, value) {
  if (!el) {
    return;
  }
  el.classList.add("about-bool");
  el.classList.toggle("is-yes", value);
  el.classList.toggle("is-no", !value);
  el.innerHTML = value ? ABOUT_ICON_YES : ABOUT_ICON_NO;
  el.setAttribute("aria-label", value ? t("about.yes") : t("about.no"));
  el.setAttribute("title", value ? t("about.yes") : t("about.no"));
}

function renderTaskAboutDialog(task) {
  if (!taskAboutDialog) {
    return;
  }
  const options = task.options || {};
  const stats = parseTaskStats(task);
  const runtime = { stats, baseStatus: String(task.status || "") };
  const q = (sel) => taskAboutDialog.querySelector(sel);

  // Heading is the task's own name. Like the card's .task-link it points at the
  // local player when media is available (uploads AND link tasks alike).
  const sourceUrl = task.source_url || "";
  const isUpload = sourceUrl.startsWith("file://");
  const uploadName = isUpload ? sourceUrl.slice("file://".length) : "";
  const titleEl = q(".about-source-title");
  const titleLabel = task.source_title || (isUpload ? uploadName : sourceUrl);
  // Into the inner span, not the anchor: the anchor also holds the player glyph,
  // and textContent on it would delete that glyph (same trap as the card).
  const titleTextEl = titleEl.querySelector(".task-link-text");
  if (titleTextEl) titleTextEl.textContent = titleLabel;
  else titleEl.textContent = titleLabel;
  const mediaReady = Boolean(task.media_path);
  if (mediaReady) {
    titleEl.href = buildPath(`/player/${encodeURIComponent(task.id)}`);
    titleEl.target = "_blank";
    titleEl.rel = "noopener";
  } else {
    titleEl.removeAttribute("href");
  }
  q(".about-player-btn")?.classList.toggle("hidden", !mediaReady);

  // Subtitle: the files this recording was built from — only for a genuine
  // multi-file set. With one file the heading already IS that filename, so
  // repeating it is noise. The order rule is shown because the user cannot
  // change it (vts-vm0).
  const sourceFiles = Array.isArray(options.source_files) ? options.source_files : [];
  const filesEl = q(".about-source-files");
  if (filesEl) {
    if (sourceFiles.length > 1) {
      // Assumes the closed enum resolve_order() returns (vts/services/upload_order.py):
      // "creation_time" | "last_modified" | "filename", with an unconditional
      // filename fallback. Adding a fourth order value means adding its
      // about.order_* key to all three locale files too, or it renders raw.
      const orderKey = `about.order_${options.source_files_order || "filename"}`;
      const lines = sourceFiles.map((f, i) => `${i + 1}. ${f.name}`);
      filesEl.textContent = `${t("about.source_files")} (${t(orderKey)}): ${lines.join("; ")}`;
      filesEl.classList.remove("hidden");
    } else {
      filesEl.textContent = "";
      filesEl.classList.add("hidden");
    }
  }

  q(".about-id").textContent = String(task.id || "");
  // The same localized status word the card's chip shows, so the two never
  // disagree; statusText() falls back to the raw value for an unkeyed status.
  q(".about-status").textContent = statusText(String(task.status || ""));

  q(".about-source-type").textContent = sourceFiles.length > 1
    ? t("about.source_type_uploads", { count: sourceFiles.length })
    : isUpload
      ? t("about.source_type_upload")
      : t("about.source_type_link");

  q(".about-created").textContent = task.created_at
    ? new Date(task.created_at).toLocaleString()
    : "";

  // Duration and size of the media, the numbers the card's stats pill used to
  // carry before it was removed to make the card compact.
  const mediaParts = [];
  if (sourceFiles.length > 1) mediaParts.push(t("about.media_files", { count: sourceFiles.length }));
  if (Number.isInteger(stats.mediaSeconds) && stats.mediaSeconds > 0) {
    mediaParts.push(formatDuration(stats.mediaSeconds));
  }
  if (Number.isInteger(stats.mediaBytes) && stats.mediaBytes > 0) {
    mediaParts.push(t("stats.media_size", { size: formatMegabytes(stats.mediaBytes) }));
  }
  q(".about-media").textContent = mediaParts.join(" · ");
  q(".about-row-media")?.classList.toggle("hidden", mediaParts.length === 0);

  // How long WE spent on it, as opposed to how long the recording is.
  const worktime = formatMetricDuration(stats.processingSeconds);
  const hasWorktime = !!worktime && worktime !== "—";
  q(".about-total-time").textContent = worktime;
  q(".about-row-worktime")?.classList.toggle("hidden", !hasWorktime);

  q(".about-language").textContent = options.language || t("about.language_auto");
  setAboutBool(q(".about-audio-only"), Boolean(options.audio_only));
  setAboutBool(q(".about-transcript"), options.transcript !== false);
  // Unlike transcript (default on), diarize defaults off — a task predating the
  // flag, or one whose options never carried it, did not diarize.
  setAboutBool(q(".about-diarize"), Boolean(options.diarize));
  q(".about-prompts").textContent = aboutPromptNames(options).join(", ") || "—";

  // Original url: a real link for http(s), plain text otherwise. isHttpUrl
  // guards against javascript:/data: hrefs (vts-dcc). Uploads have no original
  // url at all — the filename is already the subtitle — so the row is dropped.
  const sourceUrlEl = q(".about-source-url");
  const showUrlRow = !isUpload && !!sourceUrl;
  if (sourceUrlEl) {
    sourceUrlEl.textContent = sourceUrl;
    if (isHttpUrl(sourceUrl)) {
      sourceUrlEl.href = sourceUrl;
      sourceUrlEl.target = "_blank";
      sourceUrlEl.rel = "noopener noreferrer";
    } else {
      sourceUrlEl.removeAttribute("href");
    }
  }
  q(".about-row-url")?.classList.toggle("hidden", !showUrlRow);

  const completed = String(task.status || "") === "completed";
  const resultsSection = q(".about-results-section");
  // The section rule is :not(.hidden), so this alone hides it — see the note on
  // `#task-about-dialog section` in styles.css.
  resultsSection.classList.toggle("hidden", !completed);
  if (completed) {
    const fmt = formatResultStats(runtime);
    q(".about-raw-chars").textContent = fmt.raw;
    q(".about-processed-chars").textContent = fmt.processed;
    q(".about-summary-chars").textContent = fmt.summary;
    const tbody = q(".about-prompt-timings");
    tbody.innerHTML = "";
    aboutPromptTimings(task).forEach((row) => {
      const tr = document.createElement("tr");
      const nameTd = document.createElement("td");
      nameTd.textContent = row.name;
      const durTd = document.createElement("td");
      durTd.textContent = row.duration;
      tr.appendChild(nameTd);
      tr.appendChild(durTd);
      tbody.appendChild(tr);
    });
  }

  renderAboutSteps(task);
}

// What actually ran, in order, with each step's outcome and how long it took.
// Only the steps the task really has — the enabled-step list is derived from
// its options, so a task without diarization does not show a "pending" one.
// The card's live step statuses, laid over the snapshot the dialog was opened
// with. Re-rendering alone would not help: SSE writes to
// `taskEl._runtime.stepStatusByName` and never touches `task.steps`, so the
// captured object stays frozen at whatever it held when the CARD was built
// (vts-4k1e). A step the snapshot has never heard of is appended, so a run
// that reaches a new step while the dialog is open shows it rather than
// silently omitting it.
function stepsWithLiveStatus(task) {
  const raw = Array.isArray(task.steps) ? task.steps : [];
  const live = findTaskEl(task.id)?._runtime?.stepStatusByName;
  if (!live) return raw;
  const merged = raw.map((step) =>
    Object.prototype.hasOwnProperty.call(live, step.name)
      ? { ...step, status: live[step.name] }
      : step
  );
  const known = new Set(merged.map((step) => step.name));
  Object.keys(live).forEach((name) => {
    if (!known.has(name)) merged.push({ name, status: live[name] });
  });
  return merged;
}

function renderAboutSteps(task) {
  const wrap = taskAboutDialog?.querySelector(".about-steps");
  const section = taskAboutDialog?.querySelector(".about-steps-section");
  if (!wrap) return;
  wrap.innerHTML = "";
  const raw = stepsWithLiveStatus(task);
  // The API returns steps sorted ALPHABETICALLY by name (serialization.py sorts
  // on item.name), which puts "detect_language" before "download" and makes the
  // list read as if the pipeline ran out of order. Re-order to the real pipeline
  // sequence, which getEnabledSteps() already derives from the task's options —
  // the same list the card's "step N of M" counter uses, so the dialog and the
  // card can never disagree about what runs when.
  const order = getEnabledSteps(task);
  const rank = new Map(order.map((name, i) => [name, i]));
  const steps = [...raw].sort((a, b) => {
    // A step that is not in the enabled list (an older task whose options no
    // longer imply it, say) keeps its relative place at the END rather than
    // being dropped — the dialog reports what RAN, not what should have.
    const ra = rank.has(a.name) ? rank.get(a.name) : Number.MAX_SAFE_INTEGER;
    const rb = rank.has(b.name) ? rank.get(b.name) : Number.MAX_SAFE_INTEGER;
    if (ra !== rb) return ra - rb;
    return String(a.name).localeCompare(String(b.name));
  });
  section?.classList.toggle("hidden", steps.length === 0);
  if (!steps.length) return;

  steps.forEach((step, i) => {
    const row = document.createElement("div");
    row.className = "about-step-row";
    const status = String(step.status || "");
    // Same status vocabulary as the task card's dot, so the colours mean the
    // same thing in both places.
    row.classList.add(`status-${status || "pending"}`);

    const dot = document.createElement("span");
    dot.className = "about-step-dot";
    row.appendChild(dot);

    const name = document.createElement("span");
    name.className = "about-step-name";
    name.textContent = `${i + 1}. ${stepText(step.name)}`;
    row.appendChild(name);

    const state = document.createElement("span");
    state.className = "about-step-state";
    state.textContent = status ? statusText(status) : t("about.step_pending");
    row.appendChild(state);

    const dur = document.createElement("span");
    dur.className = "about-step-time mono";
    // Only a step that actually ran has a duration; a pending one would render
    // a misleading 0:00.
    const startedMs = parseIsoMs(step.started_at);
    const finishedMs = parseIsoMs(step.finished_at);
    dur.textContent =
      startedMs && finishedMs && finishedMs >= startedMs
        ? formatDuration(Math.round((finishedMs - startedMs) / 1000))
        : "";
    row.appendChild(dur);

    wrap.appendChild(row);
  });
}

// Populate promptsCache if it hasn't been loaded yet, so user-prompt names
// resolve in the About dialog even when the create form was never opened.
async function ensurePromptsCache() {
  if (promptsCache.length) {
    return;
  }
  try {
    const prompts = await api("/api/prompts");
    promptsCache = Array.isArray(prompts) ? prompts : [];
  } catch (err) {
    console.error("Failed to load prompts for About dialog", err);
  }
}

async function openTaskAboutDialog(task) {
  if (!taskAboutDialog) {
    return;
  }
  await ensurePromptsCache();
  // Remembered so a step event can tell whether it concerns what is on screen:
  // the dialog is modal and shows exactly one task (vts-4k1e).
  aboutDialogTask = task;
  renderTaskAboutDialog(task);
  if (typeof taskAboutDialog.showModal === "function") {
    taskAboutDialog.showModal();
  } else {
    taskAboutDialog.setAttribute("open", "");
  }
}

function readStageProgress(task, stageName) {
  const progress = task && typeof task === "object" ? task.progress : null;
  const stage = progress && typeof progress === "object" ? progress[stageName] : null;
  const current = Number(stage && stage.current);
  const total = Number(stage && stage.total);
  return {
    current: Number.isFinite(current) && current > 0 ? current : 0,
    total: Number.isFinite(total) && total > 0 ? total : 0
  };
}

// What to call a recording or a task that was never given a name.
//
// 55 of 122 production recordings had no title — not because anything was lost,
// but because their TASK had none either: an uploaded file only gets a title if
// the user types one. The information was there all along in `source_url`
// (`file://19.05.2026 22.10.m4a`), and the task list already fell back to it.
// The library printed "Untitled recording" instead, which read as missing data.
//
// One helper so both views name things the same way.
function displayNameFor(name, sourceUrl) {
  const explicit = typeof name === "string" ? name.trim() : "";
  if (explicit) {
    return explicit;
  }
  const url = typeof sourceUrl === "string" ? sourceUrl.trim() : "";
  if (!url) {
    return "";
  }
  // An upload carries its filename in the pseudo-URL; that is the name the
  // user recognises, not the scheme.
  if (url.startsWith("file://")) {
    return decodeURIComponent(url.slice("file://".length)) || url;
  }
  return url;
}

function createRuntime(task) {
  const runningStep = findStep(task, "running");
  const failedStep = findStep(task, "failed");
  const enabledSteps = getEnabledSteps(task);
  const stepStatusByName = buildStepStatusMap(task);
  const transcribeProgress = readStageProgress(task, "transcribe");
  const summaryProgress = readStageProgress(task, "summary");
  return {
    id: String(task.id || ""),
    sourceUrl: String(task.source_url || ""),
    displayName: typeof task.source_title === "string" ? task.source_title.trim() : "",
    baseStatus: String(task.status || ""),
    awaitingStep: typeof task.awaiting_step === "string" ? task.awaiting_step : "",
    failureCode: parseFailureCode(task.failure_code),
    failureError: parseErrorMessage(task.error_message),
    queuePosition: parseQueuePosition(task.queue_position),
    queue: task.queue || null,
    capabilities: task.capabilities || {},
    diarizeEnabled: Boolean(task.options && task.options.diarize),
    enabledSteps,
    stepStatusByName,
    transcriptReady: Boolean(task.transcript_path),
    summaryExpected: enabledSteps.some((s) => s === "summarize_final" || s.startsWith("finalize:")),
    summaryReady:
      Boolean(task.summary_path) ||
      (Array.isArray(task.options && task.options.prompt_results) &&
        task.options.prompt_results.some((r) => r && r.status === "completed")),
    promptResults: Array.isArray(task.options && task.options.prompt_results)
      ? task.options.prompt_results
      : [],
    // Selected prompts in the order the user picked them, independent of
    // prompt_results (which is APPEND-ORDERED BY COMPLETION — driving tabs off
    // it would make them appear one by one and reorder as each finishes).
    // Diana's ask is that the tabs are visible from the moment the task is
    // created, so the tab strip follows this list and prompt_results only
    // supplies each tab's status.
    promptRefs: selectedPromptRefs((task.options || {})),
    redactedReady: Boolean(task.redacted_path),
    mediaReady: Boolean(task.media_path),
    // Set only on a library card: whether /player has anything to show. A task
    // card leaves it unset and follows mediaReady (vts-lzad).
    playerReady: typeof task.player_ready === "boolean" ? task.player_ready : undefined,
    // Set only on a library card: the recording it shows, which addresses its
    // content and its player (vts-lzad). A task card has none.
    recordingId: String(task.recording_id || ""),
    // The recording's tags, [{id, name}] sorted by the server (vts-qwcj).
    tags: tagList(task.tags),
    currentStepName: runningStep ? runningStep.name : failedStep ? failedStep.name : "",
    failedStepName: failedStep ? failedStep.name : "",
    currentStepStartedAt: runningStep ? parseIsoMs(runningStep.started_at) : null,
    taskStartedAt: computeTaskStartedAt(task),
    completedStepMs: computeCompletedStepMs(task),
    mediaPhase: "",
    llamaStatus: "idle",
    download: {
      phase: "",
      video: 0,
      audio: 0,
      hasVideo: false,
      hasAudio: false
    },
    transcribe: {
      current: transcribeProgress.current,
      total: transcribeProgress.total
    },
    segment: {
      current: 0,
      total: 0
    },
    // Only the `embeddings` step of diarization reports a total (it is ~98% of
    // the wall time); the others fire once with total 0 and read as running.
    diarize: {
      step: "",
      current: 0,
      total: 0,
      peak: 0
    },
    summary: {
      current: summaryProgress.current,
      total: summaryProgress.total
    },
    stats: parseTaskStats(task)
  };
}

function resolveActiveStep(runtime) {
  // A completed task is terminal: the last enabled step is the active one,
  // regardless of any leftover download flags from live SSE events watched
  // during the run (hasVideo/hasAudio persist on runtime and would otherwise
  // resolve back to "download" -> "step 1 of N" on the post-completion render).
  // specific status, not a group: `failed` must resolve to failedStepName below,
  // so isFinished() here would mis-resolve failed/canceled/archived tasks.
  if (runtime.baseStatus === "completed" && runtime.enabledSteps.length > 0) {
    return runtime.enabledSteps[runtime.enabledSteps.length - 1];
  }
  // awaiting_input is a real STOP with every step that has run already finished,
  // and no running step to point at. Like completed, it must NOT fall through to
  // the download heuristic below (a leftover SSE download flag would resolve the
  // label back to "download"/"extract_audio" — an early step — vts-h3u). Unlike
  // completed it has NOT run its whole enabled list (it paused at match_speakers,
  // which isn't even an enabled step), so resolve to the LAST FINISHED enabled
  // step rather than the last enabled one, which could be a not-yet-run finalize.
  if (statusPred.needsInput(runtime.baseStatus)) {
    for (let i = runtime.enabledSteps.length - 1; i >= 0; i--) {
      if (isStepFinishedStatus(runtime.stepStatusByName[runtime.enabledSteps[i]] || "")) {
        return runtime.enabledSteps[i];
      }
    }
    return "";
  }
  if (runtime.currentStepName && runtime.enabledSteps.includes(runtime.currentStepName)) {
    return runtime.currentStepName;
  }
  const runningFromSnapshot = runtime.enabledSteps.find((step) => runtime.stepStatusByName[step] === "running");
  if (runningFromSnapshot) {
    return runningFromSnapshot;
  }
  if (runtime.mediaPhase || runtime.download.hasVideo || runtime.download.hasAudio) {
    return "download";
  }
  if (runtime.failedStepName) {
    return runtime.failedStepName;
  }
  const failedFromSnapshot = runtime.enabledSteps.find((step) => runtime.stepStatusByName[step] === "failed");
  if (failedFromSnapshot) {
    return failedFromSnapshot;
  }
  // specific status, not a group: resolving the first incomplete step is a
  // running-only fallback. A `waiting` task must fall through to "" so the
  // overall bar counts only finished-step weight (vts-qzl); isActive() here
  // would add partial active-step weight and change what `waiting` renders.
  if (runtime.baseStatus === "running") {
    const firstIncomplete = runtime.enabledSteps.find(
      (step) => !isStepFinishedStatus(runtime.stepStatusByName[step] || "")
    );
    if (firstIncomplete) {
      return firstIncomplete;
    }
  }
  // specific status, not a group: isPending() also covers `waiting`, which must
  // NOT snap back to step 1 (vts-qzl).
  if (runtime.baseStatus === "queued" && runtime.enabledSteps.length > 0) {
    return runtime.enabledSteps[0];
  }
  return "";
}

function computeActiveStepLocalProgress(runtime, active) {
  let value = 0;
  let indeterminate = false;
  let textOverride = "";

  if (active === "download") {
    const phase = runtime.download.phase;
    if (runtime.mediaPhase === "merge" || runtime.mediaPhase === "postprocess") {
      value = 0.92;
      indeterminate = true;
    } else if (runtime.download.hasVideo && runtime.download.hasAudio) {
      if (phase === "video") {
        value = runtime.download.video * 0.5;
      } else if (phase === "audio") {
        value = 0.5 + runtime.download.audio * 0.5;
      } else {
        value = Math.max(runtime.download.video * 0.5, 0.5 + runtime.download.audio * 0.5);
      }
    } else if (runtime.download.hasVideo) {
      value = runtime.download.video * 0.5;
    } else if (runtime.download.hasAudio) {
      value = runtime.download.audio;
    } else {
      indeterminate = true;
    }
  } else if (active === "transcribe_segments") {
    if (runtime.transcribe.total > 0) {
      value = normalizeProgress(runtime.transcribe.current / runtime.transcribe.total);
    }
    // else: value = 0, indeterminate = false → показываем 0% пока не получен total
  } else if (active === "segment_audio") {
    if (runtime.segment.total > 0) {
      const current = Math.max(0, Math.min(runtime.segment.current, runtime.segment.total));
      value = normalizeProgress(current / runtime.segment.total);
      textOverride = `${current}/${runtime.segment.total}`;
    }
    // else: value = 0, indeterminate = false → показываем 0% пока не получен total
  } else if (active === "diarize") {
    // A percentage only during the embeddings pass, which dominates the step.
    // The brief segmentation/counting phases carry no total, so they show as
    // running rather than snapping the bar back to 0%.
    if (runtime.diarize.step === "embeddings" && runtime.diarize.total > 0) {
      const current = Math.max(0, Math.min(runtime.diarize.current, runtime.diarize.total));
      value = normalizeProgress(current / runtime.diarize.total);
      textOverride = `${current}/${runtime.diarize.total}`;
    } else if (runtime.diarize.peak > 0) {
      // A phase after the embeddings pass (clustering) carries no total
      // either. Holding what embeddings reached keeps the bar from falling
      // back — with diarization now weighted like transcription, that fall
      // was half the overall bar.
      value = runtime.diarize.peak;
    } else {
      indeterminate = true;
    }
  } else if (active === "summarize_windows") {
    if (runtime.summary.total > 1) {
      const totalWindows = runtime.summary.total - 1;
      const currentWindows = Math.max(0, Math.min(runtime.summary.current, totalWindows));
      value = normalizeProgress(currentWindows / totalWindows);
      textOverride = `${currentWindows}/${totalWindows}`;
    }
    // else: value = 0, indeterminate = false → показываем 0% пока не получен total
  } else if (active === "summarize_final" || active.startsWith("finalize:")) {
    const finalStatus = runtime.stepStatusByName[active] || "";
    if (finalStatus === "completed") {
      value = 1;
    } else {
      value = 0;
      indeterminate = true;
    }
  } else if (active === "prepare_llama_model") {
    if (runtime.llamaStatus === "ready") {
      value = 1;
    } else {
      indeterminate = true;
    }
  } else {
    indeterminate = true;
  }

  return { value, indeterminate, textOverride };
}

function computeLocalStepProgress(runtime) {
  // Each branch below renders a DIFFERENT string ("100%" / failed / queue
  // position), so these are per-status renders, not a group question:
  // isFinished()/isPending() would collapse distinct outputs.
  if (runtime.baseStatus === "completed") {
    return { value: 1, indeterminate: false, text: "100%" };
  }
  if (runtime.baseStatus === "failed") {
    return { value: 1, indeterminate: false, text: t("progress.failed") };
  }
  // specific status, not a group: `waiting` (also pending) is handled below.
  if (runtime.baseStatus === "queued") {
    if (runtime.queuePosition) {
      return { value: 0, indeterminate: false, text: t("progress.queue_pos", { position: runtime.queuePosition }) };
    }
    return { value: 0, indeterminate: false, text: t("progress.queued") };
  }

  // awaiting_input is a real STOP, not an active step: shows_progress is false
  // server-side. Rendering the indeterminate "working" runner (the !active
  // fallback below) made a paused-for-review task look like it was still
  // processing (vts-552). Show a steady, non-animated bar with the status label
  // instead — the work that ran is done; it is now waiting on the human.
  if (statusPred.needsInput(runtime.baseStatus)) {
    return { value: 0, indeterminate: false, text: t("status.awaiting_input") };
  }

  const active = resolveActiveStep(runtime);
  // `waiting` = partially processed, the active step is queued in a lane for a
  // slot. Show real progress (completed steps count) with a "waiting: <lane>"
  // label on the active step, NOT a queued 0% (regression from VOS-85).
  if (runtime.baseStatus === "waiting") {
    const laneText = runtime.queue
      ? t("progress.waiting_lane", { queue: t(`queue.${runtime.queue}`) })
      : t("status.waiting");
    return { value: 0.05, indeterminate: true, text: laneText };
  }
  if (!active) {
    return { value: 0.05, indeterminate: true, text: t("progress.working") };
  }
  const local = computeActiveStepLocalProgress(runtime, active);
  const normalizedValue = normalizeProgress(local.value);
  const displayValue = local.indeterminate ? Math.max(0.05, normalizedValue) : normalizedValue;
  if (local.textOverride) {
    return { value: displayValue, indeterminate: local.indeterminate, text: local.textOverride };
  }
  if (local.indeterminate) {
    return { value: displayValue, indeterminate: true, text: t("progress.working") };
  }
  return { value: displayValue, indeterminate: false, text: `${Math.round(displayValue * 100)}%` };
}

function computeOverallProgress(runtime) {
  // Per-status renders, not a group question — see computeLocalStepProgress.
  if (runtime.baseStatus === "completed") {
    return { value: 1, indeterminate: false, text: "100%" };
  }
  if (runtime.baseStatus === "failed") {
    return { value: 1, indeterminate: false, text: t("progress.failed") };
  }
  // specific status, not a group: `waiting` must fall through to the per-step
  // computation below (vts-qzl), so isPending() here would regress it.
  if (runtime.baseStatus === "queued") {
    if (runtime.queuePosition) {
      return { value: 0, indeterminate: false, text: t("progress.queue_pos", { position: runtime.queuePosition }) };
    }
    return { value: 0, indeterminate: false, text: t("progress.queued") };
  }

  // `waiting` falls through to the normal per-step computation below so the
  // overall bar reflects the steps already completed, not a queued 0%.
  const active = resolveActiveStep(runtime);
  const local = computeActiveStepLocalProgress(runtime, active);
  const totalWeight = getTotalEnabledWeight(runtime);
  if (!(totalWeight > 0)) {
    return { value: 0.05, indeterminate: true, text: t("progress.working") };
  }

  let doneWeight = 0;
  runtime.enabledSteps.forEach((stepName) => {
    const status = runtime.stepStatusByName[stepName] || "";
    if (isStepFinishedStatus(status)) {
      doneWeight += getStepWeight(runtime, stepName);
    }
  });

  const activeStatus = active ? runtime.stepStatusByName[active] || "" : "";
  if (active && runtime.enabledSteps.includes(active) && !isStepFinishedStatus(activeStatus)) {
    const activeWeight = getStepWeight(runtime, active);
    const localValue = local.indeterminate ? Math.max(0.05, local.value) : local.value;
    doneWeight += activeWeight * normalizeProgress(localValue);
  }

  const overall = normalizeProgress(doneWeight / totalWeight);
  return { value: overall, indeterminate: false, text: `${Math.round(overall * 100)}%` };
}

function setTaskStatusAppearance(statusEl, status, queuePosition = null, queue = null) {
  if (status === "waiting") {
    if (queue && queuePosition) {
      statusEl.textContent = t("status.waiting_pos", { queue: t(`queue.${queue}`), position: queuePosition });
    } else if (queue) {
      // Lane known but position not yet fetched (SSE waiting event carries the
      // lane, the per-lane position arrives on the next task-list refresh).
      statusEl.textContent = t("progress.waiting_lane", { queue: t(`queue.${queue}`) });
    } else {
      statusEl.textContent = t("status.waiting");
    }
  } else if (status === "queued" && queuePosition) {
    statusEl.textContent = t("status.queued_pos", { position: queuePosition });
  } else {
    statusEl.textContent = statusText(status);
  }
  statusEl.className = "task-status";
  statusEl.classList.add(`status-${status}`);
}

function enterTitleEdit(taskEl) {
  const runtime = taskEl._runtime;
  const elements = taskEl._elements;
  if (!runtime || !elements) return;
  const isUpload = typeof runtime.sourceUrl === "string" && runtime.sourceUrl.startsWith("file://");
  const uploadName = isUpload ? runtime.sourceUrl.slice("file://".length) : "";
  const prefill = runtime.displayName || uploadName || runtime.sourceUrl || "";
  taskEl._editingTitle = true;
  elements.linkEl.classList.add("hidden");
  elements.editNameBtn.classList.add("hidden");
  if (elements.expiredEl) elements.expiredEl.classList.add("hidden");
  elements.nameEditWrap.classList.remove("hidden");
  elements.nameInput.value = prefill;
  elements.nameInput.disabled = false;
  elements.nameOkBtn.disabled = false;
  elements.nameInput.focus();
  elements.nameInput.select();
}

function cancelTitleEdit(taskEl) {
  const elements = taskEl._elements;
  if (!elements) return;
  taskEl._editingTitle = false;
  elements.nameEditWrap.classList.add("hidden");
  elements.linkEl.classList.remove("hidden");
  elements.editNameBtn.classList.remove("hidden");
  renderTaskTitle(taskEl);
}

async function commitTitleEdit(taskEl) {
  const runtime = taskEl._runtime;
  const elements = taskEl._elements;
  if (!runtime || !elements) return;
  const value = elements.nameInput.value.trim();
  elements.nameOkBtn.disabled = true;
  elements.nameInput.disabled = true;
  try {
    const updated = await api(`/api/tasks/${encodeURIComponent(runtime.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ display_name: value }),
    });
    runtime.displayName = typeof updated.source_title === "string" ? updated.source_title.trim() : "";
    taskEl._editingTitle = false;
    elements.nameEditWrap.classList.add("hidden");
    elements.linkEl.classList.remove("hidden");
    elements.editNameBtn.classList.remove("hidden");
    renderTaskTitle(taskEl);
  } catch (err) {
    // Keep the editor open so the user can retry or cancel.
    elements.nameInput.disabled = false;
    elements.nameOkBtn.disabled = false;
    elements.nameInput.focus();
    console.error("rename failed", err);
  }
}

function renderTaskTitle(taskEl) {
  if (taskEl._editingTitle) {
    return;  // don't repaint the title while the user is editing it
  }
  const runtime = taskEl._runtime;
  const elements = taskEl._elements;
  const hasName = Boolean(runtime.displayName);
  const isUpload = typeof runtime.sourceUrl === "string" && runtime.sourceUrl.startsWith("file://");
  const uploadName = isUpload ? runtime.sourceUrl.slice("file://".length) : "";
  // Our local player works for uploads AND downloaded-by-link tasks alike:
  // _find_media_file just checks for the media file on disk. When the media is
  // gone (TTL / archive / not-yet-downloaded), there's nothing to play — the
  // name goes unclickable + "expired", matching what uploads already did.
  const mediaReady = Boolean(runtime.mediaReady);
  // A library card's player also opens without media: the page then shows the
  // recording's transcript, which archiving keeps (vts-lzad).
  const playerReady = typeof runtime.playerReady === "boolean" ? runtime.playerReady : mediaReady;
  // A library card opens the player by its recording, which /player/{id}
  // accepts and which outlives the task (vts-lzad).
  const playerHref = buildPath(`/player/${encodeURIComponent(cardRecordingId(taskEl) || runtime.id)}`);

  const linkLabel = hasName ? runtime.displayName : (isUpload ? uploadName : runtime.sourceUrl);
  // Into the inner span, NOT the anchor: the anchor also holds the player glyph,
  // and assigning textContent to it would delete that glyph on every render.
  const linkTextEl = elements.linkEl.querySelector(".task-link-text");
  if (linkTextEl) linkTextEl.textContent = linkLabel;
  else elements.linkEl.textContent = linkLabel;
  if (playerReady) {
    elements.linkEl.href = playerHref;
    elements.linkEl.target = "_blank";
    elements.linkEl.rel = "noopener";
    elements.linkEl.classList.remove("expired");
    elements.linkEl.setAttribute("data-tooltip", t("tasks.open_player"));
  } else {
    elements.linkEl.removeAttribute("href");
    elements.linkEl.removeAttribute("target");
    elements.linkEl.removeAttribute("rel");
    elements.linkEl.classList.add("expired");
    // Without media the name is not a link, so "open the transcript player" is
    // a promise the card cannot keep — it was still offering it on hover, on an
    // element nothing happens when you click. applyI18n sets this attribute
    // from data-i18n-title on every render, so it has to be removed HERE rather
    // than in the markup; the meta line now carries "media deleted" instead.
    elements.linkEl.removeAttribute("data-tooltip");
  }

  // The player lives in the task menu (redesign v2). It used to be an icon next
  // to the title for discoverability (vts-at8); the design moved it into the
  // menu, where it gets a readable label instead of a bare glyph — the same
  // trade the other five actions made.
  if (elements.playerBtn) {
    if (playerReady) {
      elements.playerBtn.href = playerHref;
      elements.playerBtn.classList.remove("hidden");
    } else {
      elements.playerBtn.removeAttribute("href");
      elements.playerBtn.classList.add("hidden");
    }
  }

  // The glyph inside the title marks the name as playable — shown on exactly the
  // same condition that makes the name a link at all.
  elements.linkEl.querySelector(".player-glyph")?.classList.toggle("hidden", !playerReady);

  if (elements.expiredEl) {
    // "Media deleted" only for a task that FINISHED and no longer has its file.
    // Keyed on mediaReady alone it also fired on a task that is still running —
    // one that has not downloaded its media YET was told the media was deleted
    // (reported: the note hung on a freshly created task). A running task simply
    // has nothing to say here, so it says nothing, and the note appears if and
    // when the retention policy actually prunes the file.
    // Never on a recording: "deleted" claims something WAS there and went
    // away, while a recording that has no media usually never had any of its
    // own. Saying it on every library row was simply false.
    const isRecording = taskEl.dataset.cardKind === "recording";
    const mediaPruned = !isRecording && !mediaReady
      && statusPred.isFinished(runtime.baseStatus);
    elements.expiredEl.classList.toggle("hidden", !mediaPruned);
  }

  // The source line under the title: for link tasks, the ORIGINAL url as a
  // real clickable link (shown always, so the original is always reachable
  // even when the name now points at our player). For uploads there is no
  // original url — show the filename as plain text, and only when a custom
  // display name is set (otherwise the name IS the filename).
  const sourceEl = elements.sourceEl;
  if (isUpload) {
    sourceEl.textContent = uploadName;
    sourceEl.removeAttribute("href");
    sourceEl.classList.toggle("hidden", !hasName);
  } else {
    sourceEl.textContent = runtime.sourceUrl;
    if (isHttpUrl(runtime.sourceUrl)) {
      sourceEl.href = runtime.sourceUrl;
      sourceEl.target = "_blank";
      sourceEl.rel = "noopener noreferrer";
    } else {
      sourceEl.removeAttribute("href");
    }
    sourceEl.classList.remove("hidden");
  }
}

function renderTaskRuntime(taskEl) {
  if (!taskEl || !taskEl._runtime || !taskEl._elements) {
    return;
  }
  const runtime = taskEl._runtime;
  const elements = taskEl._elements;

  renderTaskTitle(taskEl);
  renderTaskStats(taskEl);
  // Re-rendered on every runtime refresh (which is what a task update triggers),
  // so the chips appear as each artefact lands rather than only on reload.
  renderTaskSizes(taskEl);
  setTaskStatusAppearance(elements.statusEl, runtime.baseStatus, runtime.queuePosition, runtime.queue);
  // The status also drives the card itself (redesign v2): a coloured left edge
  // and the dot in the header row. Carried as a class on the card so the CSS
  // owns the mapping — the pill's own class is scoped to the pill.
  for (const cls of Array.from(taskEl.classList)) {
    if (cls.startsWith("status-")) taskEl.classList.remove(cls);
  }
  taskEl.classList.add(`status-${runtime.baseStatus}`);
  const canPause = statusPred.canPause(runtime.baseStatus);
  const canResume = statusPred.canResume(runtime.baseStatus);
  const canRestartSummary = statusPred.canRestartSummary(runtime);
  const canRestartFinalSummary = statusPred.canRestartFinalSummary(runtime);
  const canArchive = statusPred.canArchive(runtime.baseStatus);
  // A single toggle (redesign v2): canPause and canResume are mutually exclusive,
  // so a second button was always present-but-dead. When neither applies —
  // a completed or failed task — no control is shown at all rather than a
  // disabled one, which reads as "temporarily unavailable" and is misleading.
  elements.pauseBtn.classList.toggle("hidden", !canPause);
  elements.resumeBtn.classList.toggle("hidden", !canResume);
  elements.pauseBtn.disabled = !canPause;
  elements.resumeBtn.disabled = !canResume;
  if (elements.resolveVoicesBtn) {
    // Show when the task is paused at match_speakers awaiting input, OR when the
    // backend reports the task can (re)resolve speakers regardless of status —
    // e.g. editing bindings on a completed task (vts-552). Only one awaiting_step
    // dispatches today (match_speakers); a future step would need its own dialog.
    const paused = statusPred.needsInput(runtime.baseStatus) && runtime.awaitingStep === "match_speakers";
    const canResolve = Boolean(runtime.capabilities && runtime.capabilities.can_resolve_speakers);
    const showResolve = paused || canResolve;
    elements.resolveVoicesBtn.classList.toggle("hidden", !showResolve);
    elements.resolveVoicesBtn.disabled = !showResolve;
  }
  if (elements.restartSummaryBtn) {
    elements.restartSummaryBtn.disabled = !canRestartSummary;
  }
  if (elements.restartSummaryFinalBtn) {
    elements.restartSummaryFinalBtn.disabled = !canRestartFinalSummary;
  }
  if (elements.downloadMediaBtn) {
    elements.downloadMediaBtn.disabled = !runtime.mediaReady;
  }
  if (elements.archiveBtn) {
    elements.archiveBtn.disabled = !canArchive;
  }
  const canOpenTranscript = runtime.transcriptReady;
  elements.transcriptTabBtn.disabled = !canOpenTranscript;
  elements.transcriptTabBtn.title = canOpenTranscript ? t("tab.transcript") : t("tab.transcript_pending");
  elements.transcriptTabBtn.setAttribute("aria-label", elements.transcriptTabBtn.title);
  const canOpenSummary = runtime.summaryReady;
  elements.summaryTabBtn.disabled = !canOpenSummary;
  elements.summaryTabBtn.title = canOpenSummary ? t("tab.summary") : t("tab.summary_pending");
  elements.summaryTabBtn.setAttribute("aria-label", elements.summaryTabBtn.title);
  if (elements.redactedTabBtn) {
    const canOpenRedacted = runtime.redactedReady;
    elements.redactedTabBtn.disabled = !canOpenRedacted;
    elements.redactedTabBtn.title = canOpenRedacted ? t("tab.redacted") : t("tab.redacted_pending");
    elements.redactedTabBtn.setAttribute("aria-label", elements.redactedTabBtn.title);
  }
  // BEFORE ensureActiveTabSelection: that call picks a fallback tab when the
  // active one is disabled, so the prompt tabs have to exist and carry their
  // enabled state by then, or a task whose only ready result is a user prompt
  // would fall back past it.
  syncPromptTabs(taskEl, taskEl.dataset.taskId || "");
  ensureActiveTabSelection(taskEl);

  // specific status, not a group: only a running task's elapsed timer ticks;
  // a waiting task is not executing, so it must keep a blank runtime.
  //
  // Work time = sum of finished steps' durations + the current step's live
  // elapsed. This deliberately excludes idle gaps between steps (pause /
  // awaiting input), so it matches the backend's processing_seconds and never
  // counts pause time as work. (The old code showed now - firstStepStart,
  // which ballooned across long pauses.)
  if (runtime.baseStatus === "running") {
    let elapsedMs = runtime.completedStepMs || 0;
    if (runtime.currentStepStartedAt) {
      const currentStepMs = Date.now() - runtime.currentStepStartedAt;
      if (currentStepMs > 0) {
        elapsedMs += currentStepMs;
      }
    }
    elements.taskRuntimeEl.textContent = formatDuration(elapsedMs / 1000);
  } else {
    // A FINISHED task keeps its number: "how long did this take" is a question
    // the user asks after the fact, and blanking the column the moment a task
    // completed threw that away (Victor, 2026-08-18). Prefer the backend's
    // processing_seconds — it is the authoritative total and, unlike the live
    // sum, survives a page reload with no steps loaded. Fall back to the summed
    // step durations for a task whose stats predate that field.
    const finalSeconds = Number.isInteger(runtime.stats?.processingSeconds)
      && runtime.stats.processingSeconds > 0
        ? runtime.stats.processingSeconds
        : (runtime.completedStepMs || 0) / 1000;
    // Still blank for a task that never ran (queued, or cancelled before its
    // first step): a 00:00 there reads as "took no time" rather than "no time
    // to report".
    elements.taskRuntimeEl.textContent =
      finalSeconds > 0 ? formatDuration(finalSeconds) : "";
  }

  const activeStep = resolveActiveStep(runtime);
  const stepIndex = runtime.enabledSteps.indexOf(activeStep) + 1;
  const normalizedIndex = Math.max(stepIndex, 1);
  if (activeStep) {
    elements.stepLabelEl.textContent = t("step.line", {
      index: normalizedIndex,
      total: runtime.enabledSteps.length,
      step: stepText(activeStep)
    });
  } else {
    elements.stepLabelEl.textContent = t("step.waiting", { total: runtime.enabledSteps.length });
  }

  // specific status, not a group: step stopwatch runs only while executing.
  if (runtime.baseStatus === "running" && runtime.currentStepStartedAt) {
    const elapsed = (Date.now() - runtime.currentStepStartedAt) / 1000;
    elements.stepTimeEl.textContent = formatDuration(elapsed);
  } else {
    elements.stepTimeEl.textContent = "-";
  }

  const overallProgress = computeOverallProgress(runtime);
  elements.overallProgressWrap.classList.toggle("indeterminate", overallProgress.indeterminate);
  elements.overallProgressFill.style.width = `${Math.round(overallProgress.value * 100)}%`;
  elements.overallProgressText.textContent = overallProgress.text;
  elements.overallProgressWrap.setAttribute("aria-valuenow", String(Math.round(overallProgress.value * 100)));

  const localProgress = computeLocalStepProgress(runtime);
  elements.localProgressWrap.classList.toggle("indeterminate", localProgress.indeterminate);
  elements.localProgressFill.style.width = `${Math.round(localProgress.value * 100)}%`;
  elements.localProgressText.textContent = localProgress.text;
  elements.localProgressWrap.setAttribute("aria-valuenow", String(Math.round(localProgress.value * 100)));

  const taskMessage = resolveTaskMessage(runtime);
  if (elements.messageEl) {
    elements.messageEl.textContent = taskMessage;
    elements.messageEl.classList.toggle("hidden", !taskMessage);
  }
}

function renderTaskCard(task, options = {}) {
  // `kind` says whether this card is a recording (the base object) or a task
  // (a recording plus a running job).
  const node = taskTemplate.content.cloneNode(true);
  const root = node.querySelector(".task");
  const body = node.querySelector(".task-body");
  const toggleBtn = root.querySelector(".toggle-btn");
  const taskRightTop = root.querySelector(".task-right-top");
  const toolbarWrap = root.querySelector(".task-toolbar-wrap");
  const toolbarScroll = root.querySelector(".task-right-bottom");
  const pauseBtn = root.querySelector(".pause-btn");
  const resumeBtn = root.querySelector(".resume-btn");
  const resolveVoicesBtn = root.querySelector(".resolve-voices-btn");
  const speakerRegistryLink = root.querySelector(".speaker-box-registry-btn");
  const taskMenuBtn = root.querySelector(".task-menu-btn");
  const taskMenu = root.querySelector(".task-menu");
  const taskAboutBtn = root.querySelector(".task-about-btn");
  const restartSummaryBtn = root.querySelector(".restart-summary-btn");
  const restartSummaryMenu = root.querySelector(".restart-summary-menu");
  const restartSummaryFullBtn = root.querySelector(".restart-summary-full-btn");
  const restartSummaryFinalBtn = root.querySelector(".restart-summary-final-btn");
  const downloadMediaBtn = root.querySelector(".download-media-btn");
  const archiveBtn = root.querySelector(".archive-btn");
  const deleteBtn = root.querySelector(".delete-btn");
  const transcriptPre = root.querySelector(".tab-content.transcript");
  const summaryPre = root.querySelector(".tab-content.summary");
  const redactedPre = root.querySelector(".tab-content.redacted");
  const logPre = root.querySelector(".tab-content.log");
  const transcriptTabBtn = root.querySelector('.tab-btn[data-tab="transcript"]');
  const summaryTabBtn = root.querySelector('.tab-btn[data-tab="summary"]');
  const redactedTabBtn = root.querySelector('.tab-btn[data-tab="redacted"]');
  const copyTabBtn = root.querySelector(".tab-copy-btn");
  const saveTabBtn = root.querySelector(".tab-save-btn");
  const subtitlesTabBtn = root.querySelector(".tab-subtitles-btn");
  const shareTabBtn = root.querySelector(".tab-share-btn");

  applyI18n(root);

  root.dataset.taskId = task.id;
  root.dataset.createdAt = task.created_at;
  transcriptPre.textContent = t("tab.prompt_transcript");
  summaryPre.textContent = t("tab.prompt_summary");
  if (redactedPre) {
    redactedPre.textContent = t("tab.prompt_redacted");
  }
  logPre.textContent = t("tab.prompt_log");

  pauseBtn.setAttribute("data-tooltip", t("action.pause"));
  pauseBtn.setAttribute("aria-label", t("action.pause"));
  resumeBtn.setAttribute("data-tooltip", t("action.resume"));
  resumeBtn.setAttribute("aria-label", t("action.resume"));
  if (resolveVoicesBtn) {
    resolveVoicesBtn.setAttribute("data-tooltip", t("action.resolve_voices"));
    resolveVoicesBtn.setAttribute("aria-label", t("action.resolve_voices"));
  }
  if (restartSummaryBtn) {
    restartSummaryBtn.setAttribute("data-tooltip", t("action.restart_summary"));
    restartSummaryBtn.setAttribute("aria-label", t("action.restart_summary"));
  }
  // No textContent here: these rows are two-line (<b> + <span>) and their labels
  // come from data-i18n, so assigning textContent would delete both children —
  // the same trap data-i18n has with icon buttons.
  if (restartSummaryFullBtn) {
    restartSummaryFullBtn.setAttribute("data-tooltip", t("action.restart_summary_full_tooltip"));
  }
  if (restartSummaryFinalBtn) {
    restartSummaryFinalBtn.setAttribute("data-tooltip", t("action.restart_summary_final_tooltip"));
  }
  if (downloadMediaBtn) {
    downloadMediaBtn.setAttribute("data-tooltip", t("action.download_media"));
    downloadMediaBtn.setAttribute("aria-label", t("action.download_media"));
  }
  if (archiveBtn) {
    archiveBtn.setAttribute("data-tooltip", t("action.archive"));
    archiveBtn.setAttribute("aria-label", t("action.archive"));
  }
  deleteBtn.setAttribute("data-tooltip", t("action.delete"));
  deleteBtn.setAttribute("aria-label", t("action.delete"));
  toggleBtn.setAttribute("data-tooltip", t("action.expand"));
  toggleBtn.setAttribute("aria-label", t("action.expand"));

  root.querySelectorAll(".tab-btn").forEach((btn) => {
    const tabName = String(btn.dataset.tab || "");
    // Prompt tabs are labelled with the user's own prompt name by
    // syncPromptTabs and have no `tab.*` key; the fallback here is the raw tab
    // name, so relabelling one would replace "Протокол" with "prompt_user-<id>".
    if (isPromptTabName(tabName)) {
      return;
    }
    const tabLabel = t(`tab.${tabName}`);
    btn.textContent = tabLabel === `tab.${tabName}` ? tabName : tabLabel;
  });

  const doToggle = () => {
    body.classList.toggle("hidden");
    const expanded = !body.classList.contains("hidden");
    toggleBtn.classList.toggle("expanded", expanded);
    const label = expanded ? t("action.collapse") : t("action.expand");
    toggleBtn.title = label;
    toggleBtn.setAttribute("aria-label", label);
    if (expanded) {
      const activeTab = ensureActiveTabSelection(root);
      if (activeTab) {
        void activateTaskTab(root, task.id, activeTab);
      }
      // First expand only: /speaker-matches is a real request and most cards are
      // never opened. An EMPTY result does not count as loaded — a card expanded
      // while diarization is still running gets [] and must retry later, or the
      // panel would stay empty for the life of the page.
      // Speakers belong to the task. A detached library card has none to ask:
      // its task.id is the recording's, and the request would only 404.
      const hasTask = root.dataset.cardKind !== "recording" || Boolean(root.dataset.sourceTaskId);
      if (hasTask && (!root._speakerRows || !root._speakerRows.length)) {
        void loadSpeakerPanel(root, task.id);
      } else if (hasTask) {
        renderSpeakerPanel(root, task.id);
      }
    } else {
      stopLogPolling(root);
    }
  };
  taskRightTop.addEventListener("click", doToggle);
  toggleBtn.addEventListener("click", (e) => { e.stopPropagation(); doToggle(); });
  if (toolbarWrap && toolbarScroll) {
    const updateFade = () => {
      const atEnd = toolbarScroll.scrollLeft + toolbarScroll.clientWidth >= toolbarScroll.scrollWidth - 1;
      toolbarWrap.classList.toggle("scrolled-end", atEnd);
    };
    toolbarScroll.addEventListener("scroll", updateFade, { passive: true });
    updateFade();
  }
  pauseBtn.addEventListener("click", () => pauseTask(task.id));
  resumeBtn.addEventListener("click", () => resumeTask(task.id));
  if (resolveVoicesBtn) {
    resolveVoicesBtn.addEventListener("click", () => {
      // Read live runtime at click time: paused === awaiting_input drives
      // "Save & continue" visibility. (Per-speaker duration now comes from
      // each row's own diarized seconds, not media length — vts-552.)
      const rt = root._runtime;
      const paused = Boolean(rt && rt.baseStatus === "awaiting_input");
      openVoiceDialog(task.id, paused);
    });
  }
  if (taskMenuBtn && taskMenu) {
    taskMenuBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const isOpen = taskMenu.classList.contains("open");
      closeAllMenus();
      if (!isOpen) {
        // No coordinates here any more: the panel is positioned by CSS against
        // .btn-menu-wrapper, so it scrolls with the card instead of hanging in
        // the viewport.
        taskMenu.classList.add("open");
      }
      taskMenuBtn.setAttribute("aria-expanded", String(!isOpen));
      // The card must paint above its neighbours while its menu is open.
      root.classList.toggle("menu-open", !isOpen);
    });
    // Every entry either opens a dialog or acts immediately, so the menu closes
    // on any click inside it — except Restart, which swaps in its own panel.
    taskMenu.addEventListener("click", (e) => {
      if (e.target instanceof Element && e.target.closest(".restart-summary-btn")) return;
      taskMenu.classList.remove("open");
      taskMenuBtn.setAttribute("aria-expanded", "false");
      root.classList.remove("menu-open");
    });
  }
  if (speakerRegistryLink) {
    speakerRegistryLink.addEventListener("click", () => {
      document.getElementById("speaker-registry-btn")?.click();
    });
  }
  // Back to the main menu rather than out of it: closing the sub-panel used to
  // drop the user out of the kebab entirely, so returning meant reopening it and
  // finding the row again.
  root.querySelector(".restart-summary-back-btn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    restartSummaryMenu?.classList.remove("open");
    taskMenu?.classList.add("open");
  });
  if (taskAboutBtn) {
    taskAboutBtn.addEventListener("click", () => {
      // A recording gets its own dialog: the task one is about a RUN.
      const rec = root._recording;
      if (rec) {
        void openRecordingAboutDialog(rec);
        return;
      }
      openTaskAboutDialog(task);
    });
  }
  if (restartSummaryBtn && restartSummaryMenu) {
    restartSummaryBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const isOpen = restartSummaryMenu.classList.contains("open");
      // Closes the kebab too: the trigger is inside it, and leaving both open
      // would stack two panels on top of each other.
      document.querySelectorAll(".btn-menu.open").forEach((m) => m.classList.remove("open"));
      if (!isOpen) {
        // Shares the kebab's wrapper, so CSS puts it where the first panel was.
        restartSummaryMenu.classList.add("open");
      }
    });
  }
  if (restartSummaryFullBtn) {
    restartSummaryFullBtn.addEventListener("click", () => {
      restartSummaryMenu && restartSummaryMenu.classList.remove("open");
      restartSummary(task.id, "full");
    });
  }
  if (restartSummaryFinalBtn) {
    restartSummaryFinalBtn.addEventListener("click", () => {
      restartSummaryMenu && restartSummaryMenu.classList.remove("open");
      openRestartFinalDialog(task);
    });
  }
  if (downloadMediaBtn) {
    downloadMediaBtn.addEventListener("click", () => downloadMedia(task.id, task.source_title, downloadMediaBtn));
  }
  if (archiveBtn) {
    archiveBtn.addEventListener("click", () => archiveTask(task.id));
  }
  deleteBtn.addEventListener("click", () => removeTask(task.id));
  if (copyTabBtn) {
    copyTabBtn.addEventListener("click", async () => {
      await copyActiveTabContent(root, task.id);
    });
  }
  if (saveTabBtn) {
    saveTabBtn.addEventListener("click", async () => {
      await saveActiveTabContent(root, task.id);
    });
  }
  if (subtitlesTabBtn) {
    subtitlesTabBtn.addEventListener("click", async () => {
      await toggleSubtitlesView(root, task.id);
    });
  }
  if (shareTabBtn) {
    shareTabBtn.addEventListener("click", () => {
      openShareDialog(root, task.id);
    });
  }

  root.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (btn.disabled) {
        return;
      }
      await activateTaskTab(root, task.id, String(btn.dataset.tab || ""));
    });
  });

  root._elements = {
    linkEl: root.querySelector(".task-link"),
    playerBtn: root.querySelector(".task-player-btn"),
    expiredEl: root.querySelector(".task-expired"),
    sourceEl: root.querySelector(".task-source"),
    statsEl: root.querySelector(".task-stats"),
    sizeRowEl: root.querySelector(".task-size-row"),
    // Same node: the stats are plain text in the meta row now, not a pill with
    // an icon and a separate label span.
    statsTextEl: root.querySelector(".task-stats-text"),
    editNameBtn: root.querySelector(".task-edit-name-btn"),
    nameEditWrap: root.querySelector(".task-name-edit"),
    nameInput: root.querySelector(".task-name-input"),
    nameOkBtn: root.querySelector(".task-name-ok-btn"),
    nameCancelBtn: root.querySelector(".task-name-cancel-btn"),
    statusEl: root.querySelector(".task-status"),
    taskRuntimeEl: root.querySelector(".task-runtime"),
    pauseBtn,
    resumeBtn,
    resolveVoicesBtn,
    restartSummaryBtn,
    restartSummaryMenu,
    restartSummaryFinalBtn,
    downloadMediaBtn,
    archiveBtn,
    transcriptTabBtn,
    summaryTabBtn,
    redactedTabBtn,
    copyTabBtn,
    saveTabBtn,
    transcriptPanel: transcriptPre,
    summaryPanel: summaryPre,
    redactedPanel: redactedPre,
    logPanel: logPre,
    stepLabelEl: root.querySelector(".step-label"),
    stepTimeEl: root.querySelector(".step-time"),
    overallProgressWrap: root.querySelector(".overall-progress"),
    overallProgressFill: root.querySelector(".overall-progress .step-progress-fill"),
    overallProgressText: root.querySelector(".overall-progress .step-progress-text"),
    localProgressWrap: root.querySelector(".local-progress"),
    localProgressFill: root.querySelector(".local-progress .step-progress-fill"),
    localProgressText: root.querySelector(".local-progress .step-progress-text"),
    messageEl: root.querySelector(".task-message")
  };
  root._runtime = createRuntime(task);
  const _els = root._elements;
  _els.editNameBtn.addEventListener("click", () => enterTitleEdit(root));
  _els.nameOkBtn.addEventListener("click", () => commitTitleEdit(root));
  _els.nameCancelBtn.addEventListener("click", () => cancelTitleEdit(root));
  _els.nameInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); commitTitleEdit(root); }
    else if (e.key === "Escape") { e.preventDefault(); cancelTitleEdit(root); }
  });
  // What this card IS. A recording is the base object — a lasting thing with
  // artifacts — and a task is a recording plus a job: progress, status, a log,
  // restart actions. Marking both (rather than only the exception) keeps the
  // CSS honest about which one is the addition.
  root.dataset.cardKind = options.kind === "recording" ? "recording" : "task";
  root.querySelector(".task-edit-tags-btn")?.addEventListener("click", () => enterTagsEdit(root));
  renderTaskTags(root);
  renderTaskRuntime(root);
  return root;
}

function appendTaskCard(task) {
  if (findTaskEl(task.id)) return;
  taskList.appendChild(renderTaskCard(task));
}

function prependTaskCard(task) {
  if (findTaskEl(task.id)) return;
  taskList.insertBefore(renderTaskCard(task), taskList.firstChild);
}

function renderTasks(tasks) {
  stopAllLogPolling();
  taskList.innerHTML = "";
  tasks.forEach((task) => appendTaskCard(task));
  updateQueueWatcher(tasks);
  if (typeof updateEmptyState === "function") updateEmptyState();
}

function cursorOf(taskEl) {
  if (!taskEl) return null;
  return { ts: taskEl.dataset.createdAt, id: taskEl.dataset.taskId };
}

function updateHeadTail() {
  const cards = taskList.querySelectorAll(".task");
  state.taskPaging.head = cursorOf(cards[0]);
  state.taskPaging.tail = cursorOf(cards[cards.length - 1]);
}

function updateSentinel() {
  const sentinel = document.getElementById("task-sentinel");
  if (!sentinel) return;
  const p = state.taskPaging;
  sentinel.hidden = false;
  // Optional, like the button below: these three nodes live in the markup of
  // the sentinel, and a markup edit that drops one should not take the paging
  // state with it (vts-6wvy).
  const spinner = sentinel.querySelector(".task-sentinel-spinner");
  if (spinner) spinner.hidden = !p.loading;
  const end = sentinel.querySelector(".task-sentinel-end");
  // "No more tasks" closes a list; under an empty one it is the wrong message.
  if (end) end.hidden = !p.exhausted || !taskList.querySelector(".task");
  if (typeof updateEmptyState === "function") updateEmptyState();
  // Shown whenever there IS a next page and we are not already fetching it.
  // Infinite scroll still does the work on a long list; this is what makes the
  // next page reachable when the list is too short to scroll (compact cards
  // make that ordinary), and it is also the manual retry after a failed fetch.
  const more = sentinel.querySelector("#task-load-more");
  if (more) more.hidden = p.exhausted || p.loading || !p.tail;
}

function isNewerThan(ts, id, cursor) {
  // returns true if (ts,id) > cursor lexicographically on (ts, id)
  if (!cursor) return true;
  if (ts > cursor.ts) return true;
  if (ts < cursor.ts) return false;
  return String(id) > String(cursor.id);
}

function forgetOwnTask(taskId) {
  // The claim only needs to outlive the create round-trip: once the card is in
  // the DOM, findTaskEl() is what keeps the banner quiet. Dropping it keeps
  // ownIds from growing for the life of the tab. The delay covers a
  // task_status event that raced just behind the HTTP response.
  window.setTimeout(() => {
    state.taskPaging.ownIds.delete(String(taskId));
  }, 30_000);
}

function clearNewTasksBanner() {
  state.taskPaging.newIds.clear();
  const b = document.getElementById("new-tasks-banner");
  if (b) b.hidden = true;
}

function showNewTasksBanner() {
  const b = document.getElementById("new-tasks-banner");
  const c = document.getElementById("new-tasks-count");
  if (!b) return;
  const n = state.taskPaging.newIds.size;
  if (n === 0) { b.hidden = true; return; }
  if (c) c.textContent = `(${n})`;
  b.hidden = false;
}

async function maybeFlagNewerTask(taskId) {
  const p = state.taskPaging;
  // Never announce this tab's own creation as somebody else's new task: its
  // card is on its way in from the create/upload response (vts-3iw).
  if (p.ownIds.has(taskId)) return;
  if (p.newIds.has(taskId) || findTaskEl(taskId)) return;
  let task;
  try {
    task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
  } catch {
    return;
  }
  if (!task || !task.created_at) return;
  // Re-check after the await: the task may have been pulled into the DOM by
  // loadNewer()/prepend while /api/tasks/{id} was in flight. Without this,
  // its id would still be added to newIds, inflating the banner count for a
  // task that is already visible (vts-7ud).
  if (p.newIds.has(taskId) || findTaskEl(taskId)) return;
  if (isNewerThan(task.created_at, task.id, p.head)) {
    p.newIds.add(taskId);
    showNewTasksBanner();
  }
}

async function loadNewer() {
  const p = state.taskPaging;
  if (p.loading || !p.head) return;
  const myEpoch = p.epoch;
  p.loading = true;
  const q = appendFilterParams(new URLSearchParams({
    limit: String(p.pageSize),
    order: "asc",
    after_ts: p.head.ts,
    after_id: p.head.id,
  }));
  try {
    let tasks;
    try {
      tasks = await api(`/api/tasks?${q.toString()}`);
    } catch {
      return;
    }
    // A loadFirstPage reset may have happened while this fetch was in
    // flight (same guard loadNextPage uses): discard the stale result
    // instead of prepending onto a list that's been rebuilt/invalidated.
    if (myEpoch !== p.epoch) return;
    // ASC from server → reverse so newest ends on top after successive prepends
    tasks.slice().reverse().forEach((t) => prependTaskCard(t));
    updateHeadTail();
    // Drop now-loaded ids; if a full page came back there may be more above.
    tasks.forEach((t) => p.newIds.delete(t.id));
    if (tasks.length < p.pageSize) {
      clearNewTasksBanner();
    } else {
      showNewTasksBanner();
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  } finally {
    // Only the call that owns the current epoch clears `loading`, matching
    // loadFirstPage/loadNextPage's ownership pattern.
    if (myEpoch === p.epoch) {
      p.loading = false;
    }
  }
}

document.getElementById("new-tasks-banner")
  ?.addEventListener("click", () => void loadNewer());

async function loadFirstPage() {
  const p = state.taskPaging;
  // No re-entrancy guard on purpose: a reset must always be able to
  // interrupt an in-flight loadNextPage (or a stale loadFirstPage) rather
  // than be blocked by it. Bumping epoch here invalidates any fetch that
  // was already in flight — its result gets discarded when it resolves
  // (see the epoch check below and in loadNextPage).
  const myEpoch = ++p.epoch;
  p.loading = true;
  // clearNewTasksBanner() is defined in Task 6; guard until it lands.
  if (typeof clearNewTasksBanner === "function") clearNewTasksBanner();
  updateSentinel();
  try {
    let tasks;
    try {
      const q1 = appendFilterParams(new URLSearchParams({ limit: String(p.pageSize) }));
      tasks = await api(`/api/tasks?${q1.toString()}`);
    } catch (err) {
      if (myEpoch !== p.epoch) return; // superseded by a newer reset; don't clobber its DOM
      taskList.textContent = apiErrorText(err);
      return;
    }
    if (myEpoch !== p.epoch) return; // a newer loadFirstPage already reset the list
    renderTasks(tasks);
    p.exhausted = tasks.length < p.pageSize;
    updateHeadTail();
    // Not awaited: the count is a label on a list that is already on screen, so
    // a slow count must not hold up the render. It carries the epoch so a stale
    // response cannot overwrite a newer filter's number.
    void refreshTasksCount(myEpoch);
  } finally {
    // Only the call that owns the current epoch clears `loading`/repaints
    // the sentinel; a stale call must not clobber a newer call's state.
    if (myEpoch === p.epoch) {
      p.loading = false;
      updateSentinel();
    }
  }
}

async function loadNextPage() {
  const p = state.taskPaging;
  if (p.loading || p.exhausted || !p.tail) return;
  const myEpoch = p.epoch;
  p.loading = true;
  updateSentinel();
  const q = appendFilterParams(new URLSearchParams({
    limit: String(p.pageSize),
    order: "desc",
    before_ts: p.tail.ts,
    before_id: p.tail.id,
  }));
  try {
    let tasks;
    try {
      tasks = await api(`/api/tasks?${q.toString()}`);
    } catch {
      return;
    }
    if (myEpoch !== p.epoch) return; // a reset happened while this fetch was in flight; discard
    tasks.forEach((t) => appendTaskCard(t));
    p.exhausted = tasks.length < p.pageSize;
    updateHeadTail();
  } finally {
    if (myEpoch === p.epoch) {
      p.loading = false;
      updateSentinel();
    }
  }
}

async function loadTasks() {
  await loadFirstPage();
}

function syncSourceType() {
  const isFile = getSourceType() === "file";
  const urlInput = form.url;
  const fileInput = document.getElementById("file-input");
  if (!fileInput) return;
  // `audio_only` only means anything to yt-dlp, which never runs for an uploaded
  // file, so the pill is hidden for the File source. The checkbox keeps its
  // value on purpose: presets stay clean and the choice survives switching back
  // to a URL. The flag is dropped at the upload boundary instead.
  const audioOnlyPill = document.getElementById("audio-only-pill");
  // The native input stays hidden in both modes: the drop zone's Choose / Add
  // more buttons open it, and the staged rows are what the user actually sees.
  const fileDrop = document.getElementById("file-drop");
  if (isFile) {
    urlInput.classList.add("hidden");
    urlInput.required = false;
    fileDrop?.classList.remove("hidden");
    fileInput.required = stagedFiles.length === 0;
    if (audioOnlyPill) audioOnlyPill.classList.add("hidden");
  } else {
    urlInput.classList.remove("hidden");
    urlInput.required = true;
    fileDrop?.classList.add("hidden");
    fileInput.required = false;
    if (audioOnlyPill) audioOnlyPill.classList.remove("hidden");
  }
}

// --- Upload progress toast -------------------------------------------------
//
// Diana: "неочевидно, сколько файлов загрузилось... сама загрузка не наглядная".
// The submit button's ring is a single indeterminate-looking arc; this shows
// the task-style pattern instead — a top bar for the set (N of M files) and a
// bottom bar for the chunks of the file currently in flight.
//
// One shared controller for all three upload paths, so a single-shot upload,
// a chunked single file and a multi-file session all report the same way.
// A single file drops the FILES bar entirely (`.single`) and keeps only its own
// progress under the filename: with nothing to count, two bars would show the
// same number twice.
const uploadToast = {
  el: document.getElementById("upload-toast"),
  titleEl: document.getElementById("upload-toast-title"),
  countEl: document.getElementById("upload-toast-count"),
  filesFill: document.getElementById("upload-toast-files-fill"),
  filesText: document.getElementById("upload-toast-files-text"),
  filesBar: document.getElementById("upload-toast-files-bar"),
  fileNameEl: document.getElementById("upload-toast-filename"),
  chunksFill: document.getElementById("upload-toast-chunks-fill"),
  chunksText: document.getElementById("upload-toast-chunks-text"),
  chunksBar: document.getElementById("upload-toast-chunks-bar"),
  total: 0,

  // total = number of files in this upload. A total of 1 hides the files bar
  // and leaves the per-file one.
  start(total) {
    if (!this.el) {
      return;
    }
    this.total = Math.max(0, Number(total) || 0);
    this.el.classList.toggle("single", this.total <= 1);
    if (this.titleEl) {
      this.titleEl.textContent = t("upload.toast.title");
    }
    this.setFiles(0, 0);
    this.setChunks(0);
    if (this.fileNameEl) {
      this.fileNameEl.textContent = "";
    }
    this.el.hidden = false;
  },

  // done = files fully sent, ratio = fraction of total BYTES sent (smoother
  // than done/total, which would sit still through a large file).
  setFiles(done, ratio) {
    if (!this.el) {
      return;
    }
    const pct = Math.max(0, Math.min(100, Math.round((Number(ratio) || 0) * 100)));
    if (this.filesFill) {
      this.filesFill.style.width = `${pct}%`;
    }
    if (this.filesText) {
      this.filesText.textContent = `${pct}%`;
    }
    if (this.filesBar) {
      this.filesBar.setAttribute("aria-valuenow", String(pct));
    }
    if (this.countEl) {
      this.countEl.textContent = this.total > 1
        ? t("upload.toast.files", { done: Math.min(done, this.total), total: this.total })
        : "";
    }
  },

  setCurrentFile(name) {
    if (this.fileNameEl) {
      this.fileNameEl.textContent = String(name || "");
    }
  },

  setChunks(ratio) {
    if (!this.el) {
      return;
    }
    const pct = Math.max(0, Math.min(100, Math.round((Number(ratio) || 0) * 100)));
    if (this.chunksFill) {
      this.chunksFill.style.width = `${pct}%`;
    }
    if (this.chunksText) {
      this.chunksText.textContent = `${pct}%`;
    }
    if (this.chunksBar) {
      this.chunksBar.setAttribute("aria-valuenow", String(pct));
    }
  },

  stop() {
    if (this.el) {
      this.el.hidden = true;
    }
  },
};

function uploadFileWithProgress(fd, fileName) {
  const btn = document.getElementById("submit-btn");
  const icon = btn && btn.querySelector(".submit-icon");
  const ring = btn && btn.querySelector(".submit-progress");
  const fill = ring && ring.querySelector(".submit-progress-fill");
  const circumference = 56.55;

  if (btn) btn.disabled = true;
  if (icon) icon.classList.add("hidden");
  if (ring) ring.classList.remove("hidden");
  if (fill) fill.style.strokeDashoffset = circumference;
  uploadToast.start(1);
  uploadToast.setCurrentFile(fileName || "");

  function setProgress(ratio) {
    if (fill) fill.style.strokeDashoffset = circumference * (1 - ratio);
    // Single file: the files bar is hidden by `.single`, so the byte progress
    // goes on the per-file bar under the filename.
    uploadToast.setChunks(ratio);
  }

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", buildPath("/api/tasks/upload"));
    xhr.setRequestHeader("X-Forwarded-User", state.authUser);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) setProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      setProgress(1);
      if (xhr.status >= 200 && xhr.status < 300) {
        let task = null;
        try { task = JSON.parse(xhr.responseText); } catch (_) {}
        resolve(task);
      } else {
        let msg = `HTTP ${xhr.status}`;
        try { msg = JSON.parse(xhr.responseText)?.detail || msg; } catch (_) {}
        reject(new Error(msg));
      }
    };
    xhr.onerror = () => reject(new Error(t("error.network")));
    xhr.send(fd);
  }).finally(() => {
    if (btn) btn.disabled = false;
    if (icon) icon.classList.remove("hidden");
    if (ring) ring.classList.add("hidden");
    if (fill) fill.style.strokeDashoffset = circumference;
    uploadToast.stop();
  });
}

async function uploadFileChunked(file, fields) {
  const btn = document.getElementById("submit-btn");
  const icon = btn && btn.querySelector(".submit-icon");
  const ring = btn && btn.querySelector(".submit-progress");
  const fill = ring && ring.querySelector(".submit-progress-fill");
  const circumference = 56.55;
  const setProgress = (r) => {
    if (fill) fill.style.strokeDashoffset = circumference * (1 - r);
    // One file: the files bar is hidden by `.single`; the byte progress goes
    // on the per-file bar under the filename.
    uploadToast.setChunks(r);
  };
  // Declared out here so the catch below can release the ownIds claim.
  let uploadId = null;

  if (btn) btn.disabled = true;
  if (icon) icon.classList.add("hidden");
  if (ring) ring.classList.remove("hidden");
  uploadToast.start(1);
  uploadToast.setCurrentFile(file.name);
  setProgress(0); // determinate from the start

  try {
    const init = await api("/api/uploads/init", {
      method: "POST",
      body: JSON.stringify({
        filename: file.name,
        total_size: file.size,
        language: fields.language || null,
        audio_only: fields.audio_only,
        transcript: fields.transcript,
        diarize: fields.diarize,
        prompts: fields.prompts,
        delivery: fields.delivery,
        display_name: fields.display_name || null,
        tags: fields.tags || [],
      }),
      headers: {
        "Content-Type": "application/json",
        "X-Forwarded-User": state.authUser,
      },
    });
    uploadId = init.upload_id;
    // The finalize endpoint creates the task with task_id = upload_id, so we
    // know our own task's id before it exists. Claim it now: uploading the
    // chunks can take minutes, and the server publishes task_status before
    // returning the finalize response, so the SSE event would otherwise
    // announce this tab's own upload as somebody else's new task (vts-3iw).
    state.taskPaging.ownIds.add(uploadId);
    const chunkSize = init.chunk_size || 8388608;
    let offset = 0;
    while (offset < file.size) {
      const slice = file.slice(offset, Math.min(offset + chunkSize, file.size));
      const buf = await slice.arrayBuffer();
      let resp;
      try {
        resp = await api(`/api/uploads/${uploadId}?offset=${offset}`, {
          method: "PATCH",
          body: buf,
          headers: {
            "Content-Type": "application/offset+octet-stream",
            "X-Forwarded-User": state.authUser,
          },
        });
      } catch (err) {
        // On offset conflict or transient error, re-sync from the server.
        const off = await api(`/api/uploads/${uploadId}/offset`, {
          headers: { "X-Forwarded-User": state.authUser },
        });
        offset = off.received;
        setProgress(offset / file.size);
        continue;
      }
      offset = resp.received;
      setProgress(offset / file.size);
    }
    // Return the created task: the caller prepends it straight onto the list.
    // Discarding it left `created` null, so the chunked path fell through to
    // loadFirstPage() and the SSE task_status event — which arrives first —
    // flagged the user's own upload as "new tasks (1)" instead of showing the
    // card (vts-3iw). The single-shot path already returned its task.
    const task = await api(`/api/uploads/${uploadId}/finalize`, {
      method: "POST",
      headers: { "X-Forwarded-User": state.authUser },
    });
    setProgress(1);
    return task;
  } catch (err) {
    // Release the claim made at init: with no task to render, nothing else
    // would ever drop it (vts-3iw).
    if (uploadId) state.taskPaging.ownIds.delete(uploadId);
    throw err;
  } finally {
    if (btn) btn.disabled = false;
    if (icon) icon.classList.remove("hidden");
    if (ring) ring.classList.add("hidden");
    // finally, not the success path: a failed or aborted upload must not leave
    // the toast pinned to the corner forever.
    uploadToast.stop();
  }
}

async function uploadFilesChunked(files, fields) {
  const btn = document.getElementById("submit-btn");
  const icon = btn && btn.querySelector(".submit-icon");
  const ring = btn && btn.querySelector(".submit-progress");
  const fill = ring && ring.querySelector(".submit-progress-fill");
  const circumference = 56.55;
  // Aggregate progress: sum of bytes sent across the whole set over the sum
  // of all file sizes, so the ring advances monotonically across files
  // instead of restarting at 0 each time a file finishes (vts-vm0).
  const grandTotal = files.reduce((sum, f) => sum + f.size, 0);
  let sentBefore = 0; // bytes confirmed sent for files completed so far
  const setProgress = (r) => { if (fill) fill.style.strokeDashoffset = circumference * (1 - r); };
  // The toast's two bars. `done` is how many files are fully sent; the top bar
  // still advances by BYTES, so it keeps moving through a single large file
  // instead of freezing between whole-file steps.
  const setToast = (index, fileOffset, fileSize) => {
    uploadToast.setFiles(index, grandTotal ? (sentBefore + fileOffset) / grandTotal : 1);
    uploadToast.setChunks(fileSize ? fileOffset / fileSize : 1);
  };
  // Declared out here so the catch below can release the ownIds claim.
  let uploadId = null;

  if (btn) btn.disabled = true;
  if (icon) icon.classList.add("hidden");
  if (ring) ring.classList.remove("hidden");
  uploadToast.start(files.length);
  setProgress(0); // determinate from the start

  try {
    const init = await api("/api/uploads/init", {
      method: "POST",
      body: JSON.stringify({
        files: files.map((f) => ({
          filename: f.name,
          total_size: f.size,
          last_modified: f.lastModified || null,
        })),
        language: fields.language || null,
        audio_only: fields.audio_only,
        transcript: fields.transcript,
        diarize: fields.diarize,
        prompts: fields.prompts,
        delivery: fields.delivery,
        display_name: fields.display_name || null,
        tags: fields.tags || [],
      }),
      headers: {
        "Content-Type": "application/json",
        "X-Forwarded-User": state.authUser,
      },
    });
    uploadId = init.upload_id;
    // Same "claim before the SSE event can arrive" reasoning as the
    // single-file chunked path above (vts-3iw / vts-vm0).
    state.taskPaging.ownIds.add(uploadId);
    const chunkSize = init.chunk_size || 8388608;

    for (let index = 0; index < files.length; index += 1) {
      const file = files[index];
      let offset = 0;
      uploadToast.setCurrentFile(file.name);
      setToast(index, 0, file.size);
      while (offset < file.size) {
        const slice = file.slice(offset, Math.min(offset + chunkSize, file.size));
        const buf = await slice.arrayBuffer();
        let resp;
        try {
          resp = await api(`/api/uploads/${uploadId}?offset=${offset}&index=${index}`, {
            method: "PATCH",
            body: buf,
            headers: {
              "Content-Type": "application/offset+octet-stream",
              "X-Forwarded-User": state.authUser,
            },
          });
        } catch (err) {
          // On offset conflict or transient error, re-sync from the server.
          const off = await api(`/api/uploads/${uploadId}/offset?index=${index}`, {
            headers: { "X-Forwarded-User": state.authUser },
          });
          offset = off.received;
          setProgress(grandTotal ? (sentBefore + offset) / grandTotal : 1);
          setToast(index, offset, file.size);
          continue;
        }
        offset = resp.received;
        setProgress(grandTotal ? (sentBefore + offset) / grandTotal : 1);
        setToast(index, offset, file.size);
      }
      sentBefore += file.size;
      // Whole file done: reflect it in the "N of M" counter right away.
      uploadToast.setFiles(index + 1, grandTotal ? sentBefore / grandTotal : 1);
    }

    // Return the created task: the caller prepends it straight onto the list,
    // same as the single-file chunked path (vts-3iw).
    const task = await api(`/api/uploads/${uploadId}/finalize`, {
      method: "POST",
      headers: { "X-Forwarded-User": state.authUser },
    });
    setProgress(1);
    return task;
  } catch (err) {
    // Release the claim made at init: with no task to render, nothing else
    // would ever drop it (vts-3iw).
    if (uploadId) state.taskPaging.ownIds.delete(uploadId);
    throw err;
  } finally {
    if (btn) btn.disabled = false;
    if (icon) icon.classList.remove("hidden");
    if (ring) ring.classList.add("hidden");
    // finally, not the success path: a failed or aborted upload must not leave
    // the toast pinned to the corner forever.
    uploadToast.stop();
  }
}

let promptsCache = [];

// The name the backend gives the user's copy of the vendor prompt when it
// creates it (SystemPromptDef "summary" in vts/services/prompt_registry.py).
// That copy is an ordinary row (source:"user", is_system:true, vts-kujy), so
// its stored name is English in every locale.
const VENDOR_PROMPT_NAME = "Summary";

function promptDisplayName(prompt) {
  if (prompt.source === "system") {
    const key = `prompt.system.${prompt.id}`;
    const translated = t(key);
    return translated === key ? prompt.name : translated;
  }
  // Translate the vendor row only while it still carries the vendor's name: a
  // name the user typed is theirs and is shown as typed. Without this the ru/de
  // UI said "Summary" in the prompt picker, the managers and the restart dialog
  // while task tabs (resolved through the historical system ref) said "Сводка".
  if (prompt.name === VENDOR_PROMPT_NAME && (prompt.is_system || isSystemPromptRef(prompt))) {
    return t("prompt.system.summary");
  }
  return prompt.name;
}

function setPromptPopoverOpen(container, open) {
  if (!container) {
    return;
  }
  const toggle = container.querySelector(".prompt-select-toggle");
  const popover = container.querySelector(".prompt-select-popover");
  if (!toggle || !popover) {
    return;
  }
  if (open && toggle.disabled) {
    return;
  }
  container.classList.toggle("open", open);
  popover.hidden = !open;
  toggle.setAttribute("aria-expanded", open ? "true" : "false");
  if (open) {
    placePromptPopover(toggle, popover);
  } else {
    popover.classList.remove("drop-up");
  }
}

/** Open upwards when there is no room below.
 *
 * Inside a scrollable dialog a downward popover extends the content and makes
 * the DIALOG scroll — the menu appears to push the form around instead of
 * floating over it. The same control on the main page has room and behaves
 * normally, which is why this only shows up in the managers.
 *
 * Measured against the nearest scrolling ancestor rather than the viewport:
 * inside a dialog that box is what actually clips, and using the viewport
 * would flip menus that are perfectly fine.
 */
function placePromptPopover(toggle, popover) {
  popover.classList.remove("drop-up");
  const clipper = toggle.closest("dialog") || null;
  const bounds = clipper
    ? clipper.getBoundingClientRect()
    : { top: 0, bottom: window.innerHeight };
  const pill = toggle.getBoundingClientRect();
  const needed = popover.getBoundingClientRect().height;
  const below = bounds.bottom - pill.bottom;
  const above = pill.top - bounds.top;
  // Only flip when down does not fit AND up does: a menu taller than both
  // stays down, where scrolling at least reaches the rest of it.
  if (needed > below - 8 && above > below) {
    popover.classList.add("drop-up");
  }
  // Horizontally the popover hangs from the pill's left edge. A pill far to
  // the right (German labels widen the row) or a narrow phone pushed it past
  // the viewport, cutting names off and scrolling the page sideways: slide it
  // left just enough to keep an 8px gutter.
  popover.style.left = "";
  const gutter = 8;
  const box = popover.getBoundingClientRect();
  const overflow = box.right - (document.documentElement.clientWidth - gutter);
  if (overflow > 0) {
    const shift = Math.min(overflow, box.left - gutter);
    if (shift > 0) popover.style.left = `${-shift}px`;
  }
}

function togglePromptPopover(container) {
  const isOpen = container && container.classList.contains("open");
  setPromptPopoverOpen(container, !isOpen);
}

function updatePromptSelectSummary(container) {
  if (!container) {
    return;
  }
  const summary = container.querySelector(".prompt-select-summary");
  if (!summary) {
    return;
  }
  const checked = Array.from(
    container.querySelectorAll('input[type="checkbox"]:checked')
  );
  // Drives the pill's active styling (redesign v2). Set here rather than in CSS
  // because :has() cannot see the popover's checkboxes from the toggle button.
  container.querySelector(".prompt-select-toggle")
    ?.classList.toggle("has-selection", checked.length > 0);
  // The pill names the FIRST selected prompt, plus "+N" when there are more
  // (Victor, 2026-08-18). The "Prompts" caption beside the pill is gone, so the
  // pill has to say what it holds on its own — and a bare "3 prompts" said how
  // many without saying which, which is the part the user actually recognises.
  const firstName = () => {
    const row = checked[0].closest(".prompt-row");
    const name = row && row.querySelector(".prompt-name");
    return name ? name.textContent.trim() : "";
  };
  let text;
  if (checked.length === 0) {
    text = t("new_task.prompts_none");
  } else {
    const name = firstName();
    if (!name) {
      // No row to read a name from (shouldn't happen, but the count is still
      // truthful and is better than an empty pill).
      text = t("new_task.prompts_count", { count: checked.length });
    } else if (checked.length === 1) {
      text = name;
    } else {
      text = t("new_task.prompts_more", { name, count: checked.length - 1 });
    }
  }
  summary.textContent = text;
}

// Reusable, container-parameterized prompt multiselect renderer.
// Builds the toggle + popover into `container`; a checkbox is checked iff its
// {source,id} appears in `selectedRefs`. Used by the create-form selector and,
// in a later task, by the restart dialog with its own selection.
// A saved selection may name the vendor prompt the old way, as
// {source:"system", id:"summary"} — that is what every preset stores, the
// system "Default" preset included, and what older tasks carry. Since vts-kujy
// that prompt is an ordinary row with a generated uuid, so matching on
// source+id alone missed it and the preset applied with nothing ticked.
// Resolve the historical ref against the is_system flag instead of rewriting
// stored data.
function promptMatchesRef(prompt, ref) {
  if (ref.source === prompt.source && ref.id === prompt.id) return true;
  return Boolean(prompt.is_system) && ref.source === "system" && ref.id === "summary";
}

// Does this ref name the vendor prompt? Two shapes have to be recognised: the
// historical {source:"system", id:"summary"} that older tasks and every preset
// still carry, and the modern one — an ordinary row served as source:"user"
// with is_system set (vts-kujy). The flag lives in promptsCache, not in the
// ref, so it has to be looked up.
function isSystemPromptRef(ref) {
  if (!ref) return false;
  const source = String(ref.source || "");
  const id = String(ref.id || "");
  if (source === "system" && id === "summary") return true;
  const cached = promptsCache.find((p) => p.source === source && p.id === id);
  return Boolean(cached && cached.is_system);
}

function buildPromptRow(prompt, refs) {
  const isSelected = refs.some((r) => promptMatchesRef(prompt, r));
  const label = document.createElement("label");
  label.className = "prompt-row";

  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.checked = isSelected;
  checkbox.dataset.source = prompt.source;
  checkbox.dataset.id = prompt.id;
  checkbox.dataset.isSystem = String(Boolean(prompt.is_system));

  const name = document.createElement("span");
  name.className = "prompt-name";
  name.textContent = promptDisplayName(prompt);

  // `source` alone stopped telling these apart: the vendor prompt became an
  // ordinary editable row, so the list reports it as "user" and carries the
  // real answer in `is_system` (vts-kujy). Read the flag first.
  const kind = prompt.is_system || prompt.source === "system" ? "system" : "user";
  const badge = document.createElement("span");
  badge.className = `prompt-badge prompt-badge-${kind}`;
  badge.textContent = t(`prompt.badge.${kind}`);

  label.append(checkbox, name, badge);
  return label;
}

function renderPromptMultiselect(container, prompts, selectedRefs, opts = {}) {
  if (!container) {
    return;
  }
  const refs = Array.isArray(selectedRefs) ? selectedRefs : [];
  const list = Array.isArray(prompts) ? prompts : [];
  container.innerHTML = "";

  // Flat mode: append rows directly into the container as an always-visible
  // scrollable list — no toggle, no popover, no summary (used by the restart
  // dialog where there is plenty of vertical room).
  if (opts.flat === true) {
    for (const prompt of list) {
      container.appendChild(buildPromptRow(prompt, refs));
    }
    return;
  }

  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "prompt-select-toggle";
  toggle.setAttribute("aria-haspopup", "true");
  toggle.setAttribute("aria-expanded", "false");

  const summary = document.createElement("span");
  summary.className = "prompt-select-summary";
  const caret = document.createElement("span");
  caret.className = "prompt-select-caret";
  caret.textContent = "▾";
  caret.setAttribute("aria-hidden", "true");
  toggle.append(summary, caret);

  const popover = document.createElement("div");
  popover.className = "prompt-select-popover";
  popover.hidden = true;

  for (const prompt of list) {
    popover.appendChild(buildPromptRow(prompt, refs));
  }

  toggle.addEventListener("click", () => togglePromptPopover(container));
  popover.addEventListener("change", () => updatePromptSelectSummary(container));

  container.append(toggle, popover);
  updatePromptSelectSummary(container);
}

function renderPromptSelect(prompts) {
  if (!promptSelect) {
    return;
  }
  promptsCache = Array.isArray(prompts) ? prompts : [];
  // The default selection is the vendor prompt, found by its flag rather than
  // by a hardcoded {source:"system", id:"summary"}: that row is now an ordinary
  // editable prompt with a generated uuid, so the literal matched nothing and a
  // new task started with NOTHING ticked — no summary, and no sign why
  // (vts-kujy). Falls back to the literal so an older payload still works.
  const defaults = promptsCache
    .filter((p) => p && p.is_system)
    .map((p) => ({ source: p.source, id: p.id }));
  renderPromptMultiselect(
    promptSelect,
    promptsCache,
    defaults.length ? defaults : [{ source: "system", id: "summary" }]
  );
  syncSummaryToggle();
}

async function loadPrompts() {
  if (!promptSelect) {
    return;
  }
  try {
    const prompts = await api("/api/prompts");
    renderPromptSelect(prompts);
  } catch (err) {
    console.error("Failed to load prompts", err);
  }
}

function resetPromptSelection() {
  if (!promptSelect) {
    return;
  }
  // Match on the is_system flag, not on source/id: the vendor prompt is now an
  // ordinary row with a generated uuid, so `source === "system" && id ===
  // "summary"` matched NOTHING and every new task started with no prompt
  // selected at all — silently producing no summary (vts-kujy).
  promptSelect.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
    cb.checked =
      cb.dataset.isSystem === "true" ||
      (cb.dataset.source === "system" && cb.dataset.id === "summary");
  });
  updatePromptSelectSummary(promptSelect);
}

function getSelectedFrom(container) {
  if (!container) {
    return [];
  }
  return Array.from(
    container.querySelectorAll('input[type="checkbox"]:checked')
  ).map((cb) => ({ source: cb.dataset.source, id: cb.dataset.id }));
}

function getSelectedPrompts() {
  return promptSelect ? getSelectedFrom(promptSelect) : [];
}

// ---- Presets (create-form dropdown + apply + save) --------------------------

let presetsCache = [];
let selectedPresetRef = null; // {source, id} or null
let presetDirty = false;
let danglingResaveRefs = null; // filtered prompts to PATCH when the hint is used

function presetRefStr(ref) {
  return ref ? `${ref.source}:${ref.id}` : "";
}

function presetLabel(preset) {
  if (preset.source === "system") {
    const key = `preset.system.${preset.id}`;
    const translated = t(key);
    return translated === key ? preset.name : translated;
  }
  return preset.name;
}

function findPreset(ref) {
  if (!ref) {
    return null;
  }
  return (
    presetsCache.find((p) => p.source === ref.source && p.id === ref.id) || null
  );
}

// Returns the current four-field options object from the form controls.
function currentFormOptions() {
  return {
    language: form.language.value || "",
    audio_only: !!form.audio_only.checked,
    transcript: !!form.transcript.checked,
    diarize: !!form.diarize.checked,
    speaker_no_manual_stop: !!form.speaker_no_manual_stop.checked,
    prompts: getSelectedPrompts(),
    // Delivery is part of a preset (the save handler writes it), so it has to
    // be part of what "changed since the preset was applied" means. Leaving it
    // out meant changing the destinations never lit up "save" — the edit looked
    // accepted and was then silently dropped.
    delivery: selectedDeliveryRefs(deliverySelect),
  };
}

// Same shape as promptRefsEqual, over `deliver_to` — order is not meaningful.
function deliveryRefsEqual(a, b) {
  const norm = (list) =>
    (Array.isArray(list) ? list : [])
      .map((r) => String(r.deliver_to))
      .sort();
  const sa = norm(a);
  const sb = norm(b);
  return sa.length === sb.length && sa.every((v, i) => v === sb[i]);
}

function promptRefsEqual(a, b) {
  const norm = (list) =>
    (Array.isArray(list) ? list : [])
      .map((r) => `${r.source}:${r.id}`)
      .sort();
  const sa = norm(a);
  const sb = norm(b);
  return sa.length === sb.length && sa.every((v, i) => v === sb[i]);
}

function optionsEqual(a, b) {
  const oa = a || {};
  const ob = b || {};
  return (
    (oa.language || "") === (ob.language || "") &&
    !!oa.audio_only === !!ob.audio_only &&
    !!oa.transcript === !!ob.transcript &&
    !!oa.diarize === !!ob.diarize &&
    !!oa.speaker_no_manual_stop === !!ob.speaker_no_manual_stop &&
    promptRefsEqual(oa.prompts, ob.prompts) &&
    deliveryRefsEqual(oa.delivery, ob.delivery)
  );
}

// Drop user-prompt refs that are no longer present in the loaded prompts list.
// System refs are always kept (system prompts are always valid). Returns
// { filtered, dangling } where dangling is true if any ref was dropped.
function filterDanglingPrompts(refs) {
  const list = Array.isArray(refs) ? refs : [];
  const filtered = list.filter((r) => {
    if (r.source === "system") {
      return true;
    }
    return promptsCache.some((p) => p.source === r.source && p.id === r.id);
  });
  return { filtered, dangling: filtered.length !== list.length };
}

function applyPresetOptions(options) {
  const opts = options || {};
  form.language.value = opts.language || "";
  form.audio_only.checked = !!opts.audio_only;
  form.transcript.checked = !!opts.transcript;
  form.diarize.checked = !!opts.diarize;
  form.speaker_no_manual_stop.checked = !!opts.speaker_no_manual_stop;
  const { filtered, dangling } = filterDanglingPrompts(opts.prompts);
  if (promptSelect) {
    renderPromptMultiselect(promptSelect, promptsCache, filtered);
  }
  syncSummaryToggle();
  // A preset that names destinations should select them here too, otherwise
  // picking the preset would silently drop the delivery it was saved with.
  renderDeliveryMultiselect(
    deliverySelect,
    (opts.delivery || []).filter((d) =>
      deliveryTargetsList().some((t) => t.id === d.deliver_to)
    )
  );
  // Snapshot AFTER every control has been written, so it reflects the filtered
  // refs and anything syncSummaryToggle() normalised — this is the baseline
  // recomputePresetDirty() compares against.
  appliedPresetOptions = currentFormOptions();
  // Tags typed by hand stay; the previous preset's tags give way (vts-qwcj).
  applyPresetTags(opts.tags);
  return dangling;
}

function updatePresetSaveBtn() {
  const preset = findPreset(selectedPresetRef);
  const isUserPreset = preset && preset.source === "user" && preset.editable;

  // The pill carries the current preset's name and a "changed" badge — that
  // badge replaces the old button-label trick, where the only sign the settings
  // had drifted was a button relabelling itself.
  const pillLabel = document.getElementById("preset-pill-label");
  if (pillLabel) pillLabel.textContent = preset ? presetLabel(preset) : t("new_task.preset_none");
  document.getElementById("preset-dirty-badge")
    ?.classList.toggle("hidden", !(preset && presetDirty));

  if (!presetSaveBtn) {
    return;
  }
  const saveLabel = document.getElementById("preset-save-label") || presetSaveBtn;
  if (preset && presetDirty && isUserPreset) {
    saveLabel.textContent = t("preset.save_changes");
    presetSaveBtn.dataset.mode = "patch";
  } else {
    saveLabel.textContent = t("preset.save_as");
    presetSaveBtn.dataset.mode = "create";
  }
  renderPresetMenu();
}

// What applyPresetOptions() actually PUT in the form, which is not always the
// preset as stored: prompt refs whose prompt was deleted are filtered out, and
// so are delivery refs whose target is gone. Comparing the form against the raw
// preset.options therefore reported "changed" from the very first paint for any
// preset carrying a stale ref — masked at apply time (applyPresetById forces
// presetDirty = false), but the badge could then never go out again, because
// returning every control to its original value still did not match. Compare
// against the applied snapshot instead, so "back to where I started" is a state
// the form can actually reach (vts-oz84).
let appliedPresetOptions = null;

function recomputePresetDirty() {
  const preset = findPreset(selectedPresetRef);
  const baseline = appliedPresetOptions || (preset ? preset.options : null);
  presetDirty = preset ? !optionsEqual(currentFormOptions(), baseline) : false;
  updatePresetSaveBtn();
}

function showDanglingHint(show) {
  if (!presetDanglingHint) {
    return;
  }
  presetDanglingHint.hidden = !show;
}

// Apply a preset by ref: select it in the dropdown, fill the form, set up the
// dangling hint, and reset dirty state (a freshly-applied preset is clean).
function applyPresetById(ref) {
  const preset = findPreset(ref);
  if (!preset) {
    selectedPresetRef = null;
    appliedPresetOptions = null;
    showDanglingHint(false);
    presetDirty = false;
    updatePresetSaveBtn();
    return;
  }
  selectedPresetRef = { source: preset.source, id: preset.id };
  if (presetSelect) {
    presetSelect.value = presetRefStr(selectedPresetRef);
  }
  const dangling = applyPresetOptions(preset.options);
  if (dangling && preset.source === "user" && preset.editable) {
    danglingResaveRefs = filterDanglingPrompts(preset.options.prompts).filtered;
    showDanglingHint(true);
  } else {
    danglingResaveRefs = null;
    showDanglingHint(false);
  }
  presetDirty = false;
  updatePresetSaveBtn();
}

function populatePresetSelect() {
  if (!presetSelect) {
    return;
  }
  presetSelect.innerHTML = "";
  for (const preset of presetsCache) {
    const opt = document.createElement("option");
    opt.value = presetRefStr({ source: preset.source, id: preset.id });
    opt.textContent = presetLabel(preset);
    presetSelect.appendChild(opt);
  }
  renderPresetMenu();
}

// The pill's menu (redesign v2). Rows come from the same presetsCache the
// <select> is built from, so the two can never list different presets, and
// picking one writes through the select — every existing listener keeps working.
function renderPresetMenu() {
  const list = document.getElementById("preset-menu-list");
  if (!list) return;
  list.textContent = "";
  const currentRef = presetRefStr(selectedPresetRef);
  for (const preset of presetsCache) {
    const ref = presetRefStr({ source: preset.source, id: preset.id });
    const row = document.createElement("button");
    row.type = "button";
    row.className = "pick-row" + (ref === currentRef ? " is-on" : "");
    row.innerHTML = '<svg class="tick" viewBox="0 0 24 24" aria-hidden="true"><path d="m5 13 4 4L19 7"/></svg>';
    const body = document.createElement("span");
    body.className = "pick-body";
    const label = document.createElement("span");
    label.className = "pick-label";
    label.textContent = presetLabel(preset);
    body.appendChild(label);
    // The summary is what makes the menu worth opening: it says what the preset
    // actually does, which a bare name never did.
    const summary = presetSummary(preset);
    if (summary) {
      const sub = document.createElement("span");
      sub.className = "pick-sub";
      sub.textContent = summary;
      body.appendChild(sub);
    }
    row.appendChild(body);
    row.addEventListener("click", () => {
      presetSelect.value = ref;
      // Programmatic .value fires no event, and every preset path hangs off it.
      presetSelect.dispatchEvent(new Event("change", { bubbles: true }));
      closePresetMenu();
    });
    list.appendChild(row);
  }
}

// One line describing a preset's effect, from the options it stores.
function presetSummary(preset) {
  const o = preset?.options || {};
  const parts = [];
  if (o.audio_only) parts.push(t("new_task.audio_only"));
  if (o.transcript) parts.push(t("new_task.transcript"));
  if (o.diarize) parts.push(t("new_task.diarize"));
  const promptCount = Array.isArray(o.prompts) ? o.prompts.length : 0;
  // Its OWN key, not the delivery selector's generic "selected: N": in a preset
  // row the number is prompts, and "selected: 2" left the reader to guess what.
  if (promptCount) parts.push(t("preset.prompts_count", { count: promptCount }));
  if (o.language) parts.push(o.language);
  return parts.join(" · ");
}

function closePresetMenu() {
  document.getElementById("preset-menu")?.classList.add("hidden");
  document.getElementById("preset-pill")?.setAttribute("aria-expanded", "false");
}

async function loadPresets() {
  if (!presetSelect) {
    return;
  }
  try {
    const presets = await api("/api/presets");
    presetsCache = Array.isArray(presets) ? presets : [];
    populatePresetSelect();
    let defaultRef = null;
    try {
      defaultRef = await api("/api/me/default_preset");
    } catch (err) {
      console.error("Failed to load default preset", err);
    }
    const ref =
      findPreset(defaultRef) ? defaultRef : presetsCache[0] || null;
    if (ref) {
      applyPresetById({ source: ref.source, id: ref.id });
    } else {
      updatePresetSaveBtn();
    }
  } catch (err) {
    console.error("Failed to load presets", err);
  }
}

// What the composer saves into a preset: its settings plus the field's tags as
// ids (missing tags created). PATCH replaces a preset's options wholesale, so
// leaving `tags` out would wipe the preset's tags (vts-qwcj). Tag edits do not
// light the "changed" badge; saving still stores them.
async function composerPresetOptions(preset = null) {
  // Without the tag list nothing could be mapped, so the field shows none of
  // the preset's tags; keep what it stores rather than writing [].
  if (!tagsLoadedOk && preset) {
    const stored = preset.options && Array.isArray(preset.options.tags) ? preset.options.tags : [];
    return { ...currentFormOptions(), tags: stored };
  }
  if (formTagField) formTagField.commitPending();
  const tags = formTagField ? await tagIdsForNames(formTagField.getNames()) : [];
  return { ...currentFormOptions(), tags };
}

async function savePresetClicked() {
  const mode = presetSaveBtn ? presetSaveBtn.dataset.mode : "create";
  const preset = findPreset(selectedPresetRef);
  if (mode === "patch" && preset) {
    try {
      await api(`/api/presets/${preset.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ options: await composerPresetOptions(preset) }),
      });
    } catch (err) {
      console.error("Failed to save preset changes", err);
      showTaskFormError(apiErrorDetail(err) || t("preset.save_failed"));
      return;
    }
    const keep = { source: preset.source, id: preset.id };
    await loadPresets();
    applyPresetById(keep);
    return;
  }
  // create mode
  const name = window.prompt(t("preset.name_prompt"));
  if (!name) {
    return;
  }
  let created;
  try {
    created = await api("/api/presets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, options: await composerPresetOptions() }),
    });
  } catch (err) {
    console.error("Failed to create preset", err);
    showTaskFormError(apiErrorDetail(err) || t("preset.save_failed"));
    return;
  }
  await loadPresets();
  if (created && created.id) {
    applyPresetById({ source: created.source || "user", id: created.id });
  }
}

async function resavePresetClicked() {
  const preset = findPreset(selectedPresetRef);
  if (!preset || !danglingResaveRefs) {
    showDanglingHint(false);
    return;
  }
  const options = { ...(preset.options || {}), prompts: danglingResaveRefs };
  try {
    await api(`/api/presets/${preset.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ options }),
    });
  } catch (err) {
    console.error("Failed to re-save preset", err);
    return;
  }
  const keep = { source: preset.source, id: preset.id };
  await loadPresets();
  applyPresetById(keep);
  showDanglingHint(false);
}

// Pill opens its menu; a click anywhere else closes it. Same shape as the task
// kebab, so the two popovers behave alike.
document.getElementById("preset-pill")?.addEventListener("click", (event) => {
  event.stopPropagation();
  const menu = document.getElementById("preset-menu");
  const pill = document.getElementById("preset-pill");
  if (!menu) return;
  const willOpen = menu.classList.contains("hidden");
  menu.classList.toggle("hidden", !willOpen);
  pill?.setAttribute("aria-expanded", String(willOpen));
});

document.addEventListener("click", (event) => {
  const menu = document.getElementById("preset-menu");
  if (!menu || menu.classList.contains("hidden")) return;
  if (event.target instanceof Element && event.target.closest("#preset-menu, #preset-pill")) return;
  closePresetMenu();
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const wasOpen = !document.getElementById("preset-menu")?.classList.contains("hidden");
  closePresetMenu();
  if (wasOpen) document.getElementById("preset-pill")?.focus({ preventScroll: true });
});

if (presetSelect) {
  presetSelect.addEventListener("change", () => {
    const [source, id] = (presetSelect.value || "").split(":");
    applyPresetById({ source, id });
  });
}
if (presetSaveBtn) {
  presetSaveBtn.addEventListener("click", () => {
    void savePresetClicked();
  });
}
if (presetResaveBtn) {
  presetResaveBtn.addEventListener("click", () => {
    void resavePresetClicked();
  });
}
form.language.addEventListener("change", recomputePresetDirty);
form.audio_only.addEventListener("change", recomputePresetDirty);
form.transcript.addEventListener("change", recomputePresetDirty);
form.diarize.addEventListener("change", recomputePresetDirty);
form.diarize.addEventListener("change", syncSpeakerNoManualStopToggle);
form.speaker_no_manual_stop.addEventListener("change", recomputePresetDirty);
if (promptSelect) {
  promptSelect.addEventListener("change", recomputePresetDirty);
}

// ---------- Tags (vts-qwcj) ----------

// The display form the server stores: trimmed, inner whitespace collapsed.
function normalizeTagName(name) {
  return String(name || "").trim().replace(/\s+/g, " ");
}

// Client-side stand-in for the server's name_key (normalised + casefold). JS
// has no casefold, so this is an approximation used only to dedupe chips and
// to tell existing tags from new ones; the server decides what is the same tag.
function tagKey(name) {
  return normalizeTagName(name).toLowerCase();
}

const TAG_NAME_MAX = 64;

/** Refresh tagsCache. Suggestions are a convenience, so a failed or odd answer
 *  keeps the previous list instead of reporting anything. */
async function loadTags() {
  try {
    const list = await api("/api/tags");
    if (Array.isArray(list)) {
      tagsCache = list.filter((tag) => tag && tag.id && typeof tag.name === "string");
      tagsLoadedOk = true;
    }
  } catch {
    // keep the old list
  }
  return tagsCache;
}

function findCachedTag(name) {
  const key = tagKey(name);
  return tagsCache.find((tag) => tagKey(tag.name) === key) || null;
}

// A preset stores tag ids so a rename follows; the field works in names. An id
// the cache does not know (deleted meanwhile) is skipped.
function tagNamesForIds(ids) {
  if (!Array.isArray(ids)) return [];
  return ids
    .map((id) => tagsCache.find((tag) => String(tag.id) === String(id)))
    .filter(Boolean)
    .map((tag) => tag.name);
}

/** Ids for `names`, creating the tags that do not exist yet. A 409 means the
 *  tag was created elsewhere since the cache was read: its body carries that
 *  tag, which is used as it is. Any other failure is thrown to the caller. */
async function tagIdsForNames(names) {
  const ids = [];
  for (const name of names) {
    let tag = findCachedTag(name);
    if (!tag) {
      try {
        const made = await api("/api/tags", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
        if (made && made.id) {
          tag = { id: made.id, name: made.name || name, count: 0 };
          tagsCache = [...tagsCache, tag];
        }
      } catch (err) {
        if (apiStatus(err) !== 409) throw err;
        // The 409 body names the tag in the way; no second lookup by name.
        const existing = apiErrorBody(err).tag;
        if (!existing || !existing.id) throw err;
        tag = { id: existing.id, name: existing.name || name, count: 0 };
        tagsCache = [...tagsCache, tag];
      }
    }
    if (tag && tag.id && !ids.includes(String(tag.id))) ids.push(String(tag.id));
  }
  return ids;
}

// [{id, name}] from a server answer, tolerating rows written before tags existed.
function tagList(value) {
  return Array.isArray(value)
    ? value
      .filter((tag) => tag && typeof tag.name === "string")
      .map((tag) => ({ id: String(tag.id || ""), name: tag.name }))
    : [];
}

/** One chip. With `onRemove` it gets a × button; a chip for a name that is
 *  not an existing tag says so (`tag-chip--new` plus a "new" mark). */
function buildTagChip(name, { isNew = false, onRemove = null } = {}) {
  const chip = document.createElement("span");
  chip.className = isNew ? "tag-chip tag-chip--new" : "tag-chip";
  const label = document.createElement("span");
  label.className = "tag-chip-label";
  label.textContent = name;
  chip.appendChild(label);
  if (isNew) {
    const mark = document.createElement("span");
    mark.className = "tag-chip-mark";
    mark.setAttribute("data-i18n", "tags.new");
    mark.textContent = t("tags.new");
    chip.appendChild(mark);
  }
  if (onRemove) {
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "tag-chip-remove";
    remove.setAttribute("aria-label", `${name} ×`);
    remove.textContent = "×";
    // Keep focus in the input: a click that blurred it would read as leaving
    // the field, which saves a card's tags before the removal is done.
    remove.addEventListener("mousedown", (event) => event.preventDefault());
    remove.addEventListener("click", (event) => {
      event.stopPropagation();
      onRemove();
    });
    chip.appendChild(remove);
  }
  return chip;
}

/** The tag field: chips for the chosen tags and an input with suggestions
 *  from tagsCache, filtered by the typed text (by key). Enter, comma or a
 *  suggestion click adds; arrows move through the suggestions; × or Backspace
 *  on an empty input removes; a duplicate by key is ignored.
 *
 *  `allowCreate: false` only accepts existing tags (a filter picker).
 *  Hooks for an inline editor: `onSubmit` (Enter on an empty input),
 *  `onCancel` (Esc), `onLeave` (focus left the field). */
function createTagField({
  container,
  initial = [],
  onChange = null,
  allowCreate = true,
  onSubmit = null,
  onCancel = null,
  onLeave = null,
} = {}) {
  const root = document.createElement("div");
  root.className = "tag-field";
  const chipsEl = document.createElement("span");
  chipsEl.className = "tag-field-chips";
  const input = document.createElement("input");
  input.type = "text";
  input.className = "tag-field-input";
  input.maxLength = TAG_NAME_MAX;
  input.autocomplete = "off";
  input.setAttribute("data-i18n-placeholder", "tags.placeholder");
  input.placeholder = t("tags.placeholder");
  input.setAttribute("data-i18n-aria-label", "tags.label");
  input.setAttribute("aria-label", t("tags.label"));
  const list = document.createElement("ul");
  list.className = "tag-suggestions hidden";
  list.setAttribute("role", "listbox");
  // A press on the list must not blur the input (see buildTagChip).
  list.addEventListener("mousedown", (event) => event.preventDefault());
  root.append(chipsEl, input, list);
  if (container) container.replaceChildren(root);

  let names = [];
  let shown = [];
  let active = -1;

  const has = (name) => names.some((n) => tagKey(n) === tagKey(name));
  const changed = () => {
    if (onChange) onChange(names.slice());
  };

  // Which chips read as new depends on tagsCache; repaint only when that
  // changes, so a refresh does not swap a chip out from under the pointer.
  let paintedAs = "";
  const chipState = () => names.map((n) => `${n}\u0000${findCachedTag(n) ? 0 : 1}`).join("\u0001");

  function renderChips() {
    paintedAs = chipState();
    chipsEl.replaceChildren(
      ...names.map((name) =>
        buildTagChip(name, {
          isNew: !findCachedTag(name),
          onRemove: () => {
            names = names.filter((n) => n !== name);
            renderChips();
            changed();
            if (!list.classList.contains("hidden")) openSuggestions();
          },
        })
      )
    );
  }

  function add(raw) {
    const name = normalizeTagName(raw);
    if (!name || name.length > TAG_NAME_MAX) return false;
    const existing = findCachedTag(name);
    if (!existing && !allowCreate) return false;
    // An existing tag is shown under its stored spelling.
    const display = existing ? existing.name : name;
    if (has(display)) return true; // a duplicate is consumed, not added
    names.push(display);
    renderChips();
    changed();
    return true;
  }

  function closeSuggestions() {
    list.classList.add("hidden");
    active = -1;
  }

  function paintActive() {
    [...list.children].forEach((li, i) => li.classList.toggle("active", i === active));
    if (active >= 0) list.children[active]?.scrollIntoView({ block: "nearest" });
  }

  function openSuggestions() {
    const query = tagKey(input.value);
    shown = tagsCache.filter((tag) => !has(tag.name) && (!query || tagKey(tag.name).includes(query)));
    active = -1;
    list.replaceChildren(
      ...shown.map((tag) => {
        const li = document.createElement("li");
        li.className = "tag-suggestion";
        li.setAttribute("role", "option");
        li.textContent = tag.name;
        li.addEventListener("click", () => {
          add(tag.name);
          input.value = "";
          openSuggestions();
        });
        return li;
      })
    );
    list.classList.toggle("hidden", !shown.length);
  }

  // Adds whatever is typed but not yet a chip. True when the input was empty.
  function commitPending() {
    if (!normalizeTagName(input.value)) {
      input.value = "";
      return true;
    }
    if (add(input.value)) input.value = "";
    return false;
  }

  input.addEventListener("input", () => {
    const value = input.value;
    if (value.includes(",")) {
      // A pasted "a, b" adds both; whatever follows the last comma stays typed.
      const parts = value.split(",");
      input.value = parts.pop();
      parts.forEach((part) => add(part));
    }
    openSuggestions();
  });

  input.addEventListener("keydown", (event) => {
    // An IME is still composing: Enter or comma belongs to it, not to us.
    if (event.isComposing) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (list.classList.contains("hidden")) openSuggestions();
      if (!shown.length) return;
      active = event.key === "ArrowDown"
        ? Math.min(active + 1, shown.length - 1)
        : Math.max(active - 1, -1);
      paintActive();
    } else if (event.key === "Enter") {
      // Never submit the surrounding form from here.
      event.preventDefault();
      // A picker that only takes existing tags reads partial text as "the
      // first match", since the text itself can never become a tag.
      const pick = active >= 0 ? shown[active]
        : (!allowCreate && normalizeTagName(input.value) && !findCachedTag(input.value) ? shown[0] : null);
      if (pick) {
        add(pick.name);
        input.value = "";
        openSuggestions();
      } else if (commitPending()) {
        if (onSubmit) onSubmit();
      } else {
        openSuggestions();
      }
    } else if (event.key === ",") {
      event.preventDefault();
      commitPending();
      openSuggestions();
    } else if (event.key === "Escape") {
      // The open list goes first — not the editor, not the dialog around the
      // field; a second Esc then cancels.
      if (!list.classList.contains("hidden")) {
        event.preventDefault();
        event.stopPropagation();
        closeSuggestions();
      } else if (onCancel) {
        event.preventDefault();
        event.stopPropagation();
        onCancel();
      }
    } else if (event.key === "Backspace" && !input.value && names.length) {
      names = names.slice(0, -1);
      renderChips();
      changed();
    }
  });

  // Suggestions follow the server: re-read the list when the field is entered.
  root.addEventListener("focusin", (event) => {
    if (event.relatedTarget instanceof Node && root.contains(event.relatedTarget)) return;
    openSuggestions();
    void loadTags().then(() => {
      if (chipState() !== paintedAs) renderChips();
      if (root.contains(document.activeElement)) openSuggestions();
    });
  });

  root.addEventListener("focusout", (event) => {
    if (event.relatedTarget instanceof Node && root.contains(event.relatedTarget)) return;
    closeSuggestions();
    if (allowCreate) commitPending();
    if (onLeave) onLeave();
  });

  // A press anywhere in the field but the input (a chip, the gaps) must not
  // blur the input — leaving the field saves a card's editor — so the focus
  // stays, and the click hands it to the input if it was elsewhere.
  root.addEventListener("mousedown", (event) => {
    if (event.target !== input) event.preventDefault();
  });
  root.addEventListener("click", (event) => {
    if (event.target instanceof Element && event.target.closest("button, .tag-suggestions")) return;
    input.focus();
  });

  const field = {
    el: root,
    input,
    getNames: () => names.slice(),
    setNames(values) {
      names = [];
      (Array.isArray(values) ? values : []).forEach((name) => {
        const clean = normalizeTagName(name);
        if (clean && !has(clean)) names.push(clean);
      });
      input.value = "";
      renderChips();
    },
    addNames(values) {
      let any = false;
      (Array.isArray(values) ? values : []).forEach((name) => {
        if (!has(name) && add(name)) any = true;
      });
      return any;
    },
    // A tag renamed (`to` a name) or deleted (`to` null) elsewhere. Returns
    // whether the field held it; the caller decides whether that is a change.
    replaceName(from, to) {
      const i = names.findIndex((n) => tagKey(n) === tagKey(from));
      if (i < 0) return false;
      const elsewhere = to !== null && names.some((n, j) => j !== i && tagKey(n) === tagKey(to));
      if (to === null || elsewhere) names.splice(i, 1);
      else names[i] = to;
      renderChips();
      return true;
    },
    removeNames(values) {
      const keys = new Set((Array.isArray(values) ? values : []).map(tagKey));
      const kept = names.filter((n) => !keys.has(tagKey(n)));
      if (kept.length === names.length) return;
      names = kept;
      renderChips();
      changed();
    },
    commitPending,
    focus: () => input.focus(),
  };
  field.setNames(initial);
  return field;
}

// The new-task form's field. Built at load so bootstrap's preset apply finds it.
const formTagField = document.getElementById("task-tags-field")
  ? createTagField({ container: document.getElementById("task-tags-field") })
  : null;

// The names the last applied preset put into the form (not those the user
// already had). Choosing another preset takes these back out first, so the
// form never carries one preset's tags into another's "Save changes".
let presetTagContribution = [];

// Swap the previous preset's contribution for this preset's tags.
function applyPresetTags(ids) {
  if (!formTagField) return;
  formTagField.removeNames(presetTagContribution);
  const incoming = tagNamesForIds(ids);
  const had = new Set(formTagField.getNames().map(tagKey));
  formTagField.addNames(incoming);
  presetTagContribution = incoming.filter((name) => !had.has(tagKey(name)));
}

// A user preset's tags, by current name; system presets carry none.
function presetTagNames(preset) {
  if (!preset || preset.source !== "user") return [];
  return tagNamesForIds(preset.options && preset.options.tags);
}

// After a create the field starts over from the chosen preset's tags, the way
// the preset filled it in the first place.
function resetFormTags() {
  if (!formTagField) return;
  presetTagContribution = presetTagNames(findPreset(selectedPresetRef));
  formTagField.setNames(presetTagContribution);
}

// ---- tag filters (task list and library) ----
// The tag field limited to existing tags, plus an all/any choice that only
// shows once two or more tags are chosen (with one they mean the same).

function tagMatchSeg(scope) {
  return document.getElementById(scope === "tasks" ? "filter-tags-match" : "library-tags-match");
}

function tagFilterNames(scope) {
  const field = tagFilters[scope].field;
  return field ? field.getNames() : [];
}

function syncTagMatch(scope) {
  const seg = tagMatchSeg(scope);
  if (!seg) return;
  seg.classList.toggle("hidden", tagFilterNames(scope).length < 2);
  seg.querySelectorAll("button[data-match]").forEach((btn) => {
    const on = btn.dataset.match === tagFilters[scope].match;
    btn.classList.toggle("active", on);
    btn.setAttribute("aria-pressed", String(on));
  });
}

// Sets the filter without firing its change (a restore or a reset).
function setTagFilter(scope, names, match) {
  const f = tagFilters[scope];
  f.match = match === "any" ? "any" : "all";
  if (f.field) f.field.setNames(names);
  syncTagMatch(scope);
}

/** The tag filter as query params: one `tag` per chosen tag and, with two or
 *  more, `tag_match`. Every request of that list sends it, like q and dates. */
function appendTagParams(params, scope) {
  const names = tagFilterNames(scope);
  names.forEach((name) => params.append("tag", name));
  if (names.length >= 2) params.set("tag_match", tagFilters[scope].match);
  return params;
}

function buildTagFilter(scope, hostId, onChange) {
  const host = document.getElementById(hostId);
  if (!host) return;
  const f = tagFilters[scope];
  f.field = createTagField({
    container: host,
    allowCreate: false,
    onChange: () => {
      syncTagMatch(scope);
      onChange();
    },
  });
  // A filter picks from what exists, so it is labelled "Tags", not "Add a tag".
  f.field.input.setAttribute("data-i18n-placeholder", "tags.label");
  f.field.input.placeholder = t("tags.label");
  tagMatchSeg(scope)?.querySelectorAll("button[data-match]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (f.match === btn.dataset.match) return;
      f.match = btn.dataset.match;
      syncTagMatch(scope);
      onChange();
    });
  });
  syncTagMatch(scope);
}

buildTagFilter("tasks", "filter-tags", () => onFilterChanged());
buildTagFilter("library", "library-tags", () => reloadLibraryFiltered(0));

// After the user's tags loaded: drop filter tags that no longer exist (deleted,
// or another user's after a switch) and repaint the rest under their stored
// spelling — chips restored before the list arrived painted as new. Silent:
// the caller is about to load the lists anyway.
function pruneTagFilters() {
  if (!tagsLoadedOk) return;
  for (const scope of ["tasks", "library"]) {
    const f = tagFilters[scope];
    if (!f.field) continue;
    const kept = f.field.getNames().map(findCachedTag).filter(Boolean).map((tag) => tag.name);
    setTagFilter(scope, kept, f.match);
  }
  saveFilters();
  syncFilterChrome();
}

// ---- tags on cards ----

function renderTaskTags(taskEl) {
  if (!taskEl || taskEl._editingTags) return;
  const row = taskEl.querySelector(".task-tags");
  if (!row) return;
  const tags = (taskEl._runtime && taskEl._runtime.tags) || [];
  row.replaceChildren(...tags.map((tag) => buildTagChip(tag.name)));
  row.classList.toggle("hidden", !tags.length);
}

// A card's tags changed: its runtime, and for a library card the recording the
// list holds, or the next repaint or re-render would bring the old ones back.
function setCardTags(card, tags) {
  if (!card) return;
  if (card._runtime) card._runtime.tags = tags;
  if (card._recording) {
    card._recording = { ...card._recording, tags };
    const id = String(card._recording.id);
    libraryItems = libraryItems.map((r) => (String(r.id) === id ? card._recording : r));
  }
  renderTaskTags(card);
}

// Task cards save through the task, library cards through their recording —
// a detached recording has no task to go through.
async function saveCardTags(taskEl, names) {
  const recordingId = cardRecordingId(taskEl);
  const url = recordingId
    ? `/api/recordings/${encodeURIComponent(recordingId)}/tags`
    : `/api/tasks/${encodeURIComponent(taskEl._runtime.id)}/tags`;
  const answer = await api(url, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ names }),
  });
  return tagList(answer);
}

// The card editor's inline error, kept under the field so it dies with it.
function showCardTagsError(host, text) {
  let el = host.querySelector(".tag-row-error");
  if (!el) {
    if (!text) return;
    el = document.createElement("p");
    el.className = "tag-row-error hidden";
    el.setAttribute("role", "alert");
    host.appendChild(el);
  }
  showInlineError(el, text);
}

function enterTagsEdit(taskEl) {
  const row = taskEl.querySelector(".task-tags");
  const host = taskEl.querySelector(".task-tags-edit");
  if (!row || !host || !taskEl._runtime || taskEl._editingTags) return;
  taskEl._editingTags = true;
  // Esc tears the field down, and that must not then save on the blur it causes.
  let closed = false;
  let saving = false;
  const finish = () => {
    closed = true;
    taskEl._editingTags = false;
    host.classList.add("hidden");
    host.replaceChildren();
    renderTaskTags(taskEl);
  };
  const save = async () => {
    if (closed || saving) return;
    saving = true;
    showCardTagsError(host, "");
    field.commitPending();
    let tags;
    try {
      tags = await saveCardTags(taskEl, field.getNames());
    } catch (err) {
      // Keep the editor open so the user can retry or cancel.
      saving = false;
      console.error("saving tags failed", err);
      showCardTagsError(host, apiErrorDetail(err) || t("tags.save_failed"));
      return;
    }
    finish();
    setCardTags(taskEl, tags);
    // The same recording's card in the other list, when it is loaded.
    const other = taskEl.dataset.cardKind === "recording"
      ? (taskEl.dataset.sourceTaskId ? findTaskEl(taskEl.dataset.sourceTaskId) : null)
      : findLibraryCardForTask(taskEl._runtime.id);
    if (other && other !== taskEl) setCardTags(other, tags);
    void loadTags();
  };
  const field = createTagField({
    container: host,
    initial: (taskEl._runtime.tags || []).map((tag) => tag.name),
    onSubmit: () => void save(),
    onLeave: () => void save(),
    onCancel: () => {
      if (!closed && !saving) finish();
    },
  });
  row.classList.add("hidden");
  host.classList.remove("hidden");
  field.focus();
}

const taskFormError = document.getElementById("task-form-error");

function showTaskFormError(message) {
  if (!taskFormError) return;
  taskFormError.textContent = message;
  taskFormError.classList.remove("hidden");
}

function clearTaskFormError() {
  if (!taskFormError) return;
  taskFormError.textContent = "";
  taskFormError.classList.add("hidden");
}

// Chrome throws these DOMExceptions when a File selected earlier can no longer
// be read: the file was modified/moved/deleted after selection, or it is an
// unsynced cloud placeholder (OneDrive/Google Drive "files on demand").
function isFileReadError(err) {
  return err instanceof DOMException
    && ["NotReadableError", "NotFoundError", "SecurityError"].includes(err.name);
}

async function createTask(event) {
  event.preventDefault();
  clearTaskFormError();
  const isFile = getSourceType() === "file";
  const fileInput = document.getElementById("file-input");
  let created = null;
  // Typed but not yet a chip still counts: the user saw it in the field.
  if (formTagField) formTagField.commitPending();
  const tags = formTagField ? formTagField.getNames() : [];
  try {
    if (isFile && fileInput) {
      const selected = stagedFiles.length ? stagedFiles.slice() : Array.from(fileInput.files || []);
      if (!selected.length) {
        showTaskFormError(t("upload.file_unreadable"));
        return;
      }
      // Probe one byte of each before starting: a stale file reference fails
      // here with a clear message instead of mid-upload (covers the
      // single-shot XHR path, which reads the file natively and only reports
      // a generic network error).
      for (const file of selected) {
        await file.slice(0, 1).arrayBuffer();
      }
      // audio_only is a yt-dlp download hint: DownloadStep skips the download
      // entirely for an uploaded file, so the flag is meaningless here. Drop it
      // at the boundary rather than clearing the control — the form keeps the
      // user's choice for presets and for switching back to a URL source.
      const fields = {
        language: form.language.value || "",
        audio_only: false,
        transcript: form.transcript.checked,
        diarize: form.diarize.checked,
        prompts: JSON.stringify(getSelectedPrompts()),
        delivery: JSON.stringify(selectedDeliveryRefs(deliverySelect)),
        display_name: "",
        // An array, unlike prompts/delivery above: /api/uploads/init takes a
        // real list; only the multipart form below needs it encoded.
        tags,
      };
      if (selected.length > 1) {
        // A set of 2+ files is always a multi-file recording: upload it as
        // one session with per-file chunking (vts-vm0). Only a single
        // selection takes the existing single-shot/chunked-by-threshold path.
        created = await uploadFilesChunked(selected, fields);
      } else {
        const file = selected[0];
        const threshold = uploadConfig && Number.isFinite(uploadConfig.chunked_threshold_bytes)
          ? uploadConfig.chunked_threshold_bytes
          : Infinity; // no config -> always single-shot (unchanged behavior)
        if (file.size > threshold) {
          created = await uploadFileChunked(file, fields);
        } else {
          const fd = new FormData();
          fd.append("file", file);
          if (fields.language) fd.append("language", fields.language);
          fd.append("audio_only", fields.audio_only ? "true" : "false");
          fd.append("transcript", fields.transcript ? "true" : "false");
          fd.append("diarize", fields.diarize ? "true" : "false");
          fd.append("prompts", fields.prompts);
          fd.append("delivery", fields.delivery);
          fd.append("tags", JSON.stringify(fields.tags));
          created = await uploadFileWithProgress(fd, file.name);
        }
      }
    } else {
      const payload = {
        url: form.url.value,
        language: form.language.value || null,
        audio_only: form.audio_only.checked,
        transcript: form.transcript.checked,
        diarize: form.diarize.checked,
        speaker_no_manual_stop: form.speaker_no_manual_stop.checked,
        prompts: getSelectedPrompts(),
        delivery: selectedDeliveryRefs(deliverySelect),
        tags,
      };
      created = await api("/api/tasks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
    }
  } catch (err) {
    if (isFileReadError(err)) {
      if (fileInput) fileInput.value = "";
      clearStagedFiles();
      showTaskFormError(t("upload.file_unreadable"));
    } else {
      showTaskFormError(t("upload.failed", { message: apiErrorText(err) }));
    }
    return;
  }
  form.reset();
  clearStagedFiles();
  form.transcript.checked = true;
  resetPromptSelection();
  resetDeliverySelection();
  resetFormTags();
  // The create may have made new tags; suggestions should know them.
  void loadTags();
  syncSummaryToggle();
  syncSourceType();
  if (created && created.id) {
    // Claim it before rendering, so a task_status event still in flight for
    // this task cannot flag it as new (vts-3iw).
    state.taskPaging.ownIds.add(String(created.id));
    // A newly submitted task can fall outside the active filter; showing it
    // anyway would put a row in the list that a reload then removes.
    if (typeof taskMatchesFilters !== "function" || taskMatchesFilters(created)) {
      prependTaskCard(created);
    }
    updateHeadTail();
    forgetOwnTask(created.id);
    void reconcileCreatedTask(String(created.id));
    void refreshQueuePositions();
  } else {
    await loadFirstPage();
  }
}

function syncSummaryToggle() {
  const disabled = !form.transcript.checked;
  // Language only feeds the transcription/summarization steps, which do not run
  // without a transcript. Dim it alongside the prompts so the dependency reads,
  // but never clear the value: currentFormOptions() reads it, so clearing would
  // mark a preset dirty and let a later save overwrite it (see vts-86k).
  const languageControl = document.getElementById("language-control");
  if (languageControl) {
    languageControl.classList.toggle("disabled", disabled);
  }
  form.language.disabled = disabled;
  // Diarization labels transcript segments, so it cannot run without one — the
  // API rejects that pair outright ("diarize requires transcript"). Dim it like
  // the language control, and for the same reason never clear the checkbox:
  // currentFormOptions() reads it, so clearing would mark a preset dirty (vts-86k).
  const diarizePill = document.getElementById("diarize-pill");
  if (diarizePill) {
    diarizePill.classList.toggle("disabled", disabled);
  }
  form.diarize.disabled = disabled;
  syncSpeakerNoManualStopToggle();
  if (!promptSelect) {
    return;
  }
  promptSelect.classList.toggle("disabled", disabled);
  const toggle = promptSelect.querySelector(".prompt-select-toggle");
  if (toggle) {
    toggle.disabled = disabled;
  }
  promptSelect.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
    cb.disabled = disabled;
  });
  if (disabled) {
    setPromptPopoverOpen(promptSelect, false);
  }
}

// "Don't stop for review" only means anything when diarize actually runs (the
// API rejects speaker_no_manual_stop without diarize). Never clear the value
// on disable — same reasoning as diarize itself (vts-86k): currentFormOptions()
// reads it directly, so clearing would mark a preset dirty on a mere toggle.
function syncSpeakerNoManualStopToggle() {
  const disabled = !form.diarize.checked || form.diarize.disabled;
  const pill = document.getElementById("speaker-no-manual-stop-pill");
  if (pill) {
    pill.classList.toggle("disabled", disabled);
  }
  form.speaker_no_manual_stop.disabled = disabled;
}

function apiBatchPost(url, body, method = "POST") {
  return api(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

async function pauseTask(taskId) {
  await apiBatchPost("/api/tasks/pause", { task_ids: [taskId] });
  await loadTasks();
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
  await loadTasks();
}

async function removeTask(taskId) {
  const confirmed = window.confirm(t("confirm.delete"));
  if (!confirmed) {
    return;
  }
  const outcome = await apiBatchPost("/api/tasks", { task_ids: [taskId] }, "DELETE");
  // The library shows the same recording under its own card, which carries no
  // data-task-id on purpose (see renderLibraryList), so findTaskEl below never
  // reaches it: deleting from the library left the card standing until a manual
  // refresh (reported 2026-10-11). Dropped only on an answer of "deleted" — the
  // endpoint answers 200 with "not_found" for an id it did not delete, and a
  // card removed on that would be a lie about the user's data.
  if (outcome?.results?.[String(taskId)] === "deleted") {
    dropLibraryCardForTask(taskId);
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
  taskEl.remove();
  if (!taskList.querySelector(".task")) {
    // That was the last card on screen. updateHeadTail() would now read an
    // empty list and null the cursor, and a null tail is what BOTH
    // #task-load-more (hidden) and loadNextPage() (returns at once) read as
    // "there is no next page" — so every row below would be unreachable until
    // something unrelated rebuilt the list. Normally the sentinel observer
    // refills the list long before it runs dry; the reachable way in is a page
    // fetch that already failed, after which this is the only card left.
    // The full path costs one request on a screen that has nothing to preserve
    // anyway, and it restores the empty-state line that renderTasks() ends on.
    await loadTasks();
    return;
  }
  // The cursors are derived from the first and last card in the DOM, so they
  // must be recomputed: deleting the tail would otherwise leave paging asking
  // for rows after a task that no longer exists.
  updateHeadTail();
  updateSentinel();
  void refreshTasksCount(state.taskPaging.epoch);
}

function buildMediaFilename(taskId, sourceTitle, serverFilename) {
  const ext = serverFilename ? serverFilename.replace(/^.*(\.[^.]+)$/, "$1") : "";
  const base = sourceTitle && sourceTitle.trim()
    ? sourceTitle.trim().replace(/[\\/:*?"<>|]/g, "_").replace(/\s+/g, " ").slice(0, 200)
    : String(taskId || "media").replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 36) || "media";
  return base + ext;
}

async function downloadMedia(taskId, sourceTitle, btn) {
  if (btn) btn.classList.add("loading");
  try {
    const headers = { "X-Forwarded-User": state.authUser };
    const resp = await fetch(buildPath(`/api/tasks/${encodeURIComponent(taskId)}/media`), { headers });
    if (!resp.ok) {
      return;
    }
    const disposition = resp.headers.get("Content-Disposition") || "";
    const match = disposition.match(/filename\*?=['"]?(?:UTF-8'')?([^'";]+)['"]?/i);
    const serverFilename = match ? decodeURIComponent(match[1]) : "";
    const filename = buildMediaFilename(taskId, sourceTitle, serverFilename);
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

async function archiveTask(taskId) {
  const confirmed = window.confirm(t("confirm.archive"));
  if (!confirmed) {
    return;
  }
  await apiBatchPost("/api/tasks/archive", { task_ids: [taskId] });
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

async function restartSummary(taskId, mode = "full") {
  const confirmKey = mode === "final_only" ? "confirm.restart_summary_final" : "confirm.restart_summary";
  const confirmed = window.confirm(t(confirmKey));
  if (!confirmed) {
    return;
  }
  const result = await apiBatchPost(
    "/api/tasks/" + encodeURIComponent(taskId) + "/restart_summary", { mode });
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
async function resyncAfterReconnect() {
  const cards = Array.from(document.querySelectorAll(".task"));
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
  try {
    fresh = await api(`/api/tasks?limit=${state.taskPaging.pageSize}`);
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
  // Anything on the fresh page we don't have a card for was created while the
  // stream was down; prepend it rather than rebuilding.
  const known = new Set(cards.map((el) => el.dataset.taskId));
  fresh
    .filter((task) => task && task.id && !known.has(String(task.id)))
    .reverse()
    .forEach((task) => prependTaskCard(task));
  updateHeadTail();
  void refreshQueuePositions();
}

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
  if (runtime.baseStatus === statusBefore && String(task.status || "") !== statusBefore) {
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
  if (runtime.awaitingStep === "match_speakers" && statusPred.needsInput(runtime.baseStatus)) {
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

function patchTaskProgress(taskId, phase, payload) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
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
  renderTaskRuntime(taskEl);
}

function patchSegmentProgress(taskId, current, total) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
  runtime.segment.current = Number(current) || 0;
  runtime.segment.total = Number(total) || 0;
  // specific status, not a group: only a running task emits segment progress.
  if (runtime.baseStatus === "running" && !runtime.currentStepName) {
    runtime.currentStepName = "segment_audio";
  }
  renderTaskRuntime(taskEl);
}

function patchTaskPhase(taskId, phase, status) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
  const phaseName = String(phase || "").toLowerCase();
  const phaseStatus = String(status || "").toLowerCase();
  if (phaseStatus === "running" && (phaseName === "video" || phaseName === "audio") && !runtime.currentStepName) {
    runtime.currentStepName = "download";
  }
  runtime.mediaPhase = phaseStatus === "running" ? phaseName : "";
  renderTaskRuntime(taskEl);
}

function patchLlamaModelProgress(taskId, status) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
  runtime.llamaStatus = status === "loading" ? "loading" : status === "ready" ? "ready" : "idle";
  if (runtime.llamaStatus === "loading" && !runtime.currentStepName) {
    runtime.currentStepName = "prepare_llama_model";
    runtime.currentStepStartedAt = Date.now();
  }
  renderTaskRuntime(taskEl);
}

function patchTranscribeProgress(taskId, current, total) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
  runtime.transcribe.current = Number(current) || 0;
  runtime.transcribe.total = Number(total) || 0;
  renderTaskRuntime(taskEl);
}

function patchSummaryProgress(taskId, current, total) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
  runtime.summary.current = Number(current) || 0;
  runtime.summary.total = Number(total) || 0;
  renderTaskRuntime(taskEl);
}

function patchDiarizeProgress(taskId, step, current, total) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
  // The step matters: only "embeddings" carries a total, so the render branch
  // reads it to decide between a percentage and a running indicator.
  runtime.diarize.step = String(step || "");
  runtime.diarize.current = Number(current) || 0;
  runtime.diarize.total = Number(total) || 0;
  if (runtime.diarize.step === "embeddings" && runtime.diarize.total > 0) {
    const reached = Math.min(1, runtime.diarize.current / runtime.diarize.total);
    runtime.diarize.peak = Math.max(runtime.diarize.peak || 0, reached);
  }
  renderTaskRuntime(taskEl);
}

function appendStreamingText(taskId, readyFlag, panelKey, promptKey, text, separator) {
  const taskEl = findTaskEl(taskId);
  if (!taskEl || !taskEl._runtime) {
    return;
  }
  const runtime = taskEl._runtime;
  if (!runtime[readyFlag]) {
    runtime[readyFlag] = true;
    renderTaskRuntime(taskEl);
  }
  const panel = taskEl._elements && taskEl._elements[panelKey];
  if (!panel) {
    return;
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
  bumpStreamingChars(taskId, "transcriptChars", text, " ");
}

function appendRedactedSegment(taskId, text) {
  appendStreamingText(taskId, "redactedReady", "redactedPanel", "tab.prompt_redacted", text, "\n");
  bumpStreamingChars(taskId, "redactedChars", text, "\n");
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
function bumpStreamingChars(taskId, field, text, joiner) {
  const taskEl = findTaskEl(taskId);
  const runtime = taskEl && taskEl._runtime;
  if (!runtime) return;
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
    if (!findTaskEl(payload.task_id)) {
      void maybeFlagNewerTask(payload.task_id);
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

async function loadMe() {
  let me;
  try {
    me = await api("/api/me");
  } catch (error) {
    if (state.actingAs) {
      state.actingAs = "";
      localStorage.removeItem("vts_as_user");
      me = await api("/api/me");
    } else {
      throw error;
    }
  }
  state.me = me;
  state.authUser = String(me.requested_by || state.authUser);
  localStorage.setItem("vts_auth_user", state.authUser);
  // The admin marker is a badge now, not a suffix glued onto the username:
  // appending it meant the mono value contained prose, and it could not be
  // styled apart from the address it followed.
  authUserLabel.textContent = String(me.requested_by || "");
  document.getElementById("auth-admin-badge")?.classList.toggle("hidden", !me.is_admin);
  if (!state.actingAs && me.acting_as !== me.requested_by) {
    state.actingAs = me.acting_as;
    localStorage.setItem("vts_as_user", state.actingAs);
  }
}

async function loadAdminPanel() {
  if (!adminControls || !adminSelect) {
    return;
  }
  if (!state.me || !state.me.is_admin) {
    adminControls.classList.add("hidden");
    return;
  }
  adminControls.classList.remove("hidden");
  const response = await api("/api/admin/users").catch(() => ({ users: [] }));
  const users = new Set(response.users || []);
  users.add(state.me.requested_by);
  if (state.me.acting_as) {
    users.add(state.me.acting_as);
  }
  const sortedUsers = Array.from(users).sort((a, b) => a.localeCompare(b));
  adminSelect.innerHTML = "";
  sortedUsers.forEach((user) => {
    const option = document.createElement("option");
    option.value = user;
    option.textContent = user;
    adminSelect.appendChild(option);
  });
  adminSelect.value = state.me.acting_as;
}

async function applyAdminUser() {
  if (!adminSelect || !state.me) {
    return;
  }
  const selected = adminSelect.value.trim();
  if (!selected) {
    return;
  }
  if (selected === state.me.requested_by) {
    state.actingAs = "";
    localStorage.removeItem("vts_as_user");
  } else {
    state.actingAs = selected;
    localStorage.setItem("vts_as_user", state.actingAs);
  }
  await refreshAll();
}

async function resetAdminUser() {
  state.actingAs = "";
  localStorage.removeItem("vts_as_user");
  await refreshAll();
}

async function refreshAll() {
  await checkServerVersion();
  await loadMe();
  await loadAdminPanel();
  try {
    const cfg = await api("/api/status-config");
    if (cfg && cfg.status_flags) window.statusPred.setFlags(cfg.status_flags);
    if (cfg && Number.isFinite(cfg.tasks_page_size)) {
      state.taskPaging.pageSize = cfg.tasks_page_size;
    }
  } catch { /* predicates degrade to false; loadTasks still renders */ }
  // Tags are per-user (vts-qwcj). Start from nothing, so a failed load for a
  // new user never leaves the previous user's list looking loaded; and load
  // them before the lists, whose tag filters are checked against them.
  tagsCache = [];
  tagsLoadedOk = false;
  await loadTags();
  pruneTagFilters();
  // Prompts, delivery and presets are PER-USER, and refreshAll() is what runs on
  // an impersonation change — so they have to reload here. They used to be
  // bootstrap-only: switching user (or dropping impersonation) reloaded the task
  // list but left the previous user's prompts, destinations and presets in the
  // caches, which then showed in the composer and in every manager dialog.
  // Before loadTasks(): a task's finalize step labels resolve through
  // promptsCache, so a stale cache renders the wrong names on first paint.
  await loadPrompts();
  // Variants come with the adapters, and they are PER-USER too: the list
  // includes this user's own prompts. Loading only the entities left
  // deliveryState.variants empty everywhere except the delivery manager
  // (the one place that called loadDeliveryAdapters), so every other menu
  // showed the raw stored value — "user:<uuid>" for a prompt, and even
  // "redacted" untranslated for a fixed variant.
  // Together, not one after the other: the adapters (with the variants) and
  // the destinations come from different endpoints and neither reads the
  // other's result, so serialising them only added a round-trip to every
  // refresh (vts-4kcc). Both swallow their own failures, so neither can reject
  // this Promise.all and take the other down with it.
  await Promise.all([loadDeliveryAdapters(), loadDeliveryEntities()]);
  renderDeliverySelectors();
  await loadTasks();
  // The library is per-user like everything above, and refreshAll() is the
  // impersonation path — but it was loaded once, lazily, and never again, so
  // switching user kept showing the previous user's recordings (reported
  // 2026-10-11). Reset it, and reload now only if it is on screen; otherwise
  // the next visit to the tab loads it fresh.
  //
  // Only when the list belongs to someone else, though: refreshAll() also runs
  // at boot, and a Library click that landed while the boot was still inside
  // loadTasks() has already started this user's load — resetting it here threw
  // that load away and fetched the list a second time (vts-h96t).
  if (libraryScope !== state.actingAs) {
    resetLibraryState();
  }
  if (document.getElementById("view-library")?.hidden === false && libraryScope === null) {
    await loadLibrary();
  }
  // The preset applied below maps its tag ids to names through the tag list
  // loaded above; the previous user's chips go (vts-qwcj).
  if (formTagField) formTagField.setNames([]);
  presetTagContribution = [];
  // After loadTasks(), matching bootstrap's order: loadPresets() applies the
  // default preset to the composer and reads the delivery data loaded above.
  await loadPresets();
  connectEvents();
  startVersionWatcher();
  startDurationTicker();
}

// Entries that change state in place instead of opening a dialog: clicking one
// must NOT close the menu, or cycling the theme through its three states means
// reopening the menu twice. Everything else closes it, including a click on the
// page background.
// Closing a task menu has to lower its card too. The card is raised with
// .menu-open (z-index) so its panel paints over the cards below; closing only
// the panel left the card raised, and a card raised for nothing covers the
// menu a neighbour opens later — its entries ended up hidden under it.
function closeAllMenus() {
  document.querySelectorAll(".btn-menu.open").forEach((m) => m.classList.remove("open"));
  document.querySelectorAll(".task.menu-open").forEach((card) => {
    card.classList.remove("menu-open");
    card.querySelector(".task-menu-btn")?.setAttribute("aria-expanded", "false");
  });
}

const MENU_KEEPS_OPEN = new Set(["theme-toggle-btn", "locale-toggle-btn", "push-toggle-btn"]);

document.addEventListener("click", (event) => {
  const keepOpen =
    event.target instanceof Element &&
    MENU_KEEPS_OPEN.has(event.target.closest("button")?.id || "");
  if (!keepOpen) {
    closeAllMenus();
    const hdrBtn = document.getElementById("header-menu-btn");
    if (hdrBtn) hdrBtn.setAttribute("aria-expanded", "false");
  }
  // Close any open prompt-select popover whose container does not contain the click.
  document.querySelectorAll(".prompt-select.open").forEach((container) => {
    if (!container.contains(event.target)) {
      setPromptPopoverOpen(container, false);
    }
  });
});

// The button that opens the menu a given element sits in (task kebab, header
// burger): both wrappers hold it as their direct aria-haspopup child.
function menuToggleFor(el) {
  return el?.closest(".btn-menu-wrapper")?.querySelector(":scope > button[aria-haspopup]") || null;
}

// Escape closes whatever popover or menu is open and puts focus back on the
// button that opened it. The task and header menus had no Escape at all, and
// the popovers that did dropped focus on <body>, so a keyboard user had to tab
// in from the top of the page again. Handled here, the key does not also close
// a dialog the popover sits in: the first Escape closes the innermost thing.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  let handled = false;
  document.querySelectorAll(".prompt-select.open").forEach((container) => {
    setPromptPopoverOpen(container, false);
    container.querySelector(".prompt-select-toggle")?.focus({ preventScroll: true });
    handled = true;
  });
  const openMenu = document.querySelector(".btn-menu.open");
  if (openMenu) {
    const toggle = menuToggleFor(openMenu);
    closeAllMenus();
    document.getElementById("header-menu-btn")?.setAttribute("aria-expanded", "false");
    toggle?.focus({ preventScroll: true });
    handled = true;
  }
  if (handled) event.preventDefault();
});

// Closing a dialog returns focus to what opened it. The browser restores focus
// to the element focused before showModal() — but most dialogs open from a menu
// entry, and by the time the dialog closes that entry's menu is hidden, so focus
// fell to <body>. Remember the activator when a dialog opens; on close, if focus
// is lost, give it to the activator, or to its menu's button when the entry
// itself is gone.
let lastActivator = null;
document.addEventListener("click", (event) => {
  const el = event.target instanceof Element ? event.target.closest("button, a, [tabindex]") : null;
  if (el) lastActivator = el;
}, true);

function returnFocusOnClose(dialog) {
  new MutationObserver(() => {
    if (dialog.open) dialog._opener = lastActivator;
  }).observe(dialog, { attributes: true, attributeFilter: ["open"] });
  dialog.addEventListener("close", () => {
    const opener = dialog._opener;
    dialog._opener = null;
    const lost = !document.activeElement || document.activeElement === document.body;
    if (!lost || !opener) return;
    const target = opener.isConnected && opener.offsetParent !== null ? opener : menuToggleFor(opener);
    if (target && target.isConnected && target.offsetParent !== null) target.focus({ preventScroll: true });
  });
}
document.querySelectorAll("dialog").forEach(returnFocusOnClose);

// A tooltip must not outlive the pointer (reported: hover a button, click it,
// move away — the bubble stayed until you clicked somewhere empty).
//
// The cause is that a mouse click FOCUSES the button, and the reveal rule lists
// `:focus` so that touch taps — which have no hover at all — can show a tooltip
// on a phone. Dropping `:focus` would take that away, so instead the mouse case
// is marked: when the pointer leaves a focused tooltip button, it is flagged and
// the CSS hides the bubble while the flag is on. The flag clears when focus
// moves on or the pointer returns, so nothing is permanently suppressed.
document.addEventListener("pointerleave", (event) => {
  const el = event.target;
  if (!(el instanceof HTMLElement) || !el.hasAttribute?.("data-tooltip")) return;
  // Only a real pointer. A touch "tap" also emits pointerleave, and marking
  // there would hide the very tooltip the tap was meant to reveal.
  if (event.pointerType && event.pointerType !== "mouse") return;
  if (document.activeElement === el) el.setAttribute("data-tooltip-dismissed", "");
}, true);

document.addEventListener("pointerenter", (event) => {
  const el = event.target;
  if (el instanceof HTMLElement) el.removeAttribute?.("data-tooltip-dismissed");
}, true);

document.addEventListener("focusout", (event) => {
  const el = event.target;
  if (el instanceof HTMLElement) el.removeAttribute?.("data-tooltip-dismissed");
}, true);

// Tooltips reveal on :focus (deliberately, so touch taps — which have no hover —
// can still show them). But a modal <dialog> moves focus PROGRAMMATICALLY twice,
// and both fire an unwanted tooltip that the user never asked for:
//   - on OPEN, showModal() autofocuses the dialog's first control (the ✕ close
//     button), whose tooltip then flashes clipped at the dialog's top edge;
//   - on CLOSE, focus returns to the trigger that opened the dialog, whose
//     tooltip then hangs until the next click (the "stuck tooltip" screenshot).
// Blur a data-tooltip button that receives such a programmatic focus, but only
// when it is NOT :focus-visible — a real keyboard user (roving focus ring) keeps
// their tooltip, and a later touch tap (outside the just-changed window) keeps
// working too.
function blurIfProgrammaticTooltipFocus(el) {
  if (!(el instanceof HTMLElement)) return;
  if (!el.hasAttribute("data-tooltip")) return;
  let focusVisible = false;
  try {
    focusVisible = el.matches(":focus-visible");
  } catch {
    // :focus-visible unsupported — treat as keyboard focus and leave it be.
    return;
  }
  if (!focusVisible) el.blur();
}

let dialogFocusGuardUntil = 0;
function markDialogFocusGuard() {
  // performance.now avoids Date.now; cleared next frame, so only the synchronous
  // programmatic focus change (open autofocus / close refocus) falls inside it.
  dialogFocusGuardUntil = performance.now() + 100;
  requestAnimationFrame(() => { dialogFocusGuardUntil = 0; });
}

if (typeof HTMLDialogElement !== "undefined") {
  // Wrap both open and close: showModal() autofocuses on open, close() returns
  // focus to the trigger — both synchronous, so marking the guard BEFORE calling
  // native puts that focus change inside the window. (The `close` EVENT fires
  // AFTER focus has already returned, too late to guard from there.)
  for (const name of ["showModal", "close", "requestClose"]) {
    const native = HTMLDialogElement.prototype[name];
    if (typeof native !== "function") continue;
    HTMLDialogElement.prototype[name] = function patchedDialogMethod(...args) {
      markDialogFocusGuard();
      return native.apply(this, args);
    };
  }
}

document.addEventListener("focusin", (event) => {
  if (performance.now() > dialogFocusGuardUntil) return;
  blurIfProgrammaticTooltipFocus(event.target);
});

refreshBtn.addEventListener("click", loadTasks);
form.addEventListener("submit", createTask);
// ---------------------------------------------------------------------------
// Staged file selection.
//
// fileInput.files is a read-only FileList: you cannot drop one entry from it,
// and a fresh pick REPLACES it rather than appending. So the staged File[] here
// is the source of truth, and the input is rebuilt from it via DataTransfer
// (the same trick the share-target handler uses) purely so that native form
// semantics and the existing submit path keep working unchanged.
//
// Order is significant: several files are concatenated in extract_audio, so the
// row number is always shown and the rows can be reordered by dragging.
const stagedFiles = [];

const fileDropEl = document.getElementById("file-drop");
const fileListEl = document.getElementById("file-list");
const fileFootEl = document.getElementById("file-foot");
const fileFootTextEl = document.getElementById("file-foot-text");
const fileEmptyEl = document.getElementById("file-drop-empty");
const fileWarningEl = document.getElementById("file-warning");

function formatFileSize(bytes) {
  const units = ["B", "KB", "MB", "GB"];
  let value = Number(bytes) || 0;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value < 10 && unit > 0 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`;
}

// Identity for dedupe: name + size. Two different recordings can share a name,
// but not a name AND an exact byte count; this is the strongest check available
// without reading the files.
const fileKey = (f) => `${f.name}::${f.size}`;

function showFileWarning(message) {
  if (!fileWarningEl) return;
  fileWarningEl.textContent = message;
  fileWarningEl.classList.toggle("hidden", !message);
}

// Keep the native input in step with the staged array so the existing submit
// path, form.reset() and required-validation all keep working.
function syncFileInput() {
  const input = document.getElementById("file-input");
  if (!input) return;
  const dt = new DataTransfer();
  for (const f of stagedFiles) dt.items.add(f);
  input.files = dt.files;
  input.required = stagedFiles.length === 0 && getSourceType() === "file";
}

function renderStagedFiles() {
  if (!fileListEl || !fileFootEl || !fileEmptyEl) return;
  const has = stagedFiles.length > 0;
  fileEmptyEl.classList.toggle("hidden", has);
  fileListEl.classList.toggle("hidden", !has);
  fileFootEl.classList.toggle("hidden", !has);
  fileListEl.textContent = "";

  stagedFiles.forEach((file, index) => {
    const row = document.createElement("div");
    row.className = "file-row";
    row.setAttribute("role", "listitem");
    row.draggable = true;
    row.dataset.index = String(index);

    const num = document.createElement("span");
    num.className = "file-row-num mono";
    num.textContent = String(index + 1);

    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("viewBox", "0 0 24 24");
    icon.setAttribute("aria-hidden", "true");
    const p1 = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p1.setAttribute("d", "M15 4H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z");
    const p2 = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p2.setAttribute("d", "M14 4v5h5");
    icon.append(p1, p2);

    const name = document.createElement("span");
    name.className = "file-row-name";
    name.textContent = file.name;
    name.title = file.name;

    const size = document.createElement("span");
    size.className = "file-row-size mono";
    size.textContent = formatFileSize(file.size);

    // Keyboard path for reordering: dragging alone would make ordering — which
    // changes the concatenated output — mouse-only.
    const up = document.createElement("button");
    up.type = "button";
    up.className = "icon-btn ghost file-row-move";
    up.disabled = index === 0;
    up.setAttribute("aria-label", t("new_task.file_move_up"));
    up.setAttribute("data-tooltip", t("new_task.file_move_up"));
    up.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5M5 12l7-7 7 7"/></svg>';
    up.addEventListener("click", () => moveStagedFile(index, index - 1));

    const down = document.createElement("button");
    down.type = "button";
    down.className = "icon-btn ghost file-row-move";
    down.disabled = index === stagedFiles.length - 1;
    down.setAttribute("aria-label", t("new_task.file_move_down"));
    down.setAttribute("data-tooltip", t("new_task.file_move_down"));
    down.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M19 12l-7 7-7-7"/></svg>';
    down.addEventListener("click", () => moveStagedFile(index, index + 1));

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "icon-btn ghost file-row-remove";
    remove.setAttribute("aria-label", t("new_task.file_remove"));
    remove.setAttribute("data-tooltip", t("new_task.file_remove"));
    remove.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M6 18 18 6"/></svg>';
    remove.addEventListener("click", () => removeStagedFile(index));

    row.append(num, icon, name, size, up, down, remove);
    fileListEl.appendChild(row);
  });

  if (fileFootTextEl) {
    const total = stagedFiles.reduce((sum, f) => sum + (f.size || 0), 0);
    fileFootTextEl.textContent = t("new_task.file_summary", {
      count: stagedFiles.length,
      size: formatFileSize(total),
    });
  }
  syncFileInput();
}

function addStagedFiles(files) {
  const incoming = Array.from(files || []);
  if (!incoming.length) return;
  const known = new Set(stagedFiles.map(fileKey));
  const duplicates = [];
  for (const file of incoming) {
    const key = fileKey(file);
    if (known.has(key)) {
      duplicates.push(file.name);
      continue;
    }
    known.add(key);
    stagedFiles.push(file);
  }
  // Duplicates are reported rather than dropped silently: picking the same file
  // twice is usually a mistake, and silence looks like the file was lost.
  showFileWarning(
    duplicates.length
      ? t("new_task.file_duplicate", { names: duplicates.join(", "), count: duplicates.length })
      : "",
  );
  renderStagedFiles();
  clearTaskFormError();
}

function removeStagedFile(index) {
  if (index < 0 || index >= stagedFiles.length) return;
  stagedFiles.splice(index, 1);
  showFileWarning("");
  renderStagedFiles();
}

function moveStagedFile(from, to) {
  if (from === to || from < 0 || to < 0 || from >= stagedFiles.length || to >= stagedFiles.length) return;
  const [moved] = stagedFiles.splice(from, 1);
  stagedFiles.splice(to, 0, moved);
  renderStagedFiles();
  // Keep the moved row focused so repeated keyboard moves do not lose the caret.
  const rows = fileListEl?.querySelectorAll(".file-row");
  const target = rows && rows[to];
  target?.querySelector(from < to ? ".file-row-move + .file-row-move" : ".file-row-move")?.focus();
}

function clearStagedFiles() {
  stagedFiles.length = 0;
  showFileWarning("");
  renderStagedFiles();
}

// Drag to reorder. dragover must preventDefault or the drop never fires.
let dragFrom = null;
fileListEl?.addEventListener("dragstart", (e) => {
  const row = e.target instanceof Element ? e.target.closest(".file-row") : null;
  if (!row) return;
  dragFrom = Number(row.dataset.index);
  row.classList.add("dragging");
  e.dataTransfer.effectAllowed = "move";
  // Firefox ignores a drag that sets no data.
  e.dataTransfer.setData("text/plain", String(dragFrom));
});
fileListEl?.addEventListener("dragover", (e) => {
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
});
fileListEl?.addEventListener("drop", (e) => {
  e.preventDefault();
  const row = e.target instanceof Element ? e.target.closest(".file-row") : null;
  if (!row || dragFrom === null) return;
  moveStagedFile(dragFrom, Number(row.dataset.index));
  dragFrom = null;
});
fileListEl?.addEventListener("dragend", () => {
  fileListEl.querySelectorAll(".dragging").forEach((el) => el.classList.remove("dragging"));
  dragFrom = null;
});

// The empty state invites a drop, so the zone has to accept one. Without the
// dragover preventDefault the browser just navigates to the dropped file.
fileDropEl?.addEventListener("dragover", (e) => {
  if (!e.dataTransfer?.types?.includes("Files")) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "copy";
  fileDropEl.classList.add("drag-over");
});
fileDropEl?.addEventListener("dragleave", (e) => {
  // Ignore the events fired while moving between children of the zone.
  if (e.relatedTarget instanceof Node && fileDropEl.contains(e.relatedTarget)) return;
  fileDropEl.classList.remove("drag-over");
});
fileDropEl?.addEventListener("drop", (e) => {
  if (!e.dataTransfer?.files?.length) return;
  e.preventDefault();
  fileDropEl.classList.remove("drag-over");
  addStagedFiles(e.dataTransfer.files);
});

document.getElementById("file-pick-btn")?.addEventListener("click", () => {
  document.getElementById("file-input")?.click();
});
document.getElementById("file-add-btn")?.addEventListener("click", () => {
  document.getElementById("file-input")?.click();
});

document.getElementById("file-input")?.addEventListener("change", (e) => {
  const input = e.target;
  const picked = Array.from(input.files || []);
  // Ignore the programmatic re-assignment made by syncFileInput().
  if (picked.length === stagedFiles.length && picked.every((f, i) => f === stagedFiles[i])) return;
  addStagedFiles(picked);
});
form.url.addEventListener("input", clearTaskFormError);
form.transcript.addEventListener("change", syncSummaryToggle);
document.querySelectorAll('input[name="source-type"]').forEach((el) => {
  el.addEventListener("change", syncSourceType);
});
if (adminApplyBtn) {
  adminApplyBtn.addEventListener("click", applyAdminUser);
}
if (adminResetBtn) {
  adminResetBtn.addEventListener("click", resetAdminUser);
}
document.getElementById("logout-btn")?.addEventListener("click", async () => {
  await fetch("/auth/logout", { method: "POST" });
  window.location.href = "/";
});

// ---------- API tokens ----------

const tokensDialog = document.getElementById("tokens-dialog");
const tokensListEl = document.getElementById("tokens-list");
const tokensCreateForm = document.getElementById("tokens-create-form");
const tokensCreateNameInput = document.getElementById("tokens-create-name");
const tokensCreatedBanner = document.getElementById("tokens-created-banner");
const tokensRawValueEl = document.getElementById("tokens-raw-value");

function renderTokensList(tokens) {
  if (!tokensListEl) return;
  tokensListEl.innerHTML = "";
  if (!tokens.length) {
    const empty = document.createElement("p");
    empty.className = "tokens-empty";
    empty.textContent = t("tokens.empty");
    tokensListEl.appendChild(empty);
    return;
  }
  for (const tok of tokens) {
    const row = document.createElement("div");
    row.className = "tokens-row";

    // Two lines, name first (redesign v2): the name is what the user gave the
    // token and the only thing they recognise it by, so it is the headline.
    // Everything identifying-but-secondary goes on one muted line under it.
    const meta = document.createElement("div");
    meta.className = "tokens-meta";
    const name = document.createElement("span");
    name.className = "tokens-name";
    name.textContent = tok.name;
    meta.appendChild(name);

    const sub = document.createElement("div");
    sub.className = "tokens-sub mono";
    const prefix = document.createElement("span");
    prefix.className = "tokens-prefix";
    prefix.textContent = `${tok.prefix}…`;
    sub.appendChild(prefix);
    // Last use is the actionable fact — it is what tells you whether revoking
    // this token will break something. Creation date was dropped from the row:
    // it never answered a question the user actually had.
    const used = document.createElement("span");
    used.className = "tokens-last-used";
    used.textContent = tok.last_used_at
      ? t("tokens.last_used_at", { when: formatRelativeTime(tok.last_used_at) })
      : t("tokens.never_used");
    sub.appendChild(document.createTextNode(" · "));
    sub.appendChild(used);
    meta.appendChild(sub);
    row.appendChild(meta);

    const revokeBtn = document.createElement("button");
    revokeBtn.type = "button";
    revokeBtn.className = "btn-text tokens-revoke-btn";
    revokeBtn.textContent = t("tokens.revoke");
    revokeBtn.addEventListener("click", async () => {
      if (!window.confirm(t("tokens.revoke_confirm"))) return;
      const resp = await fetch(buildPath(`/api/me/tokens/${encodeURIComponent(tok.id)}`), { method: "DELETE" });
      if (resp.ok) await refreshTokensList();
    });
    row.appendChild(revokeBtn);

    tokensListEl.appendChild(row);
  }
}

async function refreshTokensList() {
  const resp = await fetch(buildPath("/api/me/tokens"));
  if (!resp.ok) return;
  const tokens = await resp.json();
  renderTokensList(tokens);
}

function resetTokensDialog() {
  if (tokensCreatedBanner) tokensCreatedBanner.classList.add("hidden");
  if (tokensRawValueEl) tokensRawValueEl.textContent = "";
  if (tokensCreateNameInput) tokensCreateNameInput.value = "";
}

// ---------------------------------------------------------------------------
// UI language: en -> ru -> de -> en.
//
// Until now the interface language came only from navigator.languages, with no
// way to override it — a German-locale browser could not read the app in
// English. The stored choice wins over detection; clearing it (not offered in
// the UI) falls back to the browser.
//
// The label deliberately carries NO data-i18n: it shows the endonym, which is
// the same string in every locale, and applyI18n() would overwrite it.
const LOCALE_CYCLE = ["en", "ru", "de"];
const LOCALE_ENDONYM = { en: "English", ru: "Русский", de: "Deutsch" };

function syncLocaleControl() {
  const label = document.getElementById("locale-toggle-label");
  if (label) label.textContent = LOCALE_ENDONYM[state.locale] || LOCALE_ENDONYM.en;
}

document.getElementById("locale-toggle-btn")?.addEventListener("click", async () => {
  const next = LOCALE_CYCLE[(LOCALE_CYCLE.indexOf(state.locale) + 1) % LOCALE_CYCLE.length];
  const loaded = await loadLocaleScript(next);
  if (!loaded) return;
  state.locale = next;
  try {
    localStorage.setItem("vts_locale", next);
  } catch (err) {
    /* not persisting is survivable; the current page is already switched */
  }
  applyI18nToPage();
  // applyI18nToPage() only touches [data-i18n] nodes. Labels built in JS —
  // the prompt and delivery pills, which read t() at render time — keep the
  // old language until their widget is rebuilt, so rebuild them here.
  // Both take the current selection as an argument, so re-rendering must not
  // (and does not) reset what the user picked.
  repaintJsBuiltLabels();
  // applyI18nToPage() rewrites every [data-i18n] node, which includes the theme
  // label — re-sync it (and the endonym, which it must NOT translate).
  syncThemeControl(readStoredTheme());
  syncLocaleControl();
});

// Widgets whose visible text is produced by t() in JS rather than by a
// data-i18n attribute. applyI18nToPage() cannot reach them, so every locale
// change has to rebuild them explicitly — passing the CURRENT selection so the
// repaint is purely cosmetic.
function repaintJsBuiltLabels() {
  if (promptSelect) {
    renderPromptMultiselect(promptSelect, promptsCache, getSelectedPrompts());
  }
  if (deliverySelect && deliveryTargetsList().length > 0) {
    renderDeliveryMultiselect(deliverySelect, selectedDeliveryRefs(deliverySelect));
  }
  // The preset pill: its label comes from presetLabel(), which translates a
  // SYSTEM preset through `preset.system.<id>`. The key is translated in every
  // locale, but nothing re-ran it on a switch, so a German UI kept showing the
  // Russian "По умолчанию". updatePresetSaveBtn() repaints the label (and the
  // dirty badge) from the CURRENT selection, so this is purely cosmetic.
  updatePresetSaveBtn();
  // The segmented filter's labels are copied from the select's options, which
  // applyI18nToPage() has just retranslated — copy them across again.
  renderFilterTypeSegments();
  // Task cards render their status text and step labels through t() too.
  document.querySelectorAll(".task").forEach((card) => {
    if (card._runtime && card._elements) renderTaskRuntime(card);
  });
  // The presets MANAGER names a system preset the same way the pill does,
  // through presetLabel() and `preset.system.<id>` — the server sends a fixed
  // English name because the preset has no database row. The pill is already
  // repainted above; an open dialog was not, so it kept showing "Default" in
  // every language. (There was a second updatePresetSaveBtn() call here whose
  // comment claimed the pill ran "below" — it ran above, and the call was a
  // no-op repeat: vts-6rrh.)
  if (presetsDialog?.open) renderPresetsListFromCache();
}

// ---------------------------------------------------------------------------
// Theme: system -> light -> dark -> system.
//
// "System" is the absence of the data-theme attribute, not a third value:
// styles.css themes the dark case through
//   @media (prefers-color-scheme: dark) :root:not([data-theme="light"])
// so no attribute means "follow the OS", and an explicit choice always wins.
// The stored value is therefore only ever "light", "dark", or absent — the
// same contract the inline anti-flash script in index.html reads.
const THEME_CYCLE = ["system", "light", "dark"];
const THEME_LABEL_KEY = { system: "theme.system", light: "theme.light", dark: "theme.dark" };

function readStoredTheme() {
  try {
    const v = localStorage.getItem("vts_theme");
    return v === "light" || v === "dark" ? v : "system";
  } catch (err) {
    // Private mode or storage disabled: behave as if nothing was ever chosen.
    return "system";
  }
}

function applyTheme(mode) {
  const root = document.documentElement;
  if (mode === "light" || mode === "dark") {
    root.setAttribute("data-theme", mode);
  } else {
    root.removeAttribute("data-theme");
  }
  try {
    if (mode === "system") localStorage.removeItem("vts_theme");
    else localStorage.setItem("vts_theme", mode);
  } catch (err) {
    /* not persisting is survivable; the current page still themes correctly */
  }
  syncThemeControl(mode);
}

// The <meta name="theme-color"> pair in index.html is keyed on the OS
// preference, which cannot express "user chose light while the OS is dark".
// Once a manual choice exists we drop the media-scoped tags and pin a single
// value; going back to system restores the pair.
function syncThemeColorMeta(mode) {
  const head = document.head;
  if (!head) return;
  head.querySelectorAll('meta[name="theme-color"]').forEach((el) => el.remove());
  const add = (content, media) => {
    const m = document.createElement("meta");
    m.setAttribute("name", "theme-color");
    m.setAttribute("content", content);
    if (media) m.setAttribute("media", media);
    head.appendChild(m);
  };
  if (mode === "light") add("#c5532a");
  else if (mode === "dark") add("#191512");
  else {
    add("#c5532a", "(prefers-color-scheme: light)");
    add("#191512", "(prefers-color-scheme: dark)");
  }
}

function syncThemeControl(mode) {
  const label = document.getElementById("theme-toggle-label");
  if (label) {
    label.setAttribute("data-i18n", THEME_LABEL_KEY[mode] || THEME_LABEL_KEY.system);
    label.textContent = t(THEME_LABEL_KEY[mode] || THEME_LABEL_KEY.system);
  }
  for (const name of THEME_CYCLE) {
    document.getElementById(`theme-icon-${name}`)?.classList.toggle("hidden", name !== mode);
  }
  syncThemeColorMeta(mode);
}

document.getElementById("theme-toggle-btn")?.addEventListener("click", () => {
  const next = THEME_CYCLE[(THEME_CYCLE.indexOf(readStoredTheme()) + 1) % THEME_CYCLE.length];
  applyTheme(next);
});

// While the choice is "system", a live OS switch must repaint immediately.
// Only the label and meta need touching — the CSS media block already does
// the colours on its own.
window.matchMedia?.("(prefers-color-scheme: dark)")?.addEventListener?.("change", () => {
  if (readStoredTheme() === "system") syncThemeControl("system");
});

syncThemeControl(readStoredTheme());

document.getElementById("tokens-btn")?.addEventListener("click", async () => {
  if (!tokensDialog) return;
  resetTokensDialog();
  await refreshTokensList();
  if (typeof tokensDialog.showModal === "function") {
    tokensDialog.showModal();
  } else {
    tokensDialog.setAttribute("open", "");
  }
});

document.getElementById("tokens-close-btn")?.addEventListener("click", () => {
  tokensDialog?.close();
});

tokensCreateForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = (tokensCreateNameInput?.value || "").trim();
  if (!name) return;
  const resp = await fetch(buildPath("/api/me/tokens"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!resp.ok) return;
  const created = await resp.json();
  if (tokensRawValueEl) tokensRawValueEl.textContent = created.token;
  tokensCreatedBanner?.classList.remove("hidden");
  if (tokensCreateNameInput) tokensCreateNameInput.value = "";
  await refreshTokensList();
});

document.getElementById("tokens-copy-btn")?.addEventListener("click", async () => {
  const value = tokensRawValueEl?.textContent || "";
  if (!value) return;
  try {
    await navigator.clipboard.writeText(value);
  } catch {
    // Fallback for browsers without async clipboard
    const range = document.createRange();
    range.selectNode(tokensRawValueEl);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }
});

// ---------- Manage prompts ----------

const promptsDialog = document.getElementById("prompts-dialog");
const promptsListEl = document.getElementById("prompts-list");
let promptsManagerCache = [];
const promptForm = document.getElementById("prompt-form");
const promptEditIdInput = document.getElementById("prompt-edit-id");
// Whether what is open in the editor is the user's copy of a vendor prompt.
// Decides both the button's wording and which confirmation it asks for.
let currentPromptIsSystem = false;
const promptNameInput = document.getElementById("prompt-name-input");
const promptBodyInput = document.getElementById("prompt-body-input");
const promptSubmitBtn = document.getElementById("prompt-submit-btn");
const promptCancelBtn = document.getElementById("prompt-cancel-btn");

function setPromptFormMode(editId) {
  if (promptEditIdInput) promptEditIdInput.value = editId || "";
  if (promptSubmitBtn) {
    promptSubmitBtn.textContent = editId
      ? t("prompts.manage.edit")
      : t("prompts.manage.create");
  }
  if (promptCancelBtn) promptCancelBtn.classList.toggle("hidden", !editId);
}

function resetPromptForm() {
  if (promptNameInput) promptNameInput.value = "";
  if (promptBodyInput) promptBodyInput.value = "";
  setPromptFormMode("");
  // Clearing the form clears what the buttons act on, so the editor state has
  // to go with it. Otherwise the red button keeps the label of whatever was
  // open last — reading "Restore" over an empty form, or over an unsaved
  // duplicate — while its click handler no-ops on the empty id.
  syncPromptEditorState(null);
}

function fillPromptForm({ name, body, editId }) {
  if (promptNameInput) promptNameInput.value = name || "";
  if (promptBodyInput) promptBodyInput.value = body || "";
  setPromptFormMode(editId || "");
  syncPromptEditorState(null);
  promptNameInput?.focus();
}

async function duplicatePrompt(prompt) {
  let body = "";
  let baseName = "";
  if (prompt.source === "system") {
    const detail = await api(`/api/prompts/system/${encodeURIComponent(prompt.id)}/text`);
    body = detail.system_prompt || "";
    baseName = promptDisplayName(prompt);
  } else {
    const detail = await api(`/api/prompts/${encodeURIComponent(prompt.id)}`);
    body = detail.system_prompt || "";
    baseName = detail.name;
  }
  fillPromptForm({
    name: `${baseName}${t("prompts.manage.copy_suffix")}`,
    body,
    editId: "",
  });
}

// The editor's actions act on whatever is open in it, which is why they live
// here rather than on every list row.
document.getElementById("prompt-new-btn")?.addEventListener("click", () => {
  resetPromptForm();
  promptsListEl?.querySelectorAll(".mgr-item.active").forEach((el) => el.classList.remove("active"));
  syncPromptEditorState(null);
  document.getElementById("prompt-name-input")?.focus();
});

document.getElementById("prompt-duplicate-btn")?.addEventListener("click", () => {
  const id = promptsListEl?.querySelector(".mgr-item.active")?.dataset.promptId;
  const prompt = promptsManagerCache.find((p) => p.id === id);
  if (prompt) void duplicatePrompt(prompt);
});

document.getElementById("prompt-delete-btn")?.addEventListener("click", async () => {
  const id = promptEditIdInput?.value;
  if (!id) return;
  // The same button restores a system prompt and deletes a user one: for the
  // system prompt, deleting the row *is* the restore, because the next request
  // recreates it from the vendor file.
  const isSystem = Boolean(currentPromptIsSystem);
  // Both ask first. Deleting a user prompt used to be irreversible AND silent.
  const confirmed = window.confirm(
    t(isSystem ? "prompts.manage.confirm_restore" : "prompts.manage.confirm_delete")
  );
  if (!confirmed) return;
  const resp = await fetch(buildPath(`/api/prompts/${encodeURIComponent(id)}`), { method: "DELETE" });
  if (!resp.ok) return;
  await refreshPromptsManager();
  await loadPrompts();
  if (isSystem) {
    // Re-open it so the restored vendor text is on screen without a manual
    // reload. The GET recreates the row from the vendor file, so the editor is
    // live again rather than showing the text of something that no longer
    // exists.
    try {
      const restored = await api("/api/prompts/system/summary/text");
      const body = document.getElementById("prompt-body-input");
      if (body) body.value = restored.system_prompt || "";
      // The recreated row has a NEW id; the editor still holds the deleted
      // one, and saving or restoring again with it would hit a 404. Take the
      // fresh id from the list we just reloaded — it is the same request that
      // recreated the row, so the flag is there to find it by.
      const fresh = promptsManagerCache.find((p) => p.is_system);
      if (fresh) {
        // The name is part of what gets restored: the row was recreated from
        // the vendor file, so the list already shows the vendor's name. Leaving
        // the user's edited name in the field would make the two panes disagree
        // and, worse, Save would PATCH that name straight back onto the row the
        // user just asked to reset.
        if (promptNameInput) promptNameInput.value = promptDisplayName(fresh) || "";
        setPromptFormMode(fresh.id);
        promptsListEl?.querySelectorAll(".mgr-item").forEach((el) => {
          el.classList.toggle("active", el.dataset.promptId === fresh.id);
        });
        syncPromptEditorState(fresh);
      }
      updatePromptBodyMeta();
      return;
    } catch (err) {
      console.error("Failed to reload the restored system prompt", err);
    }
  }
  resetPromptForm();
  syncPromptEditorState(null);
});

document.getElementById("prompt-body-input")?.addEventListener("input", updatePromptBodyMeta);

function renderPromptsList(prompts) {
  if (!promptsListEl) return;
  promptsListEl.innerHTML = "";
  const editingId = promptEditIdInput?.value || "";
  for (const prompt of prompts) {
    // A selectable list item, not a row of buttons (redesign v2). Editing,
    // deleting and duplicating act on whatever is open in the editor beside it,
    // so each row only has to identify its prompt and be picked.
    const row = document.createElement("button");
    row.type = "button";
    row.className = "mgr-item";
    row.dataset.promptId = prompt.id;
    if (prompt.id === editingId) row.classList.add("active");

    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("viewBox", "0 0 24 24");
    icon.setAttribute("aria-hidden", "true");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute(
      "d",
      "M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M18.4 5.6l-2.1 2.1M7.7 16.3l-2.1 2.1"
    );
    icon.appendChild(path);
    row.appendChild(icon);

    const body = document.createElement("span");
    body.className = "mgr-item-body";

    // The NAME identifies the prompt — that is what the user gave it for. The
    // body's first line is a preview underneath, not the headline.
    const name = document.createElement("span");
    name.className = "mgr-item-name";
    name.textContent = promptDisplayName(prompt);
    body.appendChild(name);

    const preview = promptPreviewText(prompt);
    if (preview) {
      const sub = document.createElement("span");
      sub.className = "mgr-item-sub";
      sub.textContent = preview;
      body.appendChild(sub);
    }

    if (prompt.source === "system") {
      const badge = document.createElement("span");
      badge.className = "badge info sm prompt-badge-system";
      badge.textContent = t("prompt.badge.system");
      body.appendChild(badge);
    }

    row.appendChild(body);
    row.addEventListener("click", () => openPromptInEditor(prompt));
    promptsListEl.appendChild(row);
  }
}

// First line of the prompt body, for the list preview. Falls back to nothing
// rather than repeating the name when the body has not been loaded yet.
function promptPreviewText(prompt) {
  const body = String(prompt.system_prompt || prompt.preview || "").trim();
  if (!body) return "";
  return body.split(/\r?\n/).find((line) => line.trim()) || "";
}

// Selecting a row loads it into the editor. System prompts open read-only: they
// can be duplicated and used, never edited in place.
async function openPromptInEditor(prompt) {
  let detail = prompt;
  try {
    // System prompts live behind their own text endpoint (they are files, not
    // rows) — the same split duplicatePrompt() has to make.
    detail = prompt.source === "system"
      ? { name: promptDisplayName(prompt), ...(await api(`/api/prompts/system/${encodeURIComponent(prompt.id)}/text`)) }
      : await api(`/api/prompts/${encodeURIComponent(prompt.id)}`);
  } catch (err) {
    console.error("Failed to load the prompt", err);
    return;
  }
  fillPromptForm({
    name: promptDisplayName({ ...prompt, name: detail.name ?? prompt.name }),
    body: detail.system_prompt || "",
    editId: prompt.editable ? detail.id : "",
  });
  promptsListEl?.querySelectorAll(".mgr-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.promptId === prompt.id);
  });
  syncPromptEditorState(prompt);
}

// Which actions the editor offers depends on what is open in it.
function syncPromptEditorState(prompt) {
  const editable = Boolean(prompt?.editable);
  currentPromptIsSystem = Boolean(prompt?.is_system);
  const bodyInput = document.getElementById("prompt-body-input");
  const nameInput = document.getElementById("prompt-name-input");
  if (bodyInput) bodyInput.readOnly = prompt ? !editable : false;
  if (nameInput) nameInput.readOnly = prompt ? !editable : false;
  const deleteBtn = document.getElementById("prompt-delete-btn");
  deleteBtn?.classList.toggle("hidden", !editable);
  if (deleteBtn) {
    // Same button, same place — only the wording changes with the context: for
    // the user's copy of a vendor prompt, deleting the row IS the restore.
    //
    // The state has to live in the data-i18n ATTRIBUTE, not just in textContent.
    // applyI18n() rewrites textContent from data-i18n for every element that
    // carries it, and it runs on every language switch — so a label set only
    // imperatively would silently revert to "Delete" while the system prompt is
    // still open, leaving a button that says Delete but restores.
    const labelKey = currentPromptIsSystem
      ? "prompts.manage.restore"
      : "prompts.manage.delete";
    deleteBtn.setAttribute("data-i18n", labelKey);
    deleteBtn.textContent = t(labelKey);
  }
  document.getElementById("prompt-duplicate-btn")?.classList.toggle("hidden", !prompt);
  const submit = document.getElementById("prompt-submit-btn");
  if (submit) submit.classList.toggle("hidden", Boolean(prompt) && !editable);
  updatePromptBodyMeta();
}

// Lines and characters of what is open, so a prompt that quietly grew past what
// the model handles well is visible rather than a surprise.
function updatePromptBodyMeta() {
  const meta = document.getElementById("prompt-body-meta");
  const bodyInput = document.getElementById("prompt-body-input");
  if (!meta || !bodyInput) return;
  const value = bodyInput.value || "";
  const lines = value ? value.split(/\r?\n/).length : 0;
  meta.textContent = value
    ? t("prompts.manage.size", { lines, chars: value.length })
    : "";
}

async function refreshPromptsManager() {
  if (!promptsListEl) return;
  try {
    const prompts = await api("/api/prompts");
    // Kept so the editor's buttons can act on the open prompt: the rows carry
    // only an id in the DOM.
    promptsManagerCache = Array.isArray(prompts) ? prompts : [];
    renderPromptsList(prompts);
  } catch (err) {
    console.error("Failed to load prompts", err);
  }
}

document.getElementById("prompts-btn")?.addEventListener("click", async () => {
  if (!promptsDialog) return;
  resetPromptForm();
  await refreshPromptsManager();
  if (typeof promptsDialog.showModal === "function") {
    promptsDialog.showModal();
  } else {
    promptsDialog.setAttribute("open", "");
  }
});

document.getElementById("prompts-close-btn")?.addEventListener("click", () => {
  promptsDialog?.close();
});

promptCancelBtn?.addEventListener("click", () => {
  resetPromptForm();
});

promptForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  let name = (promptNameInput?.value || "").trim();
  // The editor shows the vendor prompt under its translated name. Saving it
  // unchanged must not turn that translation into a user-chosen name, or the
  // prompt would stay "Сводка" after switching the UI to English.
  if (currentPromptIsSystem && name === t("prompt.system.summary")) {
    name = VENDOR_PROMPT_NAME;
  }
  const systemPrompt = promptBodyInput?.value || "";
  if (!name || !systemPrompt.trim()) return;
  const editId = promptEditIdInput?.value || "";
  let resp;
  if (editId) {
    resp = await fetch(buildPath(`/api/prompts/${encodeURIComponent(editId)}`), {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, system_prompt: systemPrompt }),
    });
  } else {
    resp = await fetch(buildPath("/api/prompts"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, system_prompt: systemPrompt }),
    });
  }
  if (!resp.ok) return;
  resetPromptForm();
  await refreshPromptsManager();
  await loadPrompts();
});

// ---------- Speaker voice registry dialog ----------

const speakerRegistryDialog = document.getElementById("speaker-registry-dialog");
const speakerListEl = document.getElementById("speaker-list");
const speakerSamplesEl = document.getElementById("speaker-samples");
const speakerSamplesEmptyEl = document.getElementById("speaker-samples-empty");
const speakerCreateForm = document.getElementById("speaker-create-form");
const speakerCreateNameInput = document.getElementById("speaker-create-name");

const speakerPickerDialog = document.getElementById("speaker-picker-dialog");
const speakerPickerTitleEl = document.getElementById("speaker-picker-title");
const speakerPickerListEl = document.getElementById("speaker-picker-list");
const speakerPickerEmptyEl = document.getElementById("speaker-picker-empty");
const speakerPickerSortEl = document.getElementById("speaker-picker-sort");
const speakerPickerSortDistanceBtn = document.getElementById("speaker-picker-sort-distance");
const speakerPickerSortAlphaBtn = document.getElementById("speaker-picker-sort-alpha");
const speakerPickerCloseBtn = document.getElementById("speaker-picker-close-btn");
const speakerPickerCancelBtn = document.getElementById("speaker-picker-cancel");

let speakerRegistryCache = [];
let selectedSpeakerId = "";
// Picker state: candidates as loaded, how they are currently ordered, and what
// to do once one is chosen. Shared by "move fragment" and "merge persons".
let speakerPickerCandidates = [];
let speakerPickerSort = "distance";
let speakerPickerOnPick = null;
let speakerPickerAllowNew = false;

function speakerRowById(id) {
  return speakerListEl?.querySelector(`[data-speaker-id="${CSS.escape(String(id))}"]`);
}

function renderSpeakers(list) {
  speakerRegistryCache = Array.isArray(list) ? list : [];
  if (!speakerListEl) return;
  speakerListEl.innerHTML = "";
  if (!speakerRegistryCache.length) {
    const empty = document.createElement("p");
    empty.className = "tokens-empty";
    empty.textContent = t("speakers.registry.empty");
    speakerListEl.appendChild(empty);
    return;
  }
  for (const speaker of speakerRegistryCache) {
    // A block, not a bare row: the person's fragments expand INSIDE it
    // (redesign v2). The two-column layout put a person's fragments on the far
    // side of the dialog from the person, and left that side empty until
    // something was selected.
    const block = document.createElement("div");
    block.className = "person-block";
    block.dataset.speakerId = speaker.id;

    const row = document.createElement("div");
    row.className = "tokens-row speaker-row person-row";
    row.dataset.speakerId = speaker.id;
    if (speaker.id === selectedSpeakerId) row.classList.add("selected");

    const avatar = document.createElement("span");
    avatar.className = "avatar lg";
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = registryInitials(speaker.name);
    row.appendChild(avatar);

    const meta = document.createElement("div");
    meta.className = "tokens-meta speaker-meta person-row-body";

    const nameEl = document.createElement("b");
    nameEl.className = "tokens-name speaker-name";
    nameEl.textContent = speaker.name;
    meta.appendChild(nameEl);

    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.className = "speaker-name-input hidden";
    nameInput.maxLength = 255;
    nameInput.value = speaker.name;
    meta.appendChild(nameInput);

    row.appendChild(meta);

    // The fragment count doubles as the disclosure: the number IS the reason to
    // open it, so a separate chevron would be a second control for one idea.
    const count = document.createElement("button");
    count.type = "button";
    count.className = "sample-count";
    count.setAttribute("aria-expanded", String(speaker.id === selectedSpeakerId));
    count.setAttribute("data-tooltip", t("speakers.registry.samples"));
    count.setAttribute("aria-label", t("speakers.registry.samples"));
    count.innerHTML =
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 10v4M8 7v10M12 5v14M16 8v8M20 11v2"/></svg>' +
      `<span>${Number(speaker.sample_count ?? 0)}</span>`;
    if (speaker.id === selectedSpeakerId) count.classList.add("active");
    count.addEventListener("click", (event) => {
      event.stopPropagation();
      // Toggle: clicking the open person's count closes it again.
      selectSpeaker(speaker.id === selectedSpeakerId ? null : speaker.id);
    });
    row.appendChild(count);

    row.addEventListener("click", (event) => {
      if (row.classList.contains("editing")) return;
      if (event.target.closest(".speaker-actions")) return;
      selectSpeaker(speaker.id === selectedSpeakerId ? null : speaker.id);
    });

    const actions = document.createElement("div");
    actions.className = "speaker-actions";

    const renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.className = "icon-btn ghost";
    renameBtn.setAttribute("data-tooltip", t("speakers.registry.rename"));
    renameBtn.setAttribute("aria-label", t("speakers.registry.rename"));
    renameBtn.innerHTML = ICON_EDIT;
    renameBtn.addEventListener("click", () => enterSpeakerRename(row, speaker));
    actions.appendChild(renameBtn);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "icon-btn ghost danger";
    delBtn.setAttribute("data-tooltip", t("speakers.registry.delete"));
    delBtn.setAttribute("aria-label", t("speakers.registry.delete"));
    delBtn.innerHTML = ICON_DELETE;
    delBtn.addEventListener("click", () => deleteSpeaker(speaker));
    actions.appendChild(delBtn);

    row.appendChild(actions);
    block.appendChild(row);

    // Where the fragments land when this person is open. Merge moved in here as
    // a <select> (redesign v2) — it is a property of the open person rather
    // than a toolbar action, and it names the target instead of opening a
    // second picker to choose one.
    if (speaker.id === selectedSpeakerId) {
      const panel = document.createElement("div");
      panel.className = "speaker-samples-list";
      panel.id = "speaker-samples";
      block.appendChild(panel);
    }

    speakerListEl.appendChild(block);
  }
}

function registryInitials(name) {
  const parts = String(name || "").trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  // Only words that start with a letter or digit: "Игорь (ООО «Вектор»)" gave
  // "И(" — the bracket of a parenthetical is not an initial.
  const words = parts.filter((w) => /^[\p{L}\p{N}]/u.test(w));
  if (!words.length) return parts[0][0].toUpperCase();
  return words.slice(0, 2).map((w) => w[0].toUpperCase()).join("");
}

function enterSpeakerRename(row, speaker) {
  const nameEl = row.querySelector(".speaker-name");
  const nameInput = row.querySelector(".speaker-name-input");
  if (!nameEl || !nameInput) return;
  row.classList.add("editing");
  nameEl.classList.add("hidden");
  nameInput.classList.remove("hidden");
  nameInput.value = speaker.name;
  nameInput.focus();
  nameInput.select();

  const commit = async () => {
    nameInput.removeEventListener("keydown", onKeydown);
    nameInput.removeEventListener("blur", commit);
    const value = nameInput.value.trim();
    if (!value || value === speaker.name) {
      cancel();
      return;
    }
    nameInput.disabled = true;
    try {
      await api(`/api/speakers/${encodeURIComponent(speaker.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: value }),
      });
      await refreshSpeakerRegistry();
    } catch (err) {
      console.error("speaker rename failed", err);
      cancel();
    }
  };

  const cancel = () => {
    nameInput.removeEventListener("keydown", onKeydown);
    nameInput.removeEventListener("blur", commit);
    row.classList.remove("editing");
    nameEl.classList.remove("hidden");
    nameInput.classList.add("hidden");
  };

  function onKeydown(event) {
    if (event.key === "Enter") {
      event.preventDefault();
      commit();
    } else if (event.key === "Escape") {
      event.preventDefault();
      cancel();
    }
  }

  nameInput.addEventListener("keydown", onKeydown);
  nameInput.addEventListener("blur", commit);
}

async function deleteSpeaker(speaker) {
  const count = Number(speaker.sample_count) || 0;
  const confirmed = window.confirm(
    t("speakers.registry.delete_confirm", { name: speaker.name, count })
  );
  if (!confirmed) return;
  try {
    await api(`/api/speakers/${encodeURIComponent(speaker.id)}`, { method: "DELETE" });
  } catch (err) {
    console.error("speaker delete failed", err);
    return;
  }
  if (selectedSpeakerId === speaker.id) {
    selectedSpeakerId = "";
    renderSamples([]);
  }
  await refreshSpeakerRegistry();
}

async function selectSpeaker(speakerId) {
  selectedSpeakerId = speakerId;
  // Re-render the list: the open person's block grows a samples panel, and the
  // previously open one loses its own. Cheap — this list is a handful of rows.
  renderSpeakers(speakerRegistryCache);
  if (speakerId) await refreshSpeakerSamples(speakerId);
}

function renderSamples(samples) {
  // Resolved at call time, not captured at load: the panel belongs to whichever
  // person is currently open and is created with that person's block.
  const panel = speakerListEl?.querySelector(
    `.person-block[data-speaker-id="${CSS.escape(String(selectedSpeakerId || ""))}"] .speaker-samples-list`
  );
  if (!panel) return;
  const list = Array.isArray(samples) ? samples : [];
  panel.innerHTML = "";

  if (!list.length) {
    const empty = document.createElement("p");
    empty.className = "speaker-samples-empty";
    empty.textContent = t("speakers.registry.samples_empty");
    panel.appendChild(empty);
    appendMergeRow(panel);
    return;
  }

  for (const sample of list) {
    // Compact row (redesign v2): a play button rather than a full <audio>
    // widget, because five stacked players made the panel a wall of controls.
    const row = document.createElement("div");
    row.className = "sample-row";

    const play = document.createElement("button");
    play.type = "button";
    play.className = "play-btn sm";
    play.setAttribute("aria-label", t("speakers.registry.play_sample"));
    play.setAttribute("data-tooltip", t("speakers.registry.play_sample"));
    play.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path class="play-icon" d="m8 6 10 6-10 6z"/><rect class="stop-icon hidden" x="8" y="8" width="8" height="8" rx="1.5"/></svg>';
    play.addEventListener("click", () => playRegistrySample(panel, sample, play));
    row.appendChild(play);

    const name = document.createElement("span");
    name.className = "sample-row-name";
    // The source task is the useful identity of a fragment ("where did this
    // voice come from"), so it stays a link when the task still exists.
    if (sample.source_task_id) {
      const link = document.createElement("a");
      link.href = "#";
      link.className = "speaker-sample-source-link";
      link.textContent = sample.source_task_title || t("speakers.registry.from_task");
      link.addEventListener("click", (event) => {
        event.preventDefault();
        jumpToTask(sample.source_task_id);
      });
      name.appendChild(link);
    } else {
      name.textContent = t("speakers.registry.from_task_gone");
    }
    row.appendChild(name);

    const dur = document.createElement("span");
    dur.className = "sample-row-dur mono";
    dur.textContent = formatDuration(sample.duration_sec || 0);
    row.appendChild(dur);

    const moveBtn = document.createElement("button");
    moveBtn.type = "button";
    moveBtn.className = "btn-link";
    moveBtn.textContent = t("speakers.registry.move_sample");
    moveBtn.addEventListener("click", () => moveSample(sample));
    row.appendChild(moveBtn);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "icon-btn ghost danger sample-row-delete";
    delBtn.setAttribute("data-tooltip", t("speakers.registry.delete_sample"));
    delBtn.setAttribute("aria-label", t("speakers.registry.delete_sample"));
    delBtn.innerHTML = ICON_DELETE;
    delBtn.addEventListener("click", () => deleteSample(sample));
    row.appendChild(delBtn);

    panel.appendChild(row);
  }
  appendMergeRow(panel);
}

// Merge as a property of the open person rather than a toolbar action: it names
// the target inline instead of opening a second picker to choose one.
function appendMergeRow(panel) {
  const source = speakerRegistryCache.find((sp) => sp.id === selectedSpeakerId);
  const others = speakerRegistryCache.filter((sp) => sp.id !== selectedSpeakerId);
  if (!source || !others.length) return;

  const wrap = document.createElement("div");
  wrap.className = "merge-row";
  const label = document.createElement("span");
  label.textContent = t("speakers.registry.merge_into");
  wrap.appendChild(label);

  const select = document.createElement("select");
  select.className = "field";
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = t("speakers.registry.merge_choose");
  select.appendChild(placeholder);
  for (const other of others) {
    const opt = document.createElement("option");
    opt.value = other.id;
    opt.textContent = other.name;
    select.appendChild(opt);
  }
  select.addEventListener("change", () => {
    const target = others.find((o) => o.id === select.value);
    select.value = "";
    if (target) mergeSpeakerInto(source, target);
  });
  wrap.appendChild(select);
  panel.appendChild(wrap);
}

// One <audio> for the panel, so starting a second fragment stops the first.
function playRegistrySample(panel, sample, btn) {
  if (!panel._audio) {
    panel._audio = new Audio();
    panel._audio.preload = "none";
  }
  const audio = panel._audio;
  const reset = (el) => {
    el.classList.remove("playing");
    el.querySelector(".play-icon")?.classList.remove("hidden");
    el.querySelector(".stop-icon")?.classList.add("hidden");
  };
  const playingThis = panel._audioId === sample.id && !audio.paused;
  audio.pause();
  panel.querySelectorAll(".play-btn.playing").forEach(reset);
  if (playingThis) {
    panel._audioId = null;
    return;
  }
  audio.src = buildPath(`/api/speakers/samples/${encodeURIComponent(sample.id)}/audio`);
  panel._audioId = sample.id;
  btn.classList.add("playing");
  btn.querySelector(".play-icon")?.classList.add("hidden");
  btn.querySelector(".stop-icon")?.classList.remove("hidden");
  audio.onended = () => reset(btn);
  audio.onerror = () => reset(btn);
  void audio.play().catch(() => reset(btn));
}

async function deleteSample(sample) {
  const confirmed = window.confirm(t("speakers.registry.delete_sample_confirm"));
  if (!confirmed) return;
  try {
    await api(
      `/api/speakers/${encodeURIComponent(selectedSpeakerId)}/samples/${encodeURIComponent(sample.id)}`,
      { method: "DELETE" }
    );
  } catch (err) {
    console.error("speaker sample delete failed", err);
    return;
  }
  await refreshSpeakerSamples(selectedSpeakerId);
  await refreshSpeakerRegistry({ keepSamples: true });
}

// ---------- Person picker (move fragment / merge persons) ----------

function closeSpeakerPicker() {
  speakerPickerOnPick = null;
  speakerPickerCandidates = [];
  speakerPickerDialog?.close();
}

function sortedPickerCandidates() {
  const list = speakerPickerCandidates.slice();
  if (speakerPickerSort === "alpha") {
    list.sort((a, b) => String(a.name).localeCompare(String(b.name)));
    return list;
  }
  // Distance order: the server already ranked these, but a candidate with no
  // comparable fragment carries distance null and must sink to the bottom
  // rather than sorting as if it were nearest.
  list.sort((a, b) => {
    const da = a.distance === null || a.distance === undefined ? Infinity : Number(a.distance);
    const db = b.distance === null || b.distance === undefined ? Infinity : Number(b.distance);
    if (da === db) return String(a.name).localeCompare(String(b.name));
    return da - db;
  });
  return list;
}

function renderSpeakerPicker() {
  if (!speakerPickerListEl) return;
  speakerPickerListEl.innerHTML = "";

  const rows = [];
  if (speakerPickerAllowNew) {
    // "Create new" stays first in BOTH orderings — it is an action, not a
    // candidate, so it must not drift into the middle of the sorted list.
    rows.push({ id: "", name: t("speakers.registry.move_new_person"), isNew: true });
  }
  rows.push(...sortedPickerCandidates());

  const hasCandidates = speakerPickerCandidates.length > 0;
  speakerPickerEmptyEl?.classList.toggle("hidden", hasCandidates);
  speakerPickerSortEl?.classList.toggle("hidden", !hasCandidates);

  for (const item of rows) {
    const row = document.createElement("li");
    row.className = "tokens-row speaker-picker-row";
    if (item.isNew) row.classList.add("speaker-picker-new");
    row.dataset.speakerId = item.id || "";

    const meta = document.createElement("div");
    meta.className = "tokens-meta";

    const nameEl = document.createElement("span");
    nameEl.className = "tokens-name";
    nameEl.textContent = item.name;
    meta.appendChild(nameEl);

    if (!item.isNew) {
      const dist = document.createElement("span");
      dist.className = "speaker-picker-distance";
      dist.textContent =
        item.distance === null || item.distance === undefined
          ? t("speakers.registry.no_distance")
          : Number(item.distance).toFixed(3);
      meta.appendChild(dist);
    }

    row.appendChild(meta);
    row.addEventListener("click", () => {
      const handler = speakerPickerOnPick;
      if (handler) handler(item);
    });
    speakerPickerListEl.appendChild(row);
  }
}

function openSpeakerPicker({ title, candidates, allowNew, emptyText, onPick }) {
  speakerPickerCandidates = Array.isArray(candidates) ? candidates : [];
  speakerPickerAllowNew = !!allowNew;
  speakerPickerOnPick = onPick;
  speakerPickerSort = "distance";
  if (speakerPickerTitleEl) speakerPickerTitleEl.textContent = title;
  if (speakerPickerEmptyEl) speakerPickerEmptyEl.textContent = emptyText || "";
  speakerPickerSortDistanceBtn?.classList.add("active");
  speakerPickerSortAlphaBtn?.classList.remove("active");
  renderSpeakerPicker();
  if (speakerPickerDialog && !speakerPickerDialog.open) speakerPickerDialog.showModal();
}

speakerPickerSortDistanceBtn?.addEventListener("click", () => {
  speakerPickerSort = "distance";
  speakerPickerSortDistanceBtn.classList.add("active");
  speakerPickerSortAlphaBtn?.classList.remove("active");
  renderSpeakerPicker();
});

speakerPickerSortAlphaBtn?.addEventListener("click", () => {
  speakerPickerSort = "alpha";
  speakerPickerSortAlphaBtn.classList.add("active");
  speakerPickerSortDistanceBtn?.classList.remove("active");
  renderSpeakerPicker();
});

speakerPickerCloseBtn?.addEventListener("click", closeSpeakerPicker);
speakerPickerCancelBtn?.addEventListener("click", closeSpeakerPicker);

async function moveSample(sample) {
  let candidates = [];
  try {
    candidates = await api(
      `/api/speakers/${encodeURIComponent(selectedSpeakerId)}/samples/${encodeURIComponent(sample.id)}/move-candidates`
    );
  } catch (err) {
    console.error("Failed to load move candidates", err);
    return;
  }

  openSpeakerPicker({
    title: t("speakers.registry.move_title"),
    candidates,
    allowNew: true,
    emptyText: t("speakers.registry.move_empty"),
    onPick: async (item) => {
      let targetId = item.id;
      let targetName = item.name;

      if (item.isNew) {
        const name = window.prompt(t("speakers.registry.move_new_name_prompt"));
        if (!name || !name.trim()) return;
        try {
          const created = await api("/api/speakers", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: name.trim() }),
          });
          targetId = created.id;
          targetName = created.name;
        } catch (err) {
          console.error("speaker create failed", err);
          return;
        }
      } else if (!window.confirm(t("speakers.registry.move_confirm", { name: targetName }))) {
        return;
      }

      try {
        await api(
          `/api/speakers/${encodeURIComponent(selectedSpeakerId)}/samples/${encodeURIComponent(sample.id)}/move`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ target_speaker_id: targetId }),
          }
        );
      } catch (err) {
        console.error("sample move failed", err);
        return;
      }
      closeSpeakerPicker();
      await refreshSpeakerRegistry();
    },
  });
}

// The inline <select> already names the target, so this is the merge without
// the picker step. mergeSpeaker() (picker-based) stays for any caller that has
// no target in hand.
async function mergeSpeakerInto(source, target) {
  const confirmed = window.confirm(
    t("speakers.registry.merge_confirm", { source: source.name, target: target.name })
  );
  if (!confirmed) return;
  try {
    await api(`/api/speakers/${encodeURIComponent(source.id)}/merge`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_id: target.id }),
    });
  } catch (err) {
    console.error("speaker merge failed", err);
    return;
  }
  // The source is gone; follow the data to the target so the panel stays open
  // on the person the fragments now belong to.
  if (selectedSpeakerId === source.id) selectedSpeakerId = target.id;
  await refreshSpeakerRegistry();
  if (selectedSpeakerId) await refreshSpeakerSamples(selectedSpeakerId);
}

async function mergeSpeaker(source) {
  const others = speakerRegistryCache.filter((s) => s.id !== source.id);
  openSpeakerPicker({
    title: t("speakers.registry.merge_title", { name: source.name }),
    // Merge targets an EXISTING person: "create new" makes no sense here,
    // and distance ranking needs a fragment, which a person-level merge has not.
    candidates: others.map((s) => ({ id: s.id, name: s.name, distance: null })),
    allowNew: false,
    emptyText: t("speakers.registry.merge_empty"),
    onPick: async (item) => {
      const confirmed = window.confirm(
        t("speakers.registry.merge_confirm", { source: source.name, target: item.name })
      );
      if (!confirmed) return;
      try {
        await api(`/api/speakers/${encodeURIComponent(source.id)}/merge`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target_id: item.id }),
        });
      } catch (err) {
        console.error("speaker merge failed", err);
        return;
      }
      closeSpeakerPicker();
      // The source is gone; if it was selected, follow the data to the target.
      if (selectedSpeakerId === source.id) {
        selectedSpeakerId = item.id;
      }
      await refreshSpeakerRegistry();
      if (selectedSpeakerId) await refreshSpeakerSamples(selectedSpeakerId);
    },
  });
}

function jumpToTask(taskId) {
  const row = findTaskEl(taskId);
  if (!row) return;
  speakerRegistryDialog?.close();
  row.scrollIntoView({ behavior: "smooth", block: "center" });
  row.classList.add("flash");
  setTimeout(() => row.classList.remove("flash"), 2000);
}

async function refreshSpeakerSamples(speakerId) {
  if (!speakerId) {
    renderSamples([]);
    return;
  }
  try {
    const samples = await api(`/api/speakers/${encodeURIComponent(speakerId)}/samples`);
    renderSamples(samples);
  } catch (err) {
    console.error("Failed to load speaker samples", err);
    renderSamples([]);
  }
}

async function refreshSpeakerRegistry(options = {}) {
  if (!speakerListEl) return;
  try {
    const speakers = await api("/api/speakers");
    renderSpeakers(speakers);
    if (selectedSpeakerId && !speakers.some((s) => s.id === selectedSpeakerId)) {
      selectedSpeakerId = "";
      renderSamples([]);
    } else if (selectedSpeakerId && !options.keepSamples) {
      await refreshSpeakerSamples(selectedSpeakerId);
    }
  } catch (err) {
    console.error("Failed to load speakers", err);
  }
}

async function openSpeakerRegistry() {
  if (!speakerRegistryDialog) return;
  selectedSpeakerId = "";
  if (speakerCreateNameInput) speakerCreateNameInput.value = "";
  renderSamples([]);
  await refreshSpeakerRegistry();
  if (typeof speakerRegistryDialog.showModal === "function") {
    speakerRegistryDialog.showModal();
  } else {
    speakerRegistryDialog.setAttribute("open", "");
  }
}

document.getElementById("speaker-registry-btn")?.addEventListener("click", () => {
  openSpeakerRegistry();
});

document.getElementById("speaker-registry-close-btn")?.addEventListener("click", () => {
  speakerRegistryDialog?.close();
});

speakerCreateForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = (speakerCreateNameInput?.value || "").trim();
  if (!name) return;
  try {
    const speaker = await api("/api/speakers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    if (speakerCreateNameInput) speakerCreateNameInput.value = "";
    await refreshSpeakerRegistry({ keepSamples: true });
    if (speaker?.id) await selectSpeaker(speaker.id);
  } catch (err) {
    console.error("Failed to create speaker", err);
  }
});

// ---------- Voice-resolution dialog (vts-80i, task 14) ----------
//
// Opened by the "Доработать" button on an awaiting_input task. Fetches
// GET /api/tasks/{id}/speaker-matches (speaker_matches.json) and GET
// /api/speakers (ALL of the user's speakers, for the dropdown — not just the
// matched candidates, per spec: truncating to top-N would push a user whose
// person isn't in the first N into creating a duplicate, feeding vts-552).
// One row per speaker_label: a status glyph, a preview <audio> (best-effort —
// no task-preview-audio route exists yet, see report), and ONE <select> that
// lists every speaker sorted by distance plus "<Add new person>". Saving
// POSTs all resolutions in one transaction via POST /api/tasks/{id}/speakers.
//
// No task preview-audio route exists (checked against vts/api/main.py): the
// brief explicitly allows shipping without it rather than blocking, so the
// preview <audio> renders with no src and a "preview unavailable" label.

const voiceDialog = document.getElementById("voice-resolution-dialog");
const voiceListEl = document.getElementById("voice-list");
const voiceListEmptyEl = document.getElementById("voice-list-empty");
const voiceSaveBtn = document.getElementById("voice-save");
const voiceSaveContinueBtn = document.getElementById("voice-save-continue");
const voiceCancelBtn = document.getElementById("voice-cancel");
const voiceDialogErrorEl = document.getElementById("voice-dialog-error");

const NEW_PERSON_VALUE = "__new__";

let voiceDialogState = null; // { taskId, rows: [...], dirty }

// True while a save is on the wire. A save embeds every voice's clip through
// the diarization sidecar and re-renders + re-indexes the transcript before it
// answers; on prod (2026-10-11) that took ~11 s. With nothing on screen saying
// so, the button was clicked four more times, every click a whole new save —
// which is how each voice of that task collected 3–4 identical fragments, and
// why "Save & continue" looked broken while the dialog closed on the first
// answer. The server now serialises saves of one task; this makes the wait
// visible and refuses to start a second one from the same dialog.
let voiceSaveInFlight = false;

function setVoiceSaveBusy(busy, pressedBtn) {
  voiceSaveInFlight = busy;
  [voiceSaveBtn, voiceSaveContinueBtn, voiceCancelBtn].forEach((btn) => {
    if (btn) btn.disabled = busy;
  });
  // The pressed button says what it is doing; the label comes back from its
  // own i18n key, so a locale change mid-save cannot leave a stale string.
  if (pressedBtn) {
    pressedBtn.textContent = busy
      ? t("voices.dialog.saving")
      : t(pressedBtn.dataset.i18n);
  }
  voiceDialog?.setAttribute("aria-busy", busy ? "true" : "false");
}

function showVoiceDialogError(message) {
  if (!voiceDialogErrorEl) return;
  voiceDialogErrorEl.textContent = message || "";
  voiceDialogErrorEl.classList.toggle("hidden", !message);
}

// One row's mutable UI state, seeded from speaker_matches.json.
// ---------------------------------------------------------------------------
// Speakers panel in the task card (redesign v2).
//
// The bindings existed only inside the voice-resolution dialog, so who is in a
// recording — and who they were bound to — was invisible until you went looking
// for it. The panel shows that in the card, and each row is a way into the
// existing speaker picker rather than a second implementation of it.
//
// Loaded lazily on first expand: /speaker-matches is a real request, and most
// cards are never expanded.

async function loadSpeakerPanel(taskEl, taskId) {
  const box = taskEl.querySelector(".speaker-box");
  if (!box || taskEl._speakerPanelLoading) return;
  taskEl._speakerPanelLoading = true;
  try {
    const [matches, speakers] = await Promise.all([
      api(`/api/tasks/${encodeURIComponent(taskId)}/speaker-matches`),
      api("/api/speakers"),
    ]);
    const allSpeakers = Array.isArray(speakers) ? speakers : [];
    const labels = Object.keys(matches || {}).sort();
    // Reuse buildVoiceRow: the "which person is this bound to" logic is subtle
    // (a saved decision outranks the auto-match, an anonymous decision stands)
    // and duplicating it here would let the panel and the dialog disagree.
    taskEl._speakerRows = labels
      .map((label) => buildVoiceRow(label, matches[label] || {}, allSpeakers))
      .sort((a, b) => b.share - a.share);
    renderSpeakerPanel(taskEl, taskId);
  } catch (err) {
    console.error("Failed to load speakers for the task panel", err);
    // Leave the panel hidden rather than showing an empty shell: a card with no
    // diarization legitimately has nothing here.
  } finally {
    taskEl._speakerPanelLoading = false;
  }
}



function renderSpeakerPanel(taskEl, taskId) {
  const box = taskEl.querySelector(".speaker-box");
  const list = box?.querySelector(".speaker-box-list");
  const countEl = box?.querySelector(".speaker-box-count");
  const rows = Array.isArray(taskEl._speakerRows) ? taskEl._speakerRows : [];
  if (!box || !list) return;

  // Shown whenever diarization produced speakers — not only while the task is
  // waiting on input (Victor's call).
  box.classList.toggle("hidden", rows.length === 0);
  if (!rows.length) return;

  // Count what is LEFT TO DO, not what is done: "2 still to bind" says what to
  // do next, while "1 of 3 bound" makes the reader subtract to find that out.
  // It also disappears on its own once everything is bound. A voice marked as
  // noise is settled, so it is not pending.
  const pending = rows.filter(
    (r) => !r.noise && !(r.decidedSpeakerId || (r.outcome === "auto" && r.matchedSpeakerId)),
  ).length;
  if (countEl) {
    countEl.textContent = pending
      ? t("speakers.panel.pending", { count: pending })
      : t("speakers.panel.count", { count: rows.length });
    countEl.classList.toggle("is-pending", pending > 0);
  }

  list.textContent = "";
  const play = makePreviewPlayer(list, () => taskId);
  for (const row of rows) {
    list.appendChild(
      buildSpeakerRow(row, {
        variant: "panel",
        playPreview: play,
        // A chip binds straight away; the action opens the picker.
        onPickPerson: (r, speakerId) => {
          if (speakerId) void bindSpeakerRow(taskEl, taskId, r, speakerId);
          else openSpeakerPanelPicker(taskEl, taskId, r);
        },
        // Marking noise is a decision like any other, so it saves immediately —
        // the panel has no Save button to defer it to.
        onNoiseChange: (r) => {
          void bindSpeakerRow(taskEl, taskId, r, r.selection === NEW_PERSON_VALUE ? null : r.selection);
        },
      })
    );
  }
}

// One row -> the existing picker, including "new person". It used to offer
// existing people only, on the grounds that naming belonged to the registry
// dialog; in practice that left a voice nobody had met yet with no way to be
// named from the card, which is where people go looking (reported 2026-10-11).
// The person is created by the same save that binds it (`bind_new`), so the
// server writes person, fragment and decision in one transaction — never a
// named person with nothing attached when the save fails.
// Mirrors speaker_match_max_distance_candidate in vts/core/config.py: past this
// the matcher does not treat it as a candidate at all, so neither should we.
const SPEAKER_CANDIDATE_MAX_DISTANCE = 0.55;

// Shared by the picker dialog and the similarity chips: both end in the same
// whole-set resubmit, and two copies of that payload would drift apart.
async function bindSpeakerRow(taskEl, taskId, row, speakerId, opts = {}) {
  // `newName`: bind this row to a person who does not exist yet.
  const newName = String(opts.newName || "").trim();
  const previous = row.selection;
  const previousNoise = row.noise;
  row.selection = speakerId || NEW_PERSON_VALUE;
  // Binding a person clears noise (the panel's equivalent of what
  // onVoiceRowRebind does for the dialog): "not a person" and "is Anna" cannot
  // both hold, and the resolution below would carry both.
  if (speakerId || newName) row.noise = false;
  const rows = Array.isArray(taskEl._speakerRows) ? taskEl._speakerRows : [row];
  const resolutions = rows.map((r) => {
    const chosen = r.options.find((o) => o.speaker_id === r.selection);
    const base = {
      speaker_label: r.label,
      outcome: r.outcome,
      distance: chosen && typeof chosen.distance === "number" ? chosen.distance : r.matchedDistance,
      is_noise: r.noise,
    };
    if (r === row && newName) {
      // A new person is a hand-made binding by definition — the matcher had
      // nobody to offer — so its clip is exactly the fragment worth keeping.
      return { ...base, action: "bind_new", new_name: newName, add_fragment: true };
    }
    if (r.selection === NEW_PERSON_VALUE) {
      return { ...base, action: "leave_anonymous", add_fragment: false };
    }
    if (r.outcome === "auto" && r.selection === r.matchedSpeakerId) {
      // Confirming the auto-match adds nothing: the person was recognised BY an
      // existing fragment, so a new one from this clip is a near-duplicate of it.
      // Skipping it is also what keeps the registry from growing forever — see
      // the add_fragment note below.
      return { ...base, action: "accept_auto", speaker_id: r.selection, add_fragment: false };
    }
    // A hand-made binding means the matcher did NOT recognise this voice, so the
    // clip covers something the registry is missing and is worth keeping
    // (vts-k5va). The panel used to hard-code false here, so binding from the
    // card created the person but never any fragment — "персоны есть, а
    // фрагментов у них нет".
    //
    // This grows the registry without a prune, which is safe precisely because
    // it is gated on a MANUAL binding: every fragment raises the chance the next
    // meeting resolves to `auto` above, which adds nothing. The loop damps
    // itself. Matching takes MIN(cosine_distance) over a person's fragments, so
    // extra samples widen coverage (a different mic, a noisier room) rather than
    // dilute an average.
    return { ...base, action: "bind_existing", speaker_id: r.selection, add_fragment: true };
  });
  // A task parked in awaiting_input is waiting for exactly this: once no voice
  // is left undecided, binding the last one should let it carry on rather than
  // making the user find the dialog just to press Continue. A voice marked as
  // noise counts as decided — it is not a person and never will be.
  const stillUndecided = rows.some(
    (r) => !r.noise && r.selection === NEW_PERSON_VALUE && !r.hasDecision && !(r === row && newName),
  );
  const awaiting = taskEl._runtime?.baseStatus === "awaiting_input";
  const continueTask = awaiting && !stillUndecided;

  try {
    await api(`/api/tasks/${encodeURIComponent(taskId)}/speakers`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ resolutions, continue_task: continueTask }),
    });
  } catch (err) {
    // Not the console alone: from the card that read as a chip that does
    // nothing — the same "it doesn't work" the dialog's silent catch produced.
    console.error("Failed to bind the speaker", err);
    row.selection = previous;
    row.noise = previousNoise;
    window.alert(t("voices.dialog.save_failed", { error: err?.message || String(err) }));
    return;
  }
  await loadSpeakerPanel(taskEl, taskId);
  if (continueTask) {
    // Same in-place refresh the dialog uses: loadTasks() would rebuild the list
    // and collapse the card the user is working in (bug #3, vts-552).
    await refreshTaskInPlace(taskId);
  }
}

function openSpeakerPanelPicker(taskEl, taskId, row) {
  const candidates = row.options
    .filter((o) => o.speaker_id !== NEW_PERSON_VALUE)
    .map((o) => ({ id: o.speaker_id, name: o.name, distance: o.distance }));
  openSpeakerPicker({
    title: t("speakers.panel.pick_title", { label: row.displayLabel }),
    candidates,
    allowNew: true,
    emptyText: t("speakers.panel.pick_empty"),
    onPick: async (item) => {
      if (item.isNew) {
        const name = window.prompt(t("speakers.registry.move_new_name_prompt"));
        // Cancelled or blank: leave the picker open, nothing was decided.
        if (!name || !name.trim()) return;
        closeSpeakerPicker();
        await bindSpeakerRow(taskEl, taskId, row, null, { newName: name });
        return;
      }
      closeSpeakerPicker();
      await bindSpeakerRow(taskEl, taskId, row, item.id);
    },
  });
}

function buildVoiceRow(label, match, allSpeakers) {
  const outcome = match.outcome === "auto" || match.outcome === "grey" || match.outcome === "miss"
    ? match.outcome
    : "miss";
  const candidates = Array.isArray(match.candidates) ? match.candidates : [];
  const candidateIds = new Set(candidates.map((c) => String(c.speaker_id)));
  // Sort ALL speakers by distance: matched candidates first (already ranked
  // by the matcher), then speakers absent from candidates (no comparable
  // distance — matching had zero fragments to compare, not "infinitely far"),
  // by name so the tail is at least stable/scannable.
  const unmatched = allSpeakers
    .filter((sp) => !candidateIds.has(String(sp.id)))
    .slice()
    .sort((a, b) => String(a.name).localeCompare(String(b.name)));
  const ranked = candidates
    .slice()
    .sort((a, b) => (Number(a.distance) || 0) - (Number(b.distance) || 0))
    .map((c) => ({ speaker_id: String(c.speaker_id), name: c.name, distance: c.distance }));
  const options = ranked.concat(
    unmatched.map((sp) => ({ speaker_id: String(sp.id), name: sp.name, distance: null }))
  );
  // A saved decision wins over the auto-match: reopening the dialog shows what
  // the operator bound (bug #1, vts-552). decided_speaker_id is the person they
  // chose; if it's still a selectable option, preselect it. A decision that
  // left the label anonymous (decided_speaker_id null but a decision exists) is
  // NOT auto-preselected to a candidate — the operator's "anonymous" stands, so
  // it falls through to "add new". Otherwise fall back to the auto-match rule.
  const decidedSpeakerId = match.decided_speaker_id ? String(match.decided_speaker_id) : null;
  const hasDecision = match.decided_is_noise !== null && match.decided_is_noise !== undefined;
  const decidedIsSelectable = decidedSpeakerId && options.some((o) => o.speaker_id === decidedSpeakerId);
  let initialSelection;
  if (decidedIsSelectable) {
    initialSelection = decidedSpeakerId;
  } else if (hasDecision) {
    // Decided anonymous (or the bound person was deleted) -> leave as "add new".
    initialSelection = NEW_PERSON_VALUE;
  } else {
    initialSelection = outcome !== "miss" && options.length > 0
      ? options[0].speaker_id
      : NEW_PERSON_VALUE;
  }
  return {
    label,
    outcome,
    // The transcript-consistent "Голос N" / name label shown to the operator,
    // instead of the raw SPEAKER_NN tag (bug #2, vts-552). Falls back to the
    // technical tag if the backend didn't supply one.
    displayLabel: typeof match.display_label === "string" && match.display_label
      ? match.display_label
      : label,
    matchedSpeakerId: match.speaker_id ? String(match.speaker_id) : null,
    // Exposed for the card's speakers panel, which must tell an operator's saved
    // decision apart from the dialog's pre-fill (see the `bound` check there).
    decidedSpeakerId,
    hasDecision,
    matchedDistance: typeof match.distance === "number" ? match.distance : null,
    options,
    selection: initialSelection,
    initialSelection,
    newName: "",
    addFragment: outcome !== "miss", // default ON for grey/auto; irrelevant (hidden) for miss's initial "add new"
    // Set once the user actually changes the dropdown away from a bound
    // candidate that had a fragment saved by THIS task in a prior save of
    // this same dialog session — drives the rollback confirm. Real backend
    // rollback keys off source_task_id; the UI only needs to know whether
    // the previous save's resolution for this label bound a candidate and
    // added a fragment, tracked via savedBinding below.
    savedBinding: null, // { speaker_id, addedFragment: bool } after a "Save" for this label
    // Noise flag (vts-552): the operator's saved decision wins over the
    // matcher's auto-detection when a decision exists (bug #1), so a reopened
    // dialog reflects what they chose. noiseAuto still records the MATCHER's
    // suggestion (drives the "auto" hint); noiseInitial is the dirty baseline;
    // noise is the live value.
    noise: hasDecision ? Boolean(match.decided_is_noise) : Boolean(match.noise),
    noiseInitial: hasDecision ? Boolean(match.decided_is_noise) : Boolean(match.noise),
    noiseAuto: Boolean(match.noise),
    share: typeof match.share === "number" ? match.share : 0,
    seconds: typeof match.seconds === "number" ? match.seconds : 0,
  };
}

function isVoiceRowDirty(row) {
  if (row.selection !== row.initialSelection) return true;
  if (row.selection === NEW_PERSON_VALUE && row.newName.trim()) return true;
  const defaultAddFragment = row.outcome !== "miss";
  if (row.selection !== NEW_PERSON_VALUE && row.addFragment !== defaultAddFragment) return true;
  if (row.noise !== row.noiseInitial) return true;
  return false;
}

function isVoiceDialogDirty() {
  if (!voiceDialogState) return false;
  return voiceDialogState.rows.some(isVoiceRowDirty);
}

function glyphForOutcome(outcome) {
  if (outcome === "auto") return "🟢";
  if (outcome === "grey") return "🟡";
  return "🔴";
}

// ---------------------------------------------------------------------------
// One speaker row, used by BOTH the resolution dialog and the card panel.
//
// These started as two implementations of the same thing and immediately began
// to drift — the panel had chips and a play button the dialog lacked, the
// dialog had a noise checkbox and a fragment option the panel lacked, and each
// had its own idea of what "bound" meant. One builder, two variants of the same
// markup, so a fix lands in both places at once.
//
// variant "dialog": the full row — select, new-name input, add-fragment.
// variant "panel":  the compact row — bound name or a pick action.
// Both get the play control, the similarity chips and the noise toggle.
function buildSpeakerRow(row, opts) {
  const { variant, onRebind, onPickPerson, onNoiseChange, playPreview } = opts;
  const li = document.createElement("li");
  li.className = "tokens-row voice-row";
  if (variant === "panel") li.classList.add("voice-row-compact");
  li.dataset.speakerLabel = row.label;

  // Outcome glyph: auto / grey / miss at a glance. Dialog only — the panel says
  // the same thing through the bound name or the "pick" action.
  if (variant === "dialog") {
    // A dot, not an emoji: the emoji rendered as tofu wherever the emoji font is
    // missing, and it could not follow the theme. Same vocabulary the task card
    // uses for status.
    const glyph = document.createElement("span");
    glyph.className = `voice-glyph outcome-${row.outcome}`;
    glyph.title = t(`voices.status.${row.outcome}`);
    glyph.setAttribute("aria-label", t(`voices.status.${row.outcome}`));
    li.appendChild(glyph);
  }

  // Play/stop the preview clip. Stop rather than pause: the clips are a few
  // seconds long, so resuming from the middle is never what you want.
  const play = document.createElement("button");
  play.type = "button";
  play.className = "voice-play-btn";
  play.setAttribute("aria-label", t("voices.row.play"));
  play.setAttribute("data-tooltip", t("voices.row.play"));
  play.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path class="play-icon" d="m9 7 9 5-9 5z"/><rect class="stop-icon hidden" x="8" y="8" width="8" height="8" rx="1.5"/></svg>';
  play.addEventListener("click", () => playPreview(row, play));
  li.appendChild(play);

  const body = document.createElement("div");
  body.className = "voice-row-body";

  const head = document.createElement("div");
  head.className = "voice-row-head";

  const labelEl = document.createElement("span");
  labelEl.className = "voice-row-label";
  // The transcript-consistent "Голос N" / name label, not the raw technical
  // SPEAKER_NN tag (bug #2, vts-552).
  labelEl.textContent = row.displayLabel;
  head.appendChild(labelEl);

  // Share display (vts-552): "13% · 2:05". row.seconds is the REAL diarized
  // speaking time — not share * media length, which over-states it because the
  // media includes silence. Falls back to percent alone for older tasks.
  const shareEl = document.createElement("span");
  shareEl.className = "voice-row-share";
  const percent = Math.round(row.share * 100);
  shareEl.textContent = row.seconds > 0
    ? t("voices.row.share", { percent, duration: formatDuration(row.seconds) })
    : t("voices.row.share_percent_only", { percent });
  head.appendChild(shareEl);

  // Noise: not a person and never will be, so a row marked as noise is settled.
  const noiseWrap = document.createElement("label");
  noiseWrap.className = "voice-row-noise-toggle";
  const noiseBox = document.createElement("input");
  noiseBox.type = "checkbox";
  noiseBox.checked = row.noise;
  noiseBox.addEventListener("change", () => {
    row.noise = noiseBox.checked;
    // Marking noise clears the binding: the two are mutually exclusive, and
    // sending both would be a contradictory resolution. Unchecking does NOT
    // restore the old person — the row simply goes back to undecided, because
    // guessing which binding to revive is worse than asking again.
    if (row.noise && row.selection !== NEW_PERSON_VALUE) {
      row.selection = NEW_PERSON_VALUE;
      if (select) select.value = NEW_PERSON_VALUE;
      nameInput?.classList.remove("hidden");
      fragmentLabel?.classList.add("hidden");
    }
    li.classList.toggle("voice-row-noise", row.noise);
    onNoiseChange?.(row, noiseBox.checked);
  });
  const noiseText = document.createElement("span");
  noiseText.textContent = t("voices.row.noise");
  noiseWrap.append(noiseBox, noiseText);
  head.appendChild(noiseWrap);

  let select = null;
  let nameInput = null;
  let fragmentLabel = null;

  if (variant === "dialog") {
    select = document.createElement("select");
    select.className = "voice-select";
    const addNewOption = () => {
      const opt = document.createElement("option");
      opt.value = NEW_PERSON_VALUE;
      opt.textContent = t("voices.row.new_person");
      return opt;
    };
    // miss: "<Add new person>" at the TOP (the model missed; the person list
    // still follows in case the user recognises the voice by ear anyway).
    if (row.outcome === "miss") select.appendChild(addNewOption());
    row.options.forEach((option) => {
      const el = document.createElement("option");
      el.value = option.speaker_id;
      el.textContent = option.name;
      select.appendChild(el);
    });
    // grey/auto: "<Add new person>" at the BOTTOM — a candidate is likelier.
    if (row.outcome !== "miss") select.appendChild(addNewOption());
    select.value = row.selection;
    head.appendChild(select);
  } else {
    // Panel: the answer to the row, or the way to give one.
    const bound = row.options.find((o) => o.speaker_id === row.selection)
      && row.selection !== NEW_PERSON_VALUE
      && (row.decidedSpeakerId || (row.outcome === "auto" && row.matchedSpeakerId));
    const action = document.createElement("button");
    action.type = "button";
    action.className = "btn-link voice-row-action";
    action.textContent = bound
      ? (row.options.find((o) => o.speaker_id === row.selection) || {}).name
      : t("speakers.panel.pick");
    action.addEventListener("click", () => onPickPerson(row));
    head.appendChild(action);
    if (!bound) li.classList.add("voice-row-unbound");
  }

  body.appendChild(head);

  if (variant === "dialog") {
    nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.className = "voice-new-name";
    nameInput.maxLength = 255;
    nameInput.placeholder = t("voices.row.name_placeholder");
    nameInput.value = row.newName;
    nameInput.classList.toggle("hidden", row.selection !== NEW_PERSON_VALUE);
    body.appendChild(nameInput);

    fragmentLabel = document.createElement("label");
    fragmentLabel.className = "voice-add-fragment";
    const fragmentCheckbox = document.createElement("input");
    fragmentCheckbox.type = "checkbox";
    fragmentCheckbox.checked = row.addFragment;
    fragmentLabel.appendChild(fragmentCheckbox);
    fragmentLabel.appendChild(document.createTextNode(t("voices.row.add_fragment")));
    // Only meaningful when binding to an existing candidate; hidden while "add
    // new" is selected, where the first fragment is implied rather than optional.
    fragmentLabel.classList.toggle("hidden", row.selection === NEW_PERSON_VALUE);
    body.appendChild(fragmentLabel);

    select.addEventListener("change", () => {
      const previousSelection = row.selection;
      onRebind(row, select.value, previousSelection);
      nameInput.classList.toggle("hidden", row.selection !== NEW_PERSON_VALUE);
      fragmentLabel.classList.toggle("hidden", row.selection === NEW_PERSON_VALUE);
      if (row.selection === NEW_PERSON_VALUE) nameInput.focus();
    });
    nameInput.addEventListener("input", () => { row.newName = nameInput.value; });
    fragmentCheckbox.addEventListener("change", () => { row.addFragment = fragmentCheckbox.checked; });
  }

  // Similarity chips: the matcher's nearest candidates, one click from binding.
  // Only for rows nobody is bound to — anything inside the auto threshold was
  // already decided, so listing candidates there restates a decision instead of
  // helping make one.
  const settled = row.decidedSpeakerId || (row.outcome === "auto" && row.matchedSpeakerId);
  if (!settled) {
    const near = row.options
      .filter((o) => typeof o.distance === "number" && o.distance <= SPEAKER_CANDIDATE_MAX_DISTANCE)
      .slice(0, 3);
    if (near.length) {
      const hints = document.createElement("div");
      hints.className = "voice-row-hints";
      const caption = document.createElement("span");
      caption.className = "voice-row-hints-label";
      caption.textContent = t("speakers.panel.looks_like");
      hints.appendChild(caption);
      for (const cand of near) {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "speaker-chip";
        const chipName = document.createElement("span");
        chipName.textContent = cand.name;
        const chipPct = document.createElement("span");
        chipPct.className = "speaker-chip-pct";
        // Cosine distance -> readable similarity. The metric really is 0..1
        // (speaker_match_max_distance_* in vts/core/config.py), so 1 - d is
        // honest rather than a curve invented for the display.
        chipPct.textContent = `${Math.round((1 - cand.distance) * 100)}%`;
        chip.append(chipName, chipPct);
        chip.addEventListener("click", () => {
          if (variant === "dialog") {
            onRebind(row, cand.speaker_id, row.selection);
            if (select) select.value = row.selection;
            nameInput?.classList.toggle("hidden", row.selection !== NEW_PERSON_VALUE);
            fragmentLabel?.classList.toggle("hidden", row.selection === NEW_PERSON_VALUE);
          } else {
            onPickPerson(row, cand.speaker_id);
          }
        });
        hints.appendChild(chip);
      }
      body.appendChild(hints);
    }
  }

  // Auto-detected-noise hint: only when the matcher set the flag.
  if (row.noiseAuto) {
    const hint = document.createElement("span");
    hint.className = "voice-row-noise-hint";
    hint.textContent = t("voices.row.noise_auto_hint");
    body.appendChild(hint);
  }

  li.classList.toggle("voice-row-noise", row.noise);
  li.appendChild(body);
  return li;
}

// One <audio> per surface, created on first use. Stopping the previous clip
// before starting another is the point: comparing voices means hearing them in
// turn, not at once.
function makePreviewPlayer(host, getTaskId) {
  return (row, btn) => {
    if (!host._previewAudio) {
      host._previewAudio = new Audio();
      host._previewAudio.preload = "none";
    }
    const audio = host._previewAudio;
    const stopAll = () => {
      host.querySelectorAll(".voice-play-btn.playing").forEach((el) => {
        el.classList.remove("playing");
        el.querySelector(".play-icon")?.classList.remove("hidden");
        el.querySelector(".stop-icon")?.classList.add("hidden");
      });
    };
    const playingThis = host._previewLabel === row.label && !audio.paused;
    audio.pause();
    stopAll();
    if (playingThis) {
      host._previewLabel = null;
      return;
    }
    // buildPath, not a bare URL: an admin viewing another user's task has
    // state.actingAs set, and the endpoint needs that param to authorize the
    // fetch — without it the request 404s (vts-552).
    audio.src = buildPath(
      `/api/tasks/${encodeURIComponent(getTaskId())}/speaker-previews/${encodeURIComponent(row.label)}/0/audio`
    );
    host._previewLabel = row.label;
    btn.classList.add("playing");
    btn.querySelector(".play-icon")?.classList.add("hidden");
    btn.querySelector(".stop-icon")?.classList.remove("hidden");
    const reset = () => {
      btn.classList.remove("playing");
      btn.querySelector(".play-icon")?.classList.remove("hidden");
      btn.querySelector(".stop-icon")?.classList.add("hidden");
    };
    audio.onended = reset;
    audio.onerror = () => {
      reset();
      btn.classList.add("no-preview");
      btn.setAttribute("data-tooltip", t("voices.row.preview_unavailable"));
    };
    void audio.play().catch(reset);
  };
}

function renderVoiceList() {
  if (!voiceListEl || !voiceDialogState) return;
  voiceListEl.innerHTML = "";
  const rows = voiceDialogState.rows;
  voiceListEmptyEl?.classList.toggle("hidden", rows.length > 0);
  voiceListEl.classList.toggle("hidden", rows.length === 0);

  const play = makePreviewPlayer(voiceListEl, () => voiceDialogState.taskId);
  rows.forEach((row) => {
    voiceListEl.appendChild(
      buildSpeakerRow(row, {
        variant: "dialog",
        onRebind: onVoiceRowRebind,
        playPreview: play,
      })
    );
  });
}

// Rebind-with-fragment-rollback confirm (spec "Откат фрагмента при
// перепривязке"): fires only when overriding a binding that THIS dialog
// session already saved with a fragment for this task. The actual rollback
// (deleting the VoiceSample whose source_task_id == this task) happens
// server-side keyed off source_task_id; this is only the UI confirmation.
function onVoiceRowRebind(row, newValue, previousValue) {
  // Picking a person clears the noise flag — the same exclusivity, from the
  // other side. Handled here so both the <select> and the similarity chips get
  // it, since both route through this function.
  if (newValue !== NEW_PERSON_VALUE && row.noise) {
    row.noise = false;
    const li = voiceListEl?.querySelector(`[data-speaker-label="${CSS.escape(row.label)}"]`);
    li?.classList.remove("voice-row-noise");
    const box = li?.querySelector(".voice-row-noise-toggle input");
    if (box) box.checked = false;
  }

  if (
    row.savedBinding &&
    row.savedBinding.addedFragment &&
    row.savedBinding.speaker_id === previousValue &&
    newValue !== previousValue
  ) {
    const prevName = (row.options.find((o) => o.speaker_id === previousValue) || {}).name || previousValue;
    if (!window.confirm(t("voices.confirm.rollback", { name: prevName }))) {
      // Revert the <select> back to its previous value without applying the change.
      const selectEl = voiceListEl?.querySelector(
        `[data-speaker-label="${CSS.escape(row.label)}"] .voice-select`
      );
      if (selectEl) selectEl.value = previousValue;
      return;
    }
  }
  row.selection = newValue;
}

// Maps outcome + prior/current binding to the MatchDecision.outcome the
// backend expects (see the spec's "Исходы" table). Mirrors it exactly so the
// calibration data the backend accumulates is meaningful.
function resolveOutcomeCode(row) {
  const boundExisting = row.selection !== NEW_PERSON_VALUE;
  if (row.outcome === "miss") {
    return boundExisting ? "manual_match" : "left_anonymous";
  }
  if (row.outcome === "auto") {
    // matchedSpeakerId is the auto-bound candidate; unchanged selection = accepted.
    return boundExisting && row.selection === row.matchedSpeakerId ? "auto_accepted" : "auto_overridden";
  }
  // grey
  if (!boundExisting) return "left_anonymous";
  return row.selection === row.options[0]?.speaker_id ? "confirmed" : "rejected";
}

function buildResolutions() {
  return voiceDialogState.rows.map((row) => {
    const bindingNew = row.selection === NEW_PERSON_VALUE;
    const outcomeCode = resolveOutcomeCode(row);
    const distance = row.options.find((o) => o.speaker_id === row.selection);
    const base = {
      speaker_label: row.label,
      outcome: outcomeCode,
      distance: distance && typeof distance.distance === "number" ? distance.distance : row.matchedDistance,
      is_noise: row.noise,
    };
    if (bindingNew) {
      if (row.newName.trim()) {
        return { ...base, action: "bind_new", new_name: row.newName.trim(), add_fragment: true };
      }
      return { ...base, action: "leave_anonymous", add_fragment: false };
    }
    if (row.outcome === "auto" && row.selection === row.matchedSpeakerId) {
      return { ...base, action: "accept_auto", speaker_id: row.selection, add_fragment: row.addFragment };
    }
    return { ...base, action: "bind_existing", speaker_id: row.selection, add_fragment: row.addFragment };
  });
}

function anyVoiceLeftAnonymous() {
  return voiceDialogState.rows.some(
    (row) => row.selection === NEW_PERSON_VALUE && !row.newName.trim()
  );
}

// Edit-after-summarization confirm (spec "Правка после начала суммаризации"):
// fires only if the task's summary has already started/finished. Reuses the
// same task list the main render loop already fetched rather than a fresh
// request — the dialog is opened from a rendered task row.
function taskSummaryStarted(taskId) {
  const taskEl = findTaskEl(taskId);
  const runtime = taskEl && taskEl._runtime;
  if (!runtime) return false;
  if (runtime.summaryReady) return true;
  const currentStep = String(runtime.currentStepName || "");
  return currentStep.startsWith("summarize") || currentStep.startsWith("finalize");
}

async function submitVoiceResolutions(continueTask) {
  if (!voiceDialogState || voiceSaveInFlight) return;
  // Capture before closeVoiceDialog nulls voiceDialogState — used to re-fetch
  // the transcript tab after the save so renamed/noise speakers re-render.
  const voiceTaskId = voiceDialogState.taskId;
  if (continueTask && anyVoiceLeftAnonymous()) {
    if (!window.confirm(t("voices.confirm.anonymous"))) return;
  }
  // Only warn about post-summarization edits when this dialog is reopened on
  // a task that already has a saved binding from a prior visit (i.e. this is
  // truly an edit, not the first-time resolution before anything downstream ran).
  const hadPriorSave = voiceDialogState.rows.some((row) => row.savedBinding !== null);
  if (hadPriorSave && taskSummaryStarted(voiceDialogState.taskId)) {
    if (!window.confirm(t("voices.confirm.edit_after_summary"))) return;
  }
  const resolutions = buildResolutions();
  const pressedBtn = continueTask ? voiceSaveContinueBtn : voiceSaveBtn;
  showVoiceDialogError("");
  setVoiceSaveBusy(true, pressedBtn);
  try {
    await api(`/api/tasks/${encodeURIComponent(voiceDialogState.taskId)}/speakers`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ resolutions, continue_task: continueTask }),
    });
  } catch (err) {
    // It used to end here, in the console only: the dialog simply stayed put,
    // which reads exactly like a button that does nothing.
    console.error("Failed to save voice resolutions", err);
    setVoiceSaveBusy(false, pressedBtn);
    showVoiceDialogError(t("voices.dialog.save_failed", { error: err?.message || String(err) }));
    return;
  }
  setVoiceSaveBusy(false, pressedBtn);
  // Record what was just saved so a later rebind in the same session (dialog
  // reopened without a page reload) can detect the rollback case, and reset
  // dirty tracking to the just-saved state.
  voiceDialogState.rows.forEach((row) => {
    row.savedBinding = row.selection !== NEW_PERSON_VALUE
      ? { speaker_id: row.selection, addedFragment: row.addFragment }
      : null;
    row.initialSelection = row.selection;
  });
  closeVoiceDialog({ skipConfirm: true });
  // Refresh this task IN PLACE (not loadTasks(), which rebuilds the whole list
  // and collapses the card — bug #3, vts-552). Preserves the expanded card and
  // its active tab.
  await refreshTaskInPlace(voiceTaskId);
  // Re-render the raw transcript for this task if it's the active tab, so the
  // just-saved speaker names / noise flags take effect without a manual reload.
  const taskEl = findTaskEl(voiceTaskId);
  if (taskEl && getActiveTabName(taskEl) === "transcript") {
    await loadTabContent(taskEl, voiceTaskId, "transcript");
  }
  // The card's speakers panel shows the same bindings this dialog just changed.
  // Without this the two disagree on screen until the card is collapsed and
  // reopened. Only reload a panel that has already been populated — an untouched
  // card should stay lazy.
  if (taskEl && taskEl._speakerRows) {
    await loadSpeakerPanel(taskEl, voiceTaskId);
  }
}

function closeVoiceDialog(opts = {}) {
  // Not while a save is on the wire: closing would null voiceDialogState under
  // the pending request, and the user would be left not knowing whether it
  // landed. The save path closes the dialog itself once it has answered.
  if (voiceSaveInFlight && !opts.skipConfirm) return;
  if (!opts.skipConfirm && isVoiceDialogDirty()) {
    if (!window.confirm(t("voices.confirm.discard"))) return;
  }
  voiceDialogState = null;
  if (voiceDialog?.open) voiceDialog.close();
}

async function openVoiceDialog(taskId, paused) {
  if (!voiceDialog) return;
  showVoiceDialogError("");
  let matches;
  let speakers;
  try {
    [matches, speakers] = await Promise.all([
      api(`/api/tasks/${encodeURIComponent(taskId)}/speaker-matches`),
      api("/api/speakers"),
    ]);
  } catch (err) {
    console.error("Failed to load voice matches", err);
    return;
  }
  const allSpeakers = Array.isArray(speakers) ? speakers : [];
  const labels = Object.keys(matches || {}).sort();
  voiceDialogState = {
    taskId,
    paused: Boolean(paused),
    // Rows sorted by speaking share, loudest first (vts-552).
    rows: labels
      .map((label) => buildVoiceRow(label, matches[label] || {}, allSpeakers))
      .sort((a, b) => b.share - a.share),
  };
  renderVoiceList();
  if (typeof voiceDialog.showModal === "function") {
    voiceDialog.showModal();
  } else {
    voiceDialog.setAttribute("open", "");
  }
  // "Save & continue" only makes sense on a paused (awaiting_input) task —
  // hide it when resolving/editing on a task that isn't waiting (vts-552).
  if (voiceSaveContinueBtn) {
    voiceSaveContinueBtn.classList.toggle("hidden", !voiceDialogState.paused);
  }
}

voiceSaveBtn?.addEventListener("click", () => {
  void submitVoiceResolutions(false);
});
voiceSaveContinueBtn?.addEventListener("click", () => {
  void submitVoiceResolutions(true);
});
voiceCancelBtn?.addEventListener("click", () => {
  closeVoiceDialog();
});
document.getElementById("voice-close-btn")?.addEventListener("click", () => {
  closeVoiceDialog();
});
voiceDialog?.addEventListener("cancel", (event) => {
  // Esc fires the native `cancel` event before closing; intercept so the
  // dirty-check confirm runs (backdrop click and the close button already go
  // through closeVoiceDialog via their own handlers, but Esc bypasses those).
  event.preventDefault();
  closeVoiceDialog();
});

// ---------- Presets manager dialog ----------

const presetsDialog = document.getElementById("presets-dialog");
const presetsListEl = document.getElementById("presets-list");
const presetForm = document.getElementById("preset-form");
const presetEditIdInput = document.getElementById("preset-edit-id");
const presetNameInput = document.getElementById("preset-name-input");
const presetEditLanguage = document.getElementById("preset-edit-language");
const presetEditAudioOnly = document.getElementById("preset-edit-audio_only");
const presetEditTranscript = document.getElementById("preset-edit-transcript");
const presetEditDiarize = document.getElementById("preset-edit-diarize");
const presetEditSpeakerNoManualStop = document.getElementById("preset-edit-speaker_no_manual_stop");
const presetEditPrompts = document.getElementById("preset-edit-prompts");
const presetSubmitBtn = document.getElementById("preset-submit-btn");
const presetCancelBtn = document.getElementById("preset-cancel-btn");
const presetNewBtn = document.getElementById("preset-new-btn");
const presetDeleteBtn = document.getElementById("preset-delete-btn");
const presetDuplicateBtn = document.getElementById("preset-duplicate-btn");
const presetEditDefault = document.getElementById("preset-edit-default");
const presetDefaultPill = document.getElementById("preset-default-pill");
const presetTagField = document.getElementById("preset-tags-field")
  ? createTagField({ container: document.getElementById("preset-tags-field") })
  : null;

// The preset currently open in the editor. The list rows only select; every
// action (delete, duplicate, make-default) reads this instead of closing over
// a row, which is what let the old per-row icon buttons act on a preset the
// user was not looking at.
let presetEditing = null;

let presetsManagerDefaultRef = null;

function presetRefEquals(a, b) {
  return !!a && !!b && a.source === b.source && String(a.id) === String(b.id);
}

function setPresetFormMode(editId) {
  if (presetEditIdInput) presetEditIdInput.value = editId || "";
  if (presetSubmitBtn) {
    presetSubmitBtn.textContent = editId
      ? t("preset.manage.edit")
      : t("preset.manage.create");
  }
  if (presetCancelBtn) presetCancelBtn.classList.toggle("hidden", !editId);

  // Actions belong to the open preset now, so they appear only when one is
  // open — and only the ones it actually supports. A system preset cannot be
  // edited or deleted, but duplicating it is the normal way to start from it.
  const editable = !!presetEditing && presetEditing.source === "user" && presetEditing.editable;
  presetDeleteBtn?.classList.toggle("hidden", !editable);
  // Tags are per user; system presets carry none and cannot be edited.
  document.getElementById("preset-tags-block")
    ?.classList.toggle("hidden", !!presetEditing && !editable);
  presetDuplicateBtn?.classList.toggle("hidden", !presetEditing);
  if (presetSubmitBtn) presetSubmitBtn.disabled = !!presetEditing && !editable;
}

/** Make the open preset the default.
 *
 *  Applied on CHANGE rather than on save, because "default" is a property of
 *  the USER, not of the preset: a system preset cannot be edited, so its Save
 *  button is disabled, and routing this through save made the checkbox dead for
 *  exactly the presets a new user is most likely to pick (reported: "the
 *  checkbox does not work"). Unticking is not offered — something must be the
 *  default — so the box only ever sets, and disables itself once set.
 */
async function applyPresetDefaultToggle() {
  if (!presetEditDefault || !presetEditing) return;
  if (!presetEditDefault.checked || presetEditDefault.disabled) return;
  const ref = { source: presetEditing.source, id: String(presetEditing.id) };
  try {
    await api("/api/me/default_preset", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(ref),
    });
  } catch (err) {
    // Put the box back: leaving it ticked would claim a default that the
    // server never accepted.
    console.error("Failed to set default preset", err);
    presetEditDefault.checked = false;
    return;
  }
  presetsManagerDefaultRef = ref;
  presetEditDefault.disabled = true;
  presetDefaultPill?.classList.add("disabled");
  await refreshPresetsManager();
  await loadPresets();
}

// Same dependency as the create form's pill (syncSpeakerNoManualStopToggle):
// meaningless without diarize, never cleared on disable (only dimmed) so a
// stray toggle doesn't mark the preset dirty.
function syncPresetSpeakerNoManualStopToggle() {
  if (!presetEditSpeakerNoManualStop) return;
  const disabled = !(presetEditDiarize && presetEditDiarize.checked);
  presetEditSpeakerNoManualStop.disabled = disabled;
  const pill = document.getElementById("preset-edit-speaker-no-manual-stop-pill");
  if (pill) pill.classList.toggle("disabled", disabled);
}

function resetPresetForm() {
  presetEditing = null;
  if (presetEditDefault) presetEditDefault.checked = false;
  if (presetNameInput) presetNameInput.value = "";
  if (presetEditLanguage) presetEditLanguage.value = "";
  if (presetEditAudioOnly) presetEditAudioOnly.checked = false;
  if (presetEditTranscript) presetEditTranscript.checked = true;
  if (presetEditDiarize) presetEditDiarize.checked = false;
  if (presetEditSpeakerNoManualStop) presetEditSpeakerNoManualStop.checked = false;
  syncPresetSpeakerNoManualStopToggle();
  if (presetEditPrompts) {
    renderPromptMultiselect(
      presetEditPrompts,
      promptsCache,
      [{ source: "system", id: "summary" }],
      { flat: true },
    );
  }
  // The delivery control needs drawing here too, for the same reason the
  // prompt list above does: this is the empty "new preset" form, and nothing
  // else fills it. renderDeliverySelectors() only UNHIDES this field — the
  // pill inside it is built by renderPresetDeliverySelect, which until now ran
  // only when a preset was picked from the list. So the dialog opened with the
  // "Deliver to" label above an empty gap.
  renderPresetDeliverySelect([]);
  if (presetTagField) presetTagField.setNames([]);
  setPresetFormMode("");
  renderPresetsListFromCache();
}

function fillPresetForm(preset) {
  if (!presetForm) return;
  presetEditing = preset;
  if (presetEditDefault) {
    presetEditDefault.checked = presetRefEquals(
      { source: preset.source, id: preset.id },
      presetsManagerDefaultRef
    );
    // Unchecking "default" has no meaning — something must be the default —
    // so the box only ever sets it, and the current default cannot clear itself.
    presetEditDefault.disabled = presetEditDefault.checked;
    presetDefaultPill?.classList.toggle("disabled", presetEditDefault.checked);
  }
  if (presetNameInput) presetNameInput.value = preset.name || "";
  const opts = preset.options || {};
  if (presetEditLanguage) presetEditLanguage.value = opts.language || "";
  if (presetEditAudioOnly) presetEditAudioOnly.checked = !!opts.audio_only;
  if (presetEditTranscript) presetEditTranscript.checked = !!opts.transcript;
  if (presetEditDiarize) presetEditDiarize.checked = !!opts.diarize;
  if (presetEditSpeakerNoManualStop) presetEditSpeakerNoManualStop.checked = !!opts.speaker_no_manual_stop;
  syncPresetSpeakerNoManualStopToggle();
  if (presetEditPrompts) {
    const { filtered } = filterDanglingPrompts(opts.prompts);
    renderPromptMultiselect(presetEditPrompts, promptsCache, filtered, {
      flat: true,
    });
  }
  // Destinations that no longer exist are dropped rather than rendered as
  // ghost rows: the preset keeps working, and re-saving prunes them.
  renderPresetDeliverySelect(
    (opts.delivery || []).filter((d) =>
      deliveryTargetsList().some((t) => t.id === d.deliver_to)
    )
  );
  // Stored as ids; shown by current name. System presets carry none.
  if (presetTagField) presetTagField.setNames(presetTagNames(preset));
  setPresetFormMode(preset.id);
  // Re-render so the picked row shows as active; the list is the only place
  // that tells you which preset the editor is showing.
  renderPresetsListFromCache();
  presetNameInput?.focus();
}

async function duplicatePreset(preset) {
  try {
    await api("/api/presets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: `${presetLabel(preset)}${t("preset.copy_suffix")}`,
        options: preset.options || {},
      }),
    });
  } catch (err) {
    console.error("Failed to duplicate preset", err);
    return;
  }
  await refreshPresetsManager();
  await loadPresets();
}

async function deletePreset(preset) {
  if (!window.confirm(`${t("preset.manage.delete")}: ${preset.name}?`)) {
    return;
  }
  try {
    const resp = await fetch(buildPath(`/api/presets/${encodeURIComponent(preset.id)}`), {
      method: "DELETE",
    });
    if (!resp.ok) return;
  } catch (err) {
    console.error("Failed to delete preset", err);
    return;
  }
  if (presetEditIdInput?.value === String(preset.id)) resetPresetForm();
  await refreshPresetsManager();
  await loadPresets();
}

// Presets the manager last loaded, so picking a row can re-render the list
// (to move the `active` mark) without another round trip.
let presetsManagerCache = [];

function renderPresetsListFromCache() {
  renderPresetsList(presetsManagerCache, presetsManagerDefaultRef);
}

function renderPresetsList(presets, defaultRef) {
  if (!presetsListEl) return;
  presetsManagerCache = presets;
  presetsListEl.innerHTML = "";
  const editingId = presetEditIdInput?.value || "";
  for (const preset of presets) {
    // A selectable list item, not a row of buttons (redesign v2), matching the
    // prompts manager. Four icon buttons per row made every preset look like a
    // control panel and hid what each one actually does behind a tooltip.
    const row = document.createElement("button");
    row.type = "button";
    row.className = "mgr-item";
    row.dataset.presetId = preset.id;
    if (
      String(preset.id) === String(editingId) &&
      presetEditing &&
      presetEditing.source === preset.source
    ) {
      row.classList.add("active");
    }

    const body = document.createElement("span");
    body.className = "mgr-item-body";

    const name = document.createElement("span");
    name.className = "mgr-item-name";
    name.textContent = presetLabel(preset);
    body.appendChild(name);

    // What the preset DOES, under its name — the same summary the preset pill
    // menu shows, which is what makes the list readable without opening each one.
    const summary = presetSummary(preset);
    if (summary) {
      const sub = document.createElement("span");
      sub.className = "mgr-item-sub";
      sub.textContent = summary;
      body.appendChild(sub);
    }

    if (preset.source === "system") {
      const badge = document.createElement("span");
      badge.className = "badge info sm prompt-badge-system";
      badge.textContent = t("preset.manage.system_badge");
      body.appendChild(badge);
    }
    if (presetRefEquals({ source: preset.source, id: preset.id }, defaultRef)) {
      const badge = document.createElement("span");
      badge.className = "badge sm prompt-badge-default";
      badge.textContent = t("preset.manage.default_badge");
      body.appendChild(badge);
    }

    row.appendChild(body);
    row.addEventListener("click", () => fillPresetForm(preset));
    presetsListEl.appendChild(row);
  }
}

async function refreshPresetsManager() {
  if (!presetsListEl) return;
  try {
    const presets = await api("/api/presets");
    let defaultRef = null;
    try {
      defaultRef = await api("/api/me/default_preset");
    } catch (err) {
      console.error("Failed to load default preset", err);
    }
    presetsManagerDefaultRef = defaultRef;
    const list = Array.isArray(presets) ? presets : [];
    // Keep the editor pointed at the same preset across a refresh — a save
    // returns a fresh object, and holding the stale one made the row lose its
    // `active` mark and the action buttons read the wrong `editable`.
    if (presetEditing) {
      const again = list.find(
        (p) => p.source === presetEditing.source && String(p.id) === String(presetEditing.id)
      );
      if (again) presetEditing = again;
    }
    renderPresetsList(list, defaultRef);
  } catch (err) {
    console.error("Failed to load presets", err);
  }
}

document.getElementById("presets-btn")?.addEventListener("click", async () => {
  if (!presetsDialog) return;
  resetPresetForm();
  // Fresh tags before any preset is shown: an id the cache does not know is
  // dropped from the field, and saving would then drop it from the preset.
  await Promise.all([loadPrompts(), loadTags()]);
  await refreshPresetsManager();
  if (typeof presetsDialog.showModal === "function") {
    presetsDialog.showModal();
  } else {
    presetsDialog.setAttribute("open", "");
  }
});

document.getElementById("presets-close-btn")?.addEventListener("click", () => {
  presetsDialog?.close();
});

// ---------------------------------------------------------------------------
// Manage tags (vts-qwcj): every tag with how many recordings carry it. Rename
// inline, delete after a confirmation naming that number, create at the top.
// A change reaches what is on screen without a reload: chips on loaded cards,
// the new-task form and the tag filters follow a rename and drop a deleted tag.
// ---------------------------------------------------------------------------

const tagsDialog = document.getElementById("tags-dialog");
const tagsListEl = document.getElementById("tags-list");
const tagCreateForm = document.getElementById("tag-create-form");
const tagCreateInput = document.getElementById("tag-create-input");
const tagCreateError = document.getElementById("tag-create-error");

const TAG_RENAME_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16z" /><path d="M13.5 6.5l4 4" /></svg>';
const TAG_DELETE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 7h14" /><path d="M10 7V4.5h4V7" /><path d="M7 7l1 13h8l1-13" /></svg>';

function apiStatus(err) {
  const match = String((err && err.message) || "").match(/^(\d{3}):/);
  return match ? Number(match[1]) : 0;
}

// The parsed JSON body of an API error, {} when it is not JSON.
function apiErrorBody(err) {
  const text = String((err && err.message) || "").replace(/^\d{3}:\s*/, "");
  try {
    const body = JSON.parse(text);
    return body && typeof body === "object" ? body : {};
  } catch {
    return {};
  }
}

// The server's `detail` for an error shown as it is (a 422 on a bad name).
function apiErrorDetail(err) {
  const text = String((err && err.message) || "").replace(/^\d{3}:\s*/, "");
  try {
    const detail = JSON.parse(text).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail[0] && typeof detail[0].msg === "string") return detail[0].msg;
  } catch {
    // not JSON: show the text
  }
  return text;
}

function showInlineError(el, text) {
  if (!el) return;
  el.textContent = text || "";
  el.classList.toggle("hidden", !text);
}

/** A tag was renamed (`newName`) or deleted (`newName` null): patch every
 *  place that holds it. Cards hold ids, so they match by id; the form and the
 *  filters hold names. A filter that lost a tag re-queries its list. */
function applyTagChange(id, oldName, newName) {
  const sameId = (tag) => String(tag.id) === String(id);
  const patch = (tags) => (newName === null
    ? tags.filter((tag) => !sameId(tag))
    : tags.map((tag) => (sameId(tag) ? { ...tag, name: newName } : tag)));
  document.querySelectorAll(".task").forEach((card) => {
    const tags = card._runtime && card._runtime.tags;
    if (Array.isArray(tags) && tags.some(sameId)) setCardTags(card, patch(tags));
  });
  libraryItems = libraryItems.map((item) => {
    const tags = tagList(item.tags);
    return tags.some(sameId) ? { ...item, tags: patch(tags) } : item;
  });
  if (formTagField) formTagField.replaceName(oldName, newName);
  presetTagContribution = presetTagContribution
    .map((name) => (tagKey(name) === tagKey(oldName) ? newName : name))
    .filter((name) => name !== null);
  for (const scope of ["tasks", "library"]) {
    const field = tagFilters[scope].field;
    if (!field || !field.replaceName(oldName, newName)) continue;
    syncTagMatch(scope);
    if (newName !== null) {
      // Same tag, new name: the list is already right, only the saved names move.
      if (scope === "tasks") saveFilters();
    } else if (scope === "tasks") {
      onFilterChanged();
    } else {
      reloadLibraryFiltered(0);
    }
  }
}

function tagRowButton(className, labelKey, icon) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = `icon-btn ghost ${className}`;
  btn.setAttribute("data-i18n-title", labelKey);
  btn.setAttribute("data-i18n-aria-label", labelKey);
  btn.innerHTML = icon;
  return btn;
}

function buildTagRow(tag) {
  const count = Number(tag.count) || 0;
  const row = document.createElement("li");
  row.className = count ? "tag-row" : "tag-row tag-row--unused";
  row.dataset.tagId = String(tag.id);
  const main = document.createElement("span");
  main.className = "tag-row-main";
  const nameEl = document.createElement("span");
  nameEl.className = "tag-row-name";
  nameEl.textContent = tag.name;
  const countEl = document.createElement("span");
  countEl.className = count ? "tag-row-count" : "tag-row-count hidden";
  countEl.textContent = String(count);
  main.append(nameEl, countEl);
  const renameBtn = tagRowButton("tag-row-rename", "menu.rename", TAG_RENAME_ICON);
  const deleteBtn = tagRowButton("tag-row-delete", "menu.delete", TAG_DELETE_ICON);
  const error = document.createElement("p");
  error.className = "tag-row-error hidden";
  error.setAttribute("role", "alert");
  row.append(main, renameBtn, deleteBtn, error);
  renameBtn.addEventListener("click", () => startTagRename(row, tag));
  deleteBtn.addEventListener("click", () => void deleteTagClicked(tag));
  applyI18n(row);
  return row;
}

function renderTagsManager() {
  if (!tagsListEl) return;
  tagsListEl.replaceChildren(...tagsCache.map(buildTagRow));
}

async function reloadTagsManager() {
  await loadTags();
  renderTagsManager();
}

// Enter saves, Esc cancels (the rename, not the dialog), leaving cancels. A
// 409 keeps the input open with "already exists" under it.
function startTagRename(row, tag) {
  const existing = row.querySelector(".tag-row-input");
  if (existing) {
    existing.focus();
    return;
  }
  const main = row.querySelector(".tag-row-main");
  const error = row.querySelector(".tag-row-error");
  const input = document.createElement("input");
  input.type = "text";
  input.className = "text-input tag-row-input";
  input.maxLength = TAG_NAME_MAX;
  input.autocomplete = "off";
  input.value = tag.name;
  input.setAttribute("aria-label", t("menu.rename"));
  main.classList.add("hidden");
  main.after(input);
  row.classList.add("tag-row--editing");
  let busy = false;
  let closed = false;
  const close = () => {
    closed = true;
    input.remove();
    main.classList.remove("hidden");
    row.classList.remove("tag-row--editing");
    showInlineError(error, "");
  };
  input.addEventListener("keydown", async (event) => {
    if (event.isComposing) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      if (!busy) close();
      return;
    }
    if (event.key !== "Enter") return;
    event.preventDefault();
    const name = normalizeTagName(input.value);
    if (busy || !name) return;
    if (name === tag.name) {
      close();
      return;
    }
    busy = true;
    let renamed;
    try {
      renamed = await api(`/api/tags/${encodeURIComponent(tag.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
    } catch (err) {
      busy = false;
      showInlineError(error, apiStatus(err) === 409 ? t("tags.exists") : apiErrorDetail(err));
      input.focus();
      return;
    }
    close();
    const newName = (renamed && typeof renamed.name === "string" && renamed.name) || name;
    // Patch the cache first: a chip repainted before the re-read must not
    // read the new name as a tag that does not exist.
    tagsCache = tagsCache.map((item) => (String(item.id) === String(tag.id) ? { ...item, name: newName } : item));
    applyTagChange(tag.id, tag.name, newName);
    await reloadTagsManager();
  });
  input.addEventListener("blur", () => {
    if (!busy && !closed) close();
  });
  input.focus();
  input.select();
}

async function deleteTagClicked(tag) {
  const count = Number(tag.count) || 0;
  if (!window.confirm(t("tags.delete.confirm", { name: tag.name, count }))) return;
  try {
    await api(`/api/tags/${encodeURIComponent(tag.id)}`, { method: "DELETE" });
  } catch (err) {
    // 404: already gone — the outcome the user asked for.
    if (apiStatus(err) !== 404) {
      window.alert(apiErrorDetail(err));
      await reloadTagsManager();
      return;
    }
  }
  tagsCache = tagsCache.filter((item) => String(item.id) !== String(tag.id));
  applyTagChange(tag.id, tag.name, null);
  await reloadTagsManager();
}

tagCreateForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = normalizeTagName(tagCreateInput?.value);
  if (!name) return;
  try {
    await api("/api/tags", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
  } catch (err) {
    showInlineError(tagCreateError, apiStatus(err) === 409 ? t("tags.exists") : apiErrorDetail(err));
    return;
  }
  if (tagCreateInput) tagCreateInput.value = "";
  showInlineError(tagCreateError, "");
  await reloadTagsManager();
});

tagCreateInput?.addEventListener("input", () => showInlineError(tagCreateError, ""));

document.getElementById("tags-btn")?.addEventListener("click", async () => {
  if (!tagsDialog) return;
  if (tagCreateInput) tagCreateInput.value = "";
  showInlineError(tagCreateError, "");
  await reloadTagsManager();
  if (typeof tagsDialog.showModal === "function") {
    tagsDialog.showModal();
  } else {
    tagsDialog.setAttribute("open", "");
  }
});

document.getElementById("tags-close-btn")?.addEventListener("click", () => {
  tagsDialog?.close();
});

document.getElementById("task-about-close-btn")?.addEventListener("click", () => {
  taskAboutDialog?.close();
});

// Listen on the dialog rather than the button: <dialog> also closes on Esc and
// from other call sites, and a stale reference here would keep step events
// redrawing a dialog nobody is looking at (vts-4k1e).
taskAboutDialog?.addEventListener("close", () => {
  aboutDialogTask = null;
});

presetCancelBtn?.addEventListener("click", () => {
  resetPresetForm();
});

presetEditDiarize?.addEventListener("change", syncPresetSpeakerNoManualStopToggle);

// Applied immediately, not on save — see applyPresetDefaultToggle. Only when a
// preset is actually open; on the empty create form there is nothing to point
// the default at yet, and the save path handles that case once an id exists.
presetEditDefault?.addEventListener("change", () => {
  if (presetEditing) void applyPresetDefaultToggle();
});

const presetFormError = document.getElementById("preset-form-error");

presetForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const editId = presetEditIdInput?.value || "";
  const name = (presetNameInput?.value || "").trim();
  if (!name) return;
  const options = {
    language: presetEditLanguage ? presetEditLanguage.value || "" : "",
    audio_only: !!(presetEditAudioOnly && presetEditAudioOnly.checked),
    transcript: !!(presetEditTranscript && presetEditTranscript.checked),
    diarize: !!(presetEditDiarize && presetEditDiarize.checked),
    speaker_no_manual_stop: !!(presetEditSpeakerNoManualStop && presetEditSpeakerNoManualStop.checked),
    prompts: getSelectedFrom(presetEditPrompts),
    delivery: selectedDeliveryRefs(presetDeliverySelect),
  };
  try {
    // Ids, not names, and always sent: PATCH replaces the options wholesale,
    // so a body without `tags` would wipe them (vts-qwcj).
    // Without the tag list the field could not show the preset's tags, so keep
    // what it stores instead of writing [].
    showInlineError(presetFormError, "");
    if (editId && !tagsLoadedOk) {
      const stored = presetEditing && presetEditing.options;
      options.tags = stored && Array.isArray(stored.tags) ? stored.tags : [];
    } else {
      if (presetTagField) presetTagField.commitPending();
      options.tags = presetTagField ? await tagIdsForNames(presetTagField.getNames()) : [];
    }
    let resp;
    if (editId) {
      resp = await fetch(buildPath(`/api/presets/${encodeURIComponent(editId)}`), {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, options }),
      });
    } else {
      resp = await fetch(buildPath("/api/presets"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, options }),
      });
    }
    if (!resp.ok) {
      const body = await resp.json().catch(() => null);
      showInlineError(presetFormError, (body && typeof body.detail === "string" && body.detail) || t("preset.save_failed"));
      return;
    }
    // For an EXISTING preset the box is applied the moment it is ticked (see
    // applyPresetDefaultToggle), because a system preset's Save is disabled and
    // routing it through save made the box dead there. A brand-new preset has
    // no id until this response arrives, so that one case is still handled here.
    if (!editId && presetEditDefault?.checked && !presetEditDefault.disabled) {
      const saved = await resp.json().catch(() => null);
      if (saved && saved.id) {
        try {
          await api("/api/me/default_preset", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ source: saved.source || "user", id: String(saved.id) }),
          });
        } catch (err) {
          console.error("Failed to set default preset", err);
        }
      }
    }
  } catch (err) {
    console.error("Failed to save preset", err);
    showInlineError(presetFormError, apiErrorDetail(err) || t("preset.save_failed"));
    return;
  }
  resetPresetForm();
  await refreshPresetsManager();
  await loadPresets();
  void loadTags();
});

// The list rows only select, so creating starts from an explicit empty editor.
presetNewBtn?.addEventListener("click", () => {
  resetPresetForm();
  presetNameInput?.focus();
});

// Both act on the preset open in the editor, never on a row the user is not
// looking at.
presetDeleteBtn?.addEventListener("click", () => {
  if (presetEditing) deletePreset(presetEditing);
});

presetDuplicateBtn?.addEventListener("click", () => {
  if (presetEditing) duplicatePreset(presetEditing);
});


// ---------- Main views: Tasks and Library ----------
//
// Tasks are JOBS — they run, fail, get restarted. Recordings are what those
// jobs produced, and they outlive them. One list had to speak both vocabularies
// at once; two views let each show only what applies.
//
// The Library reuses renderTaskCard rather than growing a second card
// implementation. The card is marked `data-card-kind="recording"` and reads
// its content from /api/recordings/{id}/… (cardContentUrl), so it works after
// its task is gone; task-addressed actions use the recording's source_task_id.
// What belongs to a job (progress, status, log, restart, diarize) is hidden by
// that marker instead of being reimplemented.

const mainTabs = document.querySelectorAll(".main-tab");
const libraryList = document.getElementById("library-list");
const libraryCount = document.getElementById("library-count");
const libraryQ = document.getElementById("library-q");
const libraryHits = document.getElementById("library-hits");
const libraryHitsList = document.getElementById("library-hits-list");
const libraryHitsSummary = document.getElementById("library-hits-summary");
const libraryHitsClear = document.getElementById("library-hits-clear");
const libraryEmptyState = document.getElementById("library-empty-state");
const libraryRefreshBtn = document.getElementById("library-refresh-btn");
const librarySearchBtn = document.getElementById("library-search-btn");
const libraryFrom = document.getElementById("library-from");
const libraryTo = document.getElementById("library-to");
const libraryClear = document.getElementById("library-clear");

let libraryLoaded = false;
// Whose list the library holds or is loading: the `as_user` it was requested
// with (state.actingAs, "" for oneself), or null when nothing was requested
// since the last reset. refreshAll() compares it to tell a user switch from a
// boot that merely caught up with a load already under way.
let libraryScope = null;
let libraryItems = [];
// Paged like the task list. Loading everything at once truncated at the
// server's 200-row cap without saying so, and got slower with every recording.
const libraryPaging = {
  pageSize: 30, loading: false, exhausted: false,
  // Cursors {ts, id} on (listed_at, id), the server's order. Paging by offset
  // shifted as soon as a recording was inserted on top, and the next page then
  // repeated a row (vts-lzad). head = top card, tail = last card.
  head: null, tail: null,
  // Task ids whose recording entered the library above the head while the tab
  // was open: what the "New recordings (N)" banner counts.
  newIds: new Set(),
  // Task ids whose recording is listed but older than the head. Listed order
  // never changes (listed_at is set once), so such a task is never newer and
  // is not looked up again until the list restarts. Not-yet-listed tasks are
  // NOT cached: their first text can come with any later event.
  olderIds: new Set(),
  // Whether the current epoch's first page has arrived. Until it has, the list
  // has no head, "newer than nothing" is true for everything, and a lookup
  // would announce a recording page 1 is about to show.
  firstPageLoaded: false,
  // What the SERVER says the library holds. The count next to the heading was
  // showing how many rows were on screen, so it climbed as you scrolled — a
  // paging artefact reported as a number about your library.
  total: 0,
  // Bumped on every reset. A page requested for the previous user that lands
  // after a switch must be discarded, not appended to the new user's list —
  // the same guard the task list keeps.
  epoch: 0,
};

function resetLibraryState() {
  libraryPaging.epoch += 1;
  libraryPaging.loading = false;
  libraryPaging.exhausted = false;
  libraryPaging.total = 0;
  libraryItems = [];
  updateLibraryCursors();
  libraryLoaded = false;
  libraryScope = null;
  libraryPaging.firstPageLoaded = false;
  libraryPaging.olderIds.clear();
  clearNewRecordingsBanner();
  if (libraryList) libraryList.textContent = "";
  updateLibraryCount(libraryItems);
}

// One recording gone: remove its card in place rather than rebuilding the list,
// which would collapse whatever the user has open — the reason removeTask stopped
// reloading the task list (01e2f92).
function dropLibraryCardForTask(taskId) {
  const id = String(taskId);
  const before = libraryItems.length;
  libraryItems = libraryItems.filter(
    (r) => String(r.source_task_id || "") !== id && String(r.id) !== id,
  );
  const dropped = before - libraryItems.length;
  if (!dropped) return;
  const sel = `[data-source-task-id="${CSS.escape(id)}"], [data-recording-id="${CSS.escape(id)}"]`;
  libraryList?.querySelectorAll(sel).forEach((el) => el.remove());
  libraryPaging.total = Math.max(0, (libraryPaging.total || 0) - dropped);
  // Paging is by cursor, so a gone row shifts nothing; only the cursors move
  // if it was the top or last card.
  updateLibraryCursors();
  updateLibraryCount(libraryItems);
}

function showMainView(view) {
  const target = view === "library" ? "library" : "tasks";
  mainTabs.forEach((tab) => {
    const on = tab.dataset.view === target;
    tab.classList.toggle("active", on);
    tab.setAttribute("aria-selected", on ? "true" : "false");
  });
  const tasksView = document.getElementById("view-tasks");
  const libraryView = document.getElementById("view-library");
  if (tasksView) tasksView.hidden = target !== "tasks";
  if (libraryView) libraryView.hidden = target !== "library";
  try {
    localStorage.setItem("vts.mainView", target);
  } catch {
    // Private mode or blocked storage: the choice just does not persist.
  }
  if (target === "library" && !libraryLoaded) {
    void loadLibrary();
  }
}

mainTabs.forEach((tab) => {
  tab.addEventListener("click", () => showMainView(tab.dataset.view || "tasks"));
});

// A recording, shaped like the task the card expects. Only the fields
// createRuntime actually reads are supplied; everything job-shaped is left
// absent on purpose, so a card cannot show progress for something that is not
// running.
function recordingAsTask(recording) {
  return {
    // Task-addressed actions go through this id, the task's when there is
    // one; content and the player go through recording_id (vts-lzad).
    id: recording.source_task_id || recording.id,
    recording_id: recording.id,
    source_url: recording.source_url || "",
    source_title: displayNameFor(recording.title, recording.source_url),
    status: "completed",
    created_at: recording.created_at,
    updated_at: recording.updated_at,
    steps: [],
    // The card decides which tabs exist from these. A recording has whatever
    // its artifacts say it has — probed server-side, since archiving removes
    // the media while the transcript stays.
    transcript_path: recording.has_transcript ? "present" : null,
    // The processed transcript is its own artifact and its own tab; without
    // this the tab sat disabled even for recordings that have one.
    redacted_path: recording.has_redacted ? "present" : null,
    summary_path: recording.has_summary ? "present" : null,
    media_path: recording.has_media ? "present" : null,
    // Makes the title a player link; the player is addressed by the recording
    // and shows the transcript alone once the media is gone.
    player_ready: Boolean(recording.has_media || recording.has_transcript),
    // A user prompt's result ("Memo") is a tab too. These are snapshotted onto
    // the recording, so they are here even when the task is long gone.
    options: {
      prompts: (recording.prompt_results || []).map((r) => ({ source: r.source, id: r.id })),
      prompt_results: recording.prompt_results || [],
    },
    capabilities: {},
    progress: {},
    stats: {},
    tags: recording.tags || [],
  };
}

function buildLibraryCard(item) {
  // renderTaskCard returns the card ELEMENT itself, so the marker goes on it
  // — not on something inside it.
  const root = renderTaskCard(recordingAsTask(item), { kind: "recording" });
  root.dataset.recordingId = String(item.id || "");
  root._recording = item;
  // A recording is not a task, and must not answer to a task's id: several
  // lookups key off data-task-id, and a library card carrying one made the
  // task list think it was already rendered. The id it needs for artifact
  // URLs lives on _runtime, which is unaffected.
  if (item.source_task_id) {
    root.dataset.sourceTaskId = String(item.source_task_id);
  }
  root.removeAttribute("data-task-id");
  if (!item.source_task_id) {
    // The task is gone. The content stays readable through the recording, but
    // nothing that acts on the task is offered.
    root.dataset.detached = "1";
  }
  applyLibraryMeta(root, item);
  return root;
}

function renderLibraryList(items) {
  if (!libraryList) return;
  libraryList.textContent = "";
  for (const item of items) {
    libraryList.appendChild(buildLibraryCard(item));
  }
  updateLibraryCount(items);
}

function findLibraryCardForTask(taskId) {
  if (!libraryList || !taskId) return null;
  return libraryList.querySelector(`[data-source-task-id="${CSS.escape(String(taskId))}"]`);
}

function updateLibraryCount(items) {
  if (libraryEmptyState) {
    // Nothing is said under content-search results: the answer to that search
    // is the passages above, and "nothing here yet" beneath them contradicted
    // it. A filter that matched nothing is not an empty library either.
    const searching = libraryHits ? !libraryHits.hidden : false;
    const filteredNow = Boolean(
      (libraryQ?.value || "").trim() || (libraryFrom?.value || "") || (libraryTo?.value || "")
      || tagFilterNames("library").length
    );
    const key = filteredNow ? "library.no_matches" : "library.empty";
    libraryEmptyState.hidden = items.length > 0 || searching;
    libraryEmptyState.dataset.i18n = key;
    libraryEmptyState.textContent = t(key);
  }
  if (libraryCount) {
    // Unfiltered: the library's size, which does not change as you scroll.
    // Filtered: how many rows match, since that is the question a filter asks —
    // and the filter runs over what has been loaded, so say so rather than
    // implying it searched everything.
    const filtered = Boolean(
      (libraryQ?.value || "").trim() || (libraryFrom?.value || "") || (libraryTo?.value || "")
      || tagFilterNames("library").length
    );
    const shown = filtered ? items.length : (libraryPaging.total || items.length);
    libraryCount.textContent = String(shown);
    libraryCount.classList.toggle("hidden", !shown);
  }
}

// Duration, language and what the recording still has — the facts a library
// row is scanned by, and the ones that survive the media being archived.
function applyLibraryMeta(root, item) {
  const holder = root.querySelector(".task-meta-row") || root.querySelector(".task-header-row");
  if (!holder) return;
  // Also the live repaint of a shown card (vts-lzad): replace, never stack.
  root.querySelectorAll(".library-meta").forEach((el) => el.remove());
  const meta = document.createElement("div");
  meta.className = "library-meta";
  const parts = [];
  if (typeof item.duration_sec === "number" && item.duration_sec > 0) {
    parts.push(formatDuration(item.duration_sec));
  }
  if (item.language) parts.push(String(item.language).toUpperCase());
  if (item.state === "processing") parts.push(t("library.state_processing"));
  else if (item.state === "incomplete") parts.push(t("library.state_incomplete"));
  if (!item.source_task_id) parts.push(t("library.detached"));
  meta.textContent = parts.join(" · ");
  if (parts.length) holder.appendChild(meta);
}

function updateLibrarySentinel() {
  const sentinel = document.getElementById("library-sentinel");
  if (!sentinel) return;
  const p = libraryPaging;
  sentinel.hidden = false;
  const spinner = sentinel.querySelector(".task-sentinel-spinner");
  if (spinner) spinner.hidden = !p.loading;
  const end = sentinel.querySelector(".task-sentinel-end");
  if (end) end.hidden = !p.exhausted || !libraryItems.length;
  const more = sentinel.querySelector("#library-load-more");
  // The button is the fallback for a list too short to scroll — with compact
  // cards that is ordinary, and then the observer never fires at all.
  if (more) more.hidden = p.exhausted || p.loading;
}

// The library's filters as query parameters. Every request that lists
// recordings sends them — the pages, the load-newer fetch and the per-task
// lookup — so a recording the filters exclude is neither shown nor announced.
function libraryFilterParams(params) {
  // Filters go to the SERVER. Filtering the loaded page instead answers
  // "not among the ones you have", which a user cannot tell apart from
  // "does not exist" — the recording they want may be on page 2.
  const needle = (libraryQ?.value || "").trim();
  const from = (libraryFrom?.value || "").trim();
  const to = (libraryTo?.value || "").trim();
  if (needle) params.set("q", needle);
  if (from) params.set("created_from", `${from}T00:00:00Z`);
  // Through the END of the "to" day: the input is a date, so a recording
  // made that afternoon must match rather than be cut off at midnight.
  if (to) params.set("created_to", `${to}T23:59:59Z`);
  return appendTagParams(params, "library");
}

// A recording's position in the library's order. null for one without a
// listed_at (a server that predates it): sending "undefined" as a cursor would
// be rejected, and no cursor at all is the honest fallback.
function libraryCursorOf(item) {
  if (!item || !item.listed_at) return null;
  return { ts: item.listed_at, id: String(item.id) };
}

function updateLibraryCursors() {
  libraryPaging.head = libraryCursorOf(libraryItems[0]);
  libraryPaging.tail = libraryCursorOf(libraryItems[libraryItems.length - 1]);
}

async function loadLibrary() {
  if (!libraryList) return;
  libraryScope = state.actingAs;
  const p = libraryPaging;
  // A new query (filter change, refresh) restarts the list, and must be able
  // to interrupt a page still in flight for the old one rather than be blocked
  // by it — the epoch bump makes that page's answer land nowhere, the same
  // ownership the task list's loadFirstPage keeps.
  p.epoch += 1;
  p.loading = false;
  p.exhausted = false;
  p.firstPageLoaded = false;
  p.olderIds.clear();
  libraryItems = [];
  updateLibraryCursors();
  clearNewRecordingsBanner();
  await loadLibraryPage();
}

async function loadLibraryPage() {
  const p = libraryPaging;
  if (p.loading || p.exhausted) return;
  const myEpoch = p.epoch;
  p.loading = true;
  updateLibrarySentinel();
  try {
    const firstPage = libraryItems.length === 0;
    if (!firstPage && !p.tail) {
      // No cursor to continue from (an item without listed_at): asking again
      // without one would return page 1 forever.
      p.exhausted = true;
      return;
    }
    const params = libraryFilterParams(new URLSearchParams({ limit: String(p.pageSize) }));
    if (!firstPage) {
      params.set("before_ts", p.tail.ts);
      params.set("before_id", p.tail.id);
    }
    const payload = await api(`/api/recordings?${params.toString()}`);
    if (myEpoch !== p.epoch) return; // the user switched while this was in flight
    const fetched = payload && Array.isArray(payload.items) ? payload.items : [];
    if (payload && Number.isFinite(payload.total)) {
      libraryPaging.total = payload.total;
    }
    // A recording prepended from the banner can come round again on a later
    // page only if the server's order disagrees with ours; never show it twice.
    const known = new Set(libraryItems.map((r) => String(r.id)));
    const items = fetched.filter((r) => !known.has(String(r.id)));
    libraryItems = libraryItems.concat(items);
    updateLibraryCursors();
    // A short page means the end. Comparing against the requested size rather
    // than a total keeps this correct if recordings are added while paging.
    // A page that brought nothing new ends it too, so a server that repeats
    // rows cannot keep the sentinel fetching forever.
    p.exhausted = fetched.length < p.pageSize || (!firstPage && items.length === 0);
    libraryLoaded = true;
    p.firstPageLoaded = true;
    if (firstPage) {
      applyLibraryFilter();
    } else {
      // Later pages are appended: rebuilding the list would collapse the
      // cards the user has open above.
      for (const item of items) libraryList.appendChild(buildLibraryCard(item));
      updateLibraryCount(libraryItems);
    }
  } catch {
    if (myEpoch !== p.epoch) return; // a failure from before the reset is not news
    // A failed load must not read as "you have nothing".
    if (libraryEmptyState && !libraryItems.length) {
      libraryEmptyState.dataset.i18n = "library.load_failed";
      libraryEmptyState.textContent = t("library.load_failed");
      libraryEmptyState.hidden = false;
    }
  } finally {
    // A stale call must not clear `loading` for the load that replaced it.
    if (myEpoch === p.epoch) {
      p.loading = false;
      updateLibrarySentinel();
    }
  }
}

// --- Live library (vts-lzad) ------------------------------------------------
// The library behaves like the task list: a recording that enters it while the
// tab is open is announced by a banner, and a shown recording repaints its
// state mark in place. There is no library event on the server: the task
// events are the signal, and the page asks for that task's recording.

function clearNewRecordingsBanner() {
  libraryPaging.newIds.clear();
  const b = document.getElementById("new-recordings-banner");
  if (b) b.hidden = true;
}

function showNewRecordingsBanner() {
  const b = document.getElementById("new-recordings-banner");
  const c = document.getElementById("new-recordings-count");
  if (!b) return;
  const n = libraryPaging.newIds.size;
  if (n === 0) { b.hidden = true; return; }
  if (c) c.textContent = `(${n})`;
  b.hidden = false;
}

// Task events come in bursts (a transcript segment every few seconds, several
// status changes in a row), so the lookup is debounced per task and never runs
// twice at once for the same task; an event that lands during a lookup earns
// one more lookup afterwards, so the last state wins.
const LIBRARY_LOOKUP_DEBOUNCE_MS = 500;
const libraryLookups = new Map(); // taskId -> { timer, inFlight, again }

function scheduleLibraryLookup(taskId) {
  // Never loaded: the first visit loads it fresh, nothing to announce against.
  // Restarting (filter change, refresh): page 1 will show whatever is there.
  if (!libraryLoaded || !libraryPaging.firstPageLoaded || !taskId) return;
  const id = String(taskId);
  // Already announced and waiting for a click: nothing new to learn.
  if (libraryPaging.newIds.has(id)) return;
  // Known to be listed below the head, and not on screen (a card that paging
  // brought in since still takes its state updates).
  if (libraryPaging.olderIds.has(id) && !findLibraryCardForTask(id)) return;
  let entry = libraryLookups.get(id);
  if (!entry) {
    entry = { timer: null, inFlight: false, again: false };
    libraryLookups.set(id, entry);
  }
  if (entry.inFlight) {
    entry.again = true;
    return;
  }
  if (entry.timer) clearTimeout(entry.timer);
  entry.timer = setTimeout(() => void runLibraryLookup(id), LIBRARY_LOOKUP_DEBOUNCE_MS);
}

async function runLibraryLookup(taskId) {
  const entry = libraryLookups.get(taskId);
  if (!entry) return;
  entry.timer = null;
  entry.inFlight = true;
  const p = libraryPaging;
  const myEpoch = p.epoch;
  try {
    const params = libraryFilterParams(new URLSearchParams({ task_id: taskId, limit: "1" }));
    let payload;
    try {
      payload = await api(`/api/recordings?${params.toString()}`);
    } catch {
      return;
    }
    // A reset (filter change, refresh, user switch) while this was in flight:
    // the answer describes a list that is no longer on screen.
    if (myEpoch !== p.epoch || !libraryLoaded || !p.firstPageLoaded) return;
    const item = payload && Array.isArray(payload.items) ? payload.items[0] : null;
    if (!item) return; // not listed (no text yet) or outside the filters
    const card = findLibraryCardForTask(taskId);
    if (card) {
      repaintLibraryCard(card, item);
      return;
    }
    // Re-checked after the await, like maybeFlagNewerTask: the recording may
    // have been pulled in by the banner click while this was in flight.
    if (p.newIds.has(taskId)) return;
    if (isNewerThan(item.listed_at, item.id, p.head)) {
      p.newIds.add(taskId);
      showNewRecordingsBanner();
    } else {
      p.olderIds.add(taskId);
    }
  } finally {
    // While in flight, scheduling only sets `again`, so no timer is pending:
    // drop the entry, and start over if events arrived meanwhile.
    libraryLookups.delete(taskId);
    if (entry.again) scheduleLibraryLookup(taskId);
  }
}

// A shown card takes the fresh recording without being rebuilt: rebuilding
// would collapse an open card and lose its tab and scroll.
function repaintLibraryCard(card, item) {
  card._recording = item;
  libraryItems = libraryItems.map((r) => (String(r.id) === String(item.id) ? item : r));
  applyLibraryMeta(card, item);
  if (card._runtime) card._runtime.tags = tagList(item.tags);
  renderTaskTags(card);
}

// Banner click: what entered the library above the top card, newest on top,
// inserted card by card so the ones already there (and whatever is open in
// them) stay as they are. Then scrolls to the top like the task list's
// loadNewer, so what was asked for is in view; loaded pages stay loaded.
async function loadNewerRecordings() {
  const p = libraryPaging;
  if (p.loading) return;
  if (!p.head) {
    // Nothing loaded to keep: an empty library just loads.
    await loadLibrary();
    return;
  }
  const myEpoch = p.epoch;
  p.loading = true;
  try {
    const params = libraryFilterParams(new URLSearchParams({
      limit: String(p.pageSize),
      order: "asc",
      after_ts: p.head.ts,
      after_id: p.head.id,
    }));
    let payload;
    try {
      payload = await api(`/api/recordings?${params.toString()}`);
    } catch {
      return;
    }
    if (myEpoch !== p.epoch) return;
    const fetched = payload && Array.isArray(payload.items) ? payload.items : [];
    if (Number.isFinite(payload?.total)) p.total = payload.total;
    const known = new Set(libraryItems.map((r) => String(r.id)));
    // Ascending from the server: each one goes on top of the previous.
    for (const item of fetched) {
      p.newIds.delete(String(item.source_task_id || item.id));
      if (known.has(String(item.id))) continue;
      libraryItems.unshift(item);
      libraryList?.prepend(buildLibraryCard(item));
    }
    updateLibraryCursors();
    updateLibraryCount(libraryItems);
    // A full page may have more above it; a short one has brought everything.
    if (fetched.length < p.pageSize) {
      clearNewRecordingsBanner();
    } else {
      showNewRecordingsBanner();
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  } finally {
    if (myEpoch === p.epoch) {
      p.loading = false;
      updateLibrarySentinel();
    }
  }
}

document.getElementById("new-recordings-banner")
  ?.addEventListener("click", () => void loadNewerRecordings());

// Typing filters by name. It is deliberately not the content search: that one
// costs an embedding round-trip, so it waits for Enter.
function applyLibraryFilter() {
  // The rows now arrive already filtered, so this only renders them and
  // reflects whether a filter is active. Re-filtering here would reintroduce
  // the bug it used to cause: the client can only ever see loaded pages.
  const needle = (libraryQ?.value || "").trim();
  const from = (libraryFrom?.value || "").trim();
  const to = (libraryTo?.value || "").trim();
  if (libraryClear) {
    libraryClear.classList.toggle("hidden", !needle && !from && !to && !tagFilterNames("library").length);
  }
  renderLibraryList(libraryItems);
}

// Changing a filter changes the QUERY, so the list restarts from offset 0
// rather than being narrowed in place. Debounced: without it every keystroke
// is a round trip, and the answers can arrive out of order.
let libraryFilterTimer = null;
function reloadLibraryFiltered(delay = 250) {
  if (libraryFilterTimer) clearTimeout(libraryFilterTimer);
  libraryFilterTimer = setTimeout(() => {
    libraryFilterTimer = null;
    loadLibrary();
  }, delay);
}

libraryQ?.addEventListener("input", () => {
  // Debounced, because the name filter is now a server round trip.
  reloadLibraryFiltered();
});

libraryQ?.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    void searchLibraryContent();
  }
});

libraryFrom?.addEventListener("change", () => reloadLibraryFiltered(0));
libraryTo?.addEventListener("change", () => reloadLibraryFiltered(0));

// Content search as an explicit action. Enter still works, but nothing on
// screen said so — a button beside the field is what makes it discoverable.
librarySearchBtn?.addEventListener("click", () => {
  void searchLibraryContent();
});

libraryClear?.addEventListener("click", () => {
  if (libraryQ) libraryQ.value = "";
  if (libraryFrom) libraryFrom.value = "";
  if (libraryTo) libraryTo.value = "";
  setTagFilter("library", [], "all");
  if (libraryHits) libraryHits.hidden = true;
  reloadLibraryFiltered(0);
});

libraryRefreshBtn?.addEventListener("click", () => {
  libraryLoaded = false;
  void loadLibrary();
});

libraryHitsClear?.addEventListener("click", () => {
  if (libraryHits) libraryHits.hidden = true;
  if (libraryQ) libraryQ.value = "";
  reloadLibraryFiltered(0);
});

// Semantic search over what was SAID. Returns passages, and an empty result is
// an answer — the corpus does not cover the question — so it is stated rather
// than left as a blank area.
async function searchLibraryContent() {
  const query = (libraryQ?.value || "").trim();
  if (!query || !libraryHits) return;
  libraryHits.hidden = false;
  updateLibraryCount(libraryItems);
  if (libraryHitsSummary) libraryHitsSummary.textContent = t("library.searching");
  if (libraryHitsList) libraryHitsList.textContent = "";
  try {
    const payload = await api(`/api/search?q=${encodeURIComponent(query)}&limit=20`);
    const hits = payload && Array.isArray(payload.hits) ? payload.hits : [];
    renderLibraryHits(query, hits);
  } catch {
    if (libraryHitsSummary) libraryHitsSummary.textContent = t("library.search_failed");
  }
}

// The passage around a hit, as timed lines. Rendered from the RECORDING's
// transcript, so it works whether or not the task still exists.
function renderHitContext(container, payload, hit) {
  container.textContent = "";
  const entries = payload && Array.isArray(payload.entries) ? payload.entries : [];
  if (!entries.length) {
    container.textContent = t("library.context_empty");
    return;
  }
  for (const entry of entries) {
    const line = document.createElement("p");
    line.className = "library-context-line";
    // The hit's own line is marked, so the quote is findable in its context
    // rather than the reader having to scan for it.
    const isHit = typeof hit.start_sec === "number"
      && entry.start_sec <= hit.start_sec + 0.01
      && entry.end_sec >= hit.start_sec - 0.01;
    if (isHit) line.classList.add("is-hit");

    const time = document.createElement("span");
    time.className = "library-context-time";
    time.textContent = formatDuration(entry.start_sec || 0);
    line.append(time);

    if (entry.speaker) {
      const who = document.createElement("span");
      who.className = "library-context-speaker";
      who.textContent = entry.speaker;
      line.append(who);
    }
    const text = document.createElement("span");
    text.textContent = entry.text || "";
    line.append(text);
    container.append(line);
  }
}

function renderLibraryHits(query, hits) {
  if (!libraryHitsList || !libraryHitsSummary) return;
  libraryHitsList.textContent = "";
  if (!hits.length) {
    // Not a failure: the recordings do not cover this.
    libraryHitsSummary.textContent = t("library.no_matches", { query });
    return;
  }
  libraryHitsSummary.textContent = t("library.matches", { count: hits.length, query });
  for (const hit of hits) {
    const row = document.createElement("div");
    row.className = "library-hit";

    const head = document.createElement("div");
    head.className = "library-hit-head";
    const title = document.createElement("span");
    title.className = "library-hit-title";
    title.textContent = hit.title || t("library.no_title");
    head.append(title);

    const when = document.createElement("span");
    when.className = "library-hit-time";
    when.textContent = formatDuration(hit.start_sec || 0);
    head.append(when);
    row.append(head);

    const text = document.createElement("p");
    text.className = "library-hit-text";
    text.textContent = hit.text || "";
    row.append(text);

    // Expand the passage IN PLACE, from the recording. Linking only to
    // /player/{task}?t= was the obvious move and the wrong one: it 404'd once
    // the task was deleted, which made a library result depend on a job that
    // may be long gone. The transcript belongs to the recording, so that is
    // where it is read from.
    // Icon buttons rather than two differently-shaped text links: they are two
    // ways of following the same hit, so they belong in one row of equals.
    const actions = document.createElement("div");
    actions.className = "library-hit-actions";

    const expand = document.createElement("button");
    expand.type = "button";
    expand.className = "icon-btn ghost library-hit-expand";
    expand.title = t("library.show_context");
    expand.setAttribute("aria-label", t("library.show_context"));
    expand.innerHTML =
      '<svg viewBox="0 0 24 24" aria-hidden="true">' +
      '<path d="M4 6h16M4 12h10M4 18h13" /><path d="M17 15l3 3-3 3" /></svg>';
    const context = document.createElement("div");
    context.className = "library-hit-context";
    context.hidden = true;
    expand.addEventListener("click", async () => {
      if (!context.hidden) {
        context.hidden = true;
        expand.title = t("library.show_context");
        expand.setAttribute("aria-label", t("library.show_context"));
        expand.classList.remove("active");
        return;
      }
      expand.title = t("library.loading_context");
      try {
        const payload = await api(
          `/api/recordings/${encodeURIComponent(hit.recording_id)}/transcript` +
          `?around_sec=${encodeURIComponent(String(hit.start_sec || 0))}&window_sec=45`
        );
        renderHitContext(context, payload, hit);
        context.hidden = false;
        expand.title = t("library.hide_context");
        expand.setAttribute("aria-label", t("library.hide_context"));
        expand.classList.add("active");
      } catch {
        context.textContent = t("library.context_failed");
        context.hidden = false;
        expand.title = t("library.show_context");
      }
    });
    actions.append(expand);
    // Watching the moment sits beside the expander. The player is opened by
    // the RECORDING (vts-lzad): /player/{id} takes a recording id, plays the
    // media while the task has it, and falls back to the transcript with the
    // cited sentence marked once the task is gone — so the link never dies.
    if (hit.recording_id) {
      const link = document.createElement("a");
      link.className = "icon-btn ghost library-hit-link";
      link.href = buildPath(
        `/player/${encodeURIComponent(hit.recording_id)}?t=${encodeURIComponent(
          String(Math.floor(hit.start_sec || 0))
        )}`
      );
      // A new tab, like every other player link in the app: following a
      // citation should not throw away the search you ran to find it.
      link.target = "_blank";
      link.rel = "noopener";
      link.title = t("library.open_in_player");
      link.setAttribute("aria-label", t("library.open_in_player"));
      link.innerHTML =
        '<svg viewBox="0 0 24 24" aria-hidden="true">' +
        '<path d="M8 5v14l11-7z" /></svg>';
      actions.append(link);
    }
    row.append(actions, context);
    libraryHitsList.append(row);
  }
}

try {
  const saved = localStorage.getItem("vts.mainView");
  if (saved === "library") showMainView("library");
} catch {
  // No stored preference; Tasks stays the default.
}

// ---------- About a recording ----------
//
// The task dialog answers "how did this run go" — pipeline steps, timings,
// restart history. A recording has none of that and should not pretend to. This
// answers "what is this recording": its own metadata, what survives on disk,
// and how much text there is.

const recordingAboutDialog = document.getElementById("recording-about-dialog");
const recordingAboutTitle = document.getElementById("recording-about-title");
const recordingAboutGrid = document.getElementById("recording-about-grid");

document.getElementById("recording-about-close-btn")
  ?.addEventListener("click", () => recordingAboutDialog?.close());

function aboutRow(label, value) {
  const row = document.createElement("div");
  row.className = "about-row";
  const l = document.createElement("span");
  l.className = "about-label";
  l.textContent = label;
  const v = document.createElement("span");
  v.className = "about-value mono";
  v.textContent = value;
  row.append(l, v);
  return row;
}

async function openRecordingAboutDialog(recording) {
  if (!recordingAboutDialog || !recordingAboutGrid) return;
  recordingAboutGrid.textContent = "";
  if (recordingAboutTitle) {
    recordingAboutTitle.textContent =
      displayNameFor(recording.title, recording.source_url) || t("library.no_title");
  }

  const dash = "—";
  const rows = [
    [t("about.id"), String(recording.id || "")],
    [t("about.created"), recording.created_at
      ? new Date(recording.created_at).toLocaleString() : dash],
    [t("about.media"), typeof recording.duration_sec === "number" && recording.duration_sec > 0
      ? formatDuration(recording.duration_sec) : dash],
    [t("about.language"), recording.language ? String(recording.language).toUpperCase() : dash],
    [t("about.source_url"), recording.source_url || dash],
    // What actually survives — the question a library raises and the task
    // dialog never answered.
    [t("tab.transcript"), recording.has_transcript ? "✓" : dash],
    [t("tab.redacted"), recording.has_redacted ? "✓" : dash],
    [t("tab.summary"), recording.has_summary ? "✓" : dash],
    [t("library.has_media"), recording.has_media ? "✓" : dash],
  ];
  for (const [label, value] of rows) {
    recordingAboutGrid.append(aboutRow(label, value));
  }

  // Sizes come from the artifacts themselves: the task dialog's character
  // counts live in task stats, which a recording does not have.
  const sizes = [
    ["raw", t("tab.transcript")],
    ["redacted", t("tab.redacted")],
    ["summary", t("tab.summary")],
  ];
  for (const [variant, label] of sizes) {
    try {
      const payload = await api(
        `/api/recordings/${encodeURIComponent(recording.id)}/transcript?variant=${variant}`
      );
      const chars = String(payload?.content || "").length;
      if (chars) {
        recordingAboutGrid.append(
          aboutRow(`${label}, ${t("about.chars")}`, formatMetricChars(chars))
        );
      }
    } catch {
      // Absent artifact: the row above already says it is not there.
    }
  }

  if (!recordingAboutDialog.open) recordingAboutDialog.showModal();
}

// ---------- Share dialog ----------
//
// One question only — WHICH artifact. See collectShareOptions / shareTabArtifact
// for why there is no "via Telegram / WhatsApp / mail" choice.

const shareDialog = document.getElementById("share-dialog");
const shareOptionsEl = document.getElementById("share-options");
const shareNoteEl = document.getElementById("share-note");
const shareCloseBtn = document.getElementById("share-close-btn");
const shareSubmitBtn = document.getElementById("share-submit-btn");
let shareTaskEl = null;
let shareTaskId = null;
let shareChoices = [];
let preparedShare = null;

async function prepareShareChoice(key) {
  const option = shareChoices.find((o) => shareOptionKey(o) === key);
  preparedShare = null;
  if (shareSubmitBtn) shareSubmitBtn.disabled = true;
  if (!option || !shareTaskEl || !shareTaskId) return;
  const taskEl = shareTaskEl;
  const taskId = shareTaskId;
  const text = await loadShareContent(taskEl, taskId, option);
  // Ignore a result from a selection (or task) that changed while loading.
  const selected = shareOptionsEl?.querySelector('input[name="share-choice"]:checked');
  if (shareTaskEl !== taskEl || shareTaskId !== taskId || selected?.value !== key) return;
  preparedShare = { option, text };
  if (shareSubmitBtn) shareSubmitBtn.disabled = !text;
}

function renderShareOptions(options) {
  if (!shareOptionsEl) return;
  shareOptionsEl.textContent = "";
  options.forEach((option, index) => {
    const key = shareOptionKey(option);
    const row = document.createElement("label");
    row.className = "share-option";
    const input = document.createElement("input");
    input.type = "radio";
    input.name = "share-choice";
    input.value = key;
    input.checked = index === 0;
    const span = document.createElement("span");
    // textContent, not data-i18n: the label is already resolved (a prompt tab
    // carries the prompt's own name, which has no i18n key).
    span.textContent = option.label;
    row.append(input, span);
    shareOptionsEl.append(row);
  });
  if (!options.length) {
    const empty = document.createElement("p");
    empty.className = "share-empty";
    empty.textContent = t("share.empty");
    shareOptionsEl.append(empty);
  }
  if (shareSubmitBtn) {
    shareSubmitBtn.disabled = options.length === 0;
  }
}

function openShareDialog(taskEl, taskId) {
  if (!shareDialog) return;
  shareTaskEl = taskEl;
  shareTaskId = taskId;
  shareChoices = collectShareOptions(taskEl);
  renderShareOptions(shareChoices);
  const selected = shareOptionsEl?.querySelector('input[name="share-choice"]:checked');
  void prepareShareChoice(String(selected?.value || ""));
  // State the fallback up front rather than surprising the user with a download
  // after they pressed "Share".
  if (shareNoteEl) {
    shareNoteEl.hidden = canShareFiles();
  }
  if (!shareDialog.open) {
    shareDialog.showModal();
  }
}

shareCloseBtn?.addEventListener("click", () => shareDialog?.close());

shareOptionsEl?.addEventListener("change", (event) => {
  const input = event.target;
  if (input instanceof HTMLInputElement && input.name === "share-choice") {
    void prepareShareChoice(input.value);
  }
});

shareSubmitBtn?.addEventListener("click", async () => {
  const selected = shareOptionsEl?.querySelector('input[name="share-choice"]:checked');
  const key = String(selected?.value || "");
  const option = shareChoices.find((o) => shareOptionKey(o) === key);
  if (!option || !shareTaskEl || !shareTaskId || preparedShare?.option !== option) {
    return;
  }
  const taskEl = shareTaskEl;
  const taskId = shareTaskId;
  // Share BEFORE closing: navigator.share() must be called from within the
  // user-gesture window, and closing the dialog first has been known to end it.
  // The dialog closes afterwards, once the system sheet has been handed the
  // file (or the download fallback has run).
  try {
    await shareTabArtifact(taskEl, taskId, option, preparedShare.text);
  } finally {
    shareDialog?.close();
  }
});

// ---------- Restart final dialog ----------

const restartFinalDialog = document.getElementById("restart-final-dialog");
const restartFinalSelect = document.getElementById("restart-final-select");
const restartFinalCloseBtn = document.getElementById("restart-final-close-btn");
const restartFinalSubmitBtn = document.getElementById("restart-final-submit-btn");
const restartFinalPreset = document.getElementById("restart-final-preset");
let restartFinalTaskId = null;

function updateRestartFinalSubmitState() {
  if (!restartFinalSubmitBtn) return;
  restartFinalSubmitBtn.disabled = getSelectedFrom(restartFinalSelect).length === 0;
}

async function populateRestartFinalPresets() {
  if (!restartFinalPreset) {
    return;
  }
  if (!presetsCache.length) {
    await loadPresets();
  }
  restartFinalPreset.innerHTML = "";
  const none = document.createElement("option");
  none.value = "";
  none.textContent = t("restart_final.preset_none");
  restartFinalPreset.appendChild(none);
  for (const preset of presetsCache) {
    const opt = document.createElement("option");
    opt.value = `${preset.source}:${preset.id}`;
    opt.textContent = presetLabel(preset);
    restartFinalPreset.appendChild(opt);
  }
  restartFinalPreset.value = ""; // reset to the neutral item on each open
}

async function openRestartFinalDialog(task) {
  if (!restartFinalDialog || !restartFinalSelect) {
    restartSummary(task.id, "final_only");
    return;
  }
  restartFinalTaskId = task.id;
  let prompts = [];
  try {
    prompts = await api("/api/prompts");
  } catch (err) {
    console.error("Failed to load prompts", err);
  }
  const selected =
    Array.isArray(task.options?.prompts) && task.options.prompts.length
      ? task.options.prompts
      : [{ source: "system", id: "summary" }];
  renderPromptMultiselect(restartFinalSelect, prompts, selected, { flat: true });
  await populateRestartFinalPresets();
  updateRestartFinalSubmitState();
  if (typeof restartFinalDialog.showModal === "function") {
    restartFinalDialog.showModal();
  } else {
    restartFinalDialog.setAttribute("open", "");
  }
}

restartFinalSelect?.addEventListener("change", updateRestartFinalSubmitState);

restartFinalPreset?.addEventListener("change", () => {
  const value = restartFinalPreset.value;
  if (!value) {
    return; // "—" selected: leave the current multiselect as-is
  }
  const idx = value.indexOf(":");
  const source = value.slice(0, idx);
  const id = value.slice(idx + 1);
  const preset = presetsCache.find((p) => p.source === source && p.id === id);
  if (!preset) {
    return;
  }
  const promptRefs = (preset.options && preset.options.prompts) || [];
  const { filtered } = filterDanglingPrompts(promptRefs);
  renderPromptMultiselect(restartFinalSelect, promptsCache, filtered, { flat: true });
  updateRestartFinalSubmitState();
});

restartFinalCloseBtn?.addEventListener("click", () => {
  restartFinalDialog?.close();
});

restartFinalSubmitBtn?.addEventListener("click", async () => {
  const prompts = getSelectedFrom(restartFinalSelect);
  if (!prompts.length || restartFinalTaskId == null) return;
  await apiBatchPost("/api/tasks/" + encodeURIComponent(restartFinalTaskId) + "/restart_summary", {
    mode: "final_only",
    prompts,
  });
  restartFinalDialog?.close();
  await loadTasks();
});

// ---------- Web Push ----------

const pushToggleBtn = document.getElementById("push-toggle-btn");
let pushConfig = null;

function urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const output = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) output[i] = raw.charCodeAt(i);
  return output;
}

function pushSupported() {
  return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
}

async function getPushSubscription() {
  try {
    const reg = await navigator.serviceWorker.ready;
    return await reg.pushManager.getSubscription();
  } catch {
    return null;
  }
}

function setPushButtonState(state) {
  if (!pushToggleBtn) return;
  const label =
    state === "subscribed"
      ? t("action.disable_notifications")
      : t("action.enable_notifications");
  pushToggleBtn.title = label;
  pushToggleBtn.setAttribute("aria-label", label);
  // Write into the label span, never the button: the button also holds an <svg>
  // icon that assigning textContent would destroy (vts-nr4).
  const pushLabel = pushToggleBtn.querySelector("span");
  if (pushLabel) pushLabel.textContent = label;
  pushToggleBtn.classList.toggle("push-active", state === "subscribed");
  pushToggleBtn.disabled = state === "pending";
}

async function loadPushConfig() {
  if (!pushToggleBtn) return;
  if (!pushSupported()) return;
  try {
    pushConfig = await api("/api/push/config");
  } catch {
    return;
  }
  if (!pushConfig || !pushConfig.enabled) return;
  pushToggleBtn.classList.remove("hidden");
  const sub = await getPushSubscription();
  setPushButtonState(sub ? "subscribed" : "idle");
}

async function loadProgressWeights() {
  try {
    const data = await api("/api/progress-weights");
    if (data && data.weights && typeof data.weights === "object") {
      serverStepWeights = data.weights;
      serverFinalFallback = Number.isFinite(Number(data.final_summary_fallback))
        ? Number(data.final_summary_fallback)
        : null;
    }
  } catch {
    // keep nulls -> getStepWeight falls back to hardcoded STEP_WEIGHT_SECONDS
  }
}

async function loadUploadConfig() {
  try {
    uploadConfig = await api("/api/uploads/config");
  } catch {
    uploadConfig = null; // fall back to single-shot for all sizes
  }
}

async function subscribeToPush() {
  if (!pushConfig || !pushConfig.public_key) {
    window.alert(t("push.not_configured"));
    return;
  }
  if (Notification.permission === "denied") {
    window.alert(t("push.blocked"));
    return;
  }
  setPushButtonState("pending");
  try {
    if (Notification.permission !== "granted") {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        setPushButtonState("idle");
        return;
      }
    }
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: urlBase64ToUint8Array(pushConfig.public_key),
    });
    const json = sub.toJSON();
    await api("/api/push/subscribe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        endpoint: sub.endpoint,
        p256dh: json.keys && json.keys.p256dh,
        auth: json.keys && json.keys.auth,
        user_agent: navigator.userAgent,
      }),
    });
    setPushButtonState("subscribed");
  } catch (err) {
    console.error("push subscribe failed", err);
    setPushButtonState("idle");
  }
}

async function unsubscribeFromPush() {
  setPushButtonState("pending");
  try {
    const sub = await getPushSubscription();
    if (sub) {
      await api("/api/push/unsubscribe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ endpoint: sub.endpoint }),
      }).catch(() => {});
      await sub.unsubscribe();
    }
  } finally {
    setPushButtonState("idle");
  }
}

async function togglePush() {
  const sub = await getPushSubscription();
  if (sub) {
    await unsubscribeFromPush();
  } else {
    await subscribeToPush();
  }
}

if (pushToggleBtn) {
  pushToggleBtn.addEventListener("click", togglePush);
}

// ---------- Header burger menu ----------

const headerMenuBtn = document.getElementById("header-menu-btn");
const headerMenu = document.getElementById("header-menu");
if (headerMenuBtn && headerMenu) {
  headerMenuBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    const isOpen = headerMenu.classList.contains("open");
    document.querySelectorAll(".btn-menu.open").forEach((m) => m.classList.remove("open"));
    if (!isOpen) {
      // Positioned by CSS against .btn-menu-wrapper, like the task menus.
      headerMenu.classList.add("open");
    }
    headerMenuBtn.setAttribute("aria-expanded", String(!isOpen));
  });
  // Closing on entry click is handled by the document-level listener, which
  // knows which entries are in-place toggles (MENU_KEEPS_OPEN).
}

// ---------- Share target: pending file handoff from service worker ----------

async function applyPendingSharedFileIfAny() {
  const params = new URLSearchParams(window.location.search);
  if (params.get("share_pending") !== "file") return;
  // Drop the marker immediately so a reload doesn't retry.
  const clean = window.location.pathname + window.location.hash;
  window.history.replaceState({}, "", clean);
  try {
    const resp = await fetch("/_share_inbox");
    if (!resp.ok) return;
    const filenameHeader = resp.headers.get("X-Share-Filename") || "";
    const filename = filenameHeader ? decodeURIComponent(filenameHeader) : "shared";
    const blob = await resp.blob();
    const file = new File([blob], filename, { type: blob.type || "application/octet-stream" });
    const fileInput = document.getElementById("file-input");
    const fileRadio = document.getElementById("source-type-file");
    if (fileRadio && !fileRadio.checked) {
      fileRadio.checked = true;
      syncSourceType();
    }
    // Go through addStagedFiles, not fileInput.files. Since multi-file upload
    // landed, `stagedFiles` is the source of truth and the visible list is
    // built from it — writing the hidden input straight put the file where
    // nothing reads it, so the form switched to File mode with an empty list,
    // which is exactly how the Android share looked: accepted, then nothing.
    addStagedFiles([file]);
    if (fileInput) fileInput.focus();
  } catch (err) {
    console.warn("shared file handoff failed", err);
  }
}

// ---------- Notification click from SW ----------

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.addEventListener("message", (event) => {
    const msg = event.data || {};
    if (msg.type === "notification_click" && msg.task_id) {
      const row = document.querySelector(`[data-task-id="${msg.task_id}"]`);
      if (row) {
        row.scrollIntoView({ behavior: "smooth", block: "center" });
        row.classList.add("flash");
        setTimeout(() => row.classList.remove("flash"), 2000);
      }
    }
  });
}

function extractUrlFromSharePayload() {
  // Android share sheets (especially YouTube) often deliver the URL inside
  // `text` rather than `url`. Scan all forwarded fields and pick the first
  // http(s) URL we find.
  const params = new URLSearchParams(window.location.search);
  const candidates = [
    params.get("share_url"),
    params.get("share_text"),
    params.get("share_title"),
  ].filter((v) => typeof v === "string" && v.length > 0);
  for (const candidate of candidates) {
    const match = candidate.match(/https?:\/\/\S+/);
    if (match) return match[0];
  }
  return null;
}

function applySharedUrlIfAny() {
  const shared = extractUrlFromSharePayload();
  if (!shared) return;
  const urlInput = document.getElementById("url");
  const urlRadio = document.getElementById("source-type-url");
  if (urlRadio && !urlRadio.checked) {
    urlRadio.checked = true;
    syncSourceType();
  }
  if (urlInput) {
    urlInput.value = shared;
    urlInput.focus();
  }
  // Clean the query string so reloads don't keep re-applying it.
  const clean = window.location.pathname + window.location.hash;
  window.history.replaceState({}, "", clean);
}

async function bootstrap() {
  await ensureI18nLoaded();
  applyI18nToPage();
  syncLocaleControl();
  renderFilterTypeSegments();
  setVersionLabel(BUILD_VERSION);
  syncSummaryToggle();
  syncSourceType();
  applySharedUrlIfAny();
  await applyPendingSharedFileIfAny();
  // Restore BEFORE the first task fetch, so the initial request already
  // carries the filters a reload is expected to preserve. Restoring after
  // refreshAll() would load an unfiltered list and then contradict it.
  restoreFilters();
  // Loads prompts, delivery and presets too — they are per-user, so they live
  // in refreshAll() rather than here (it also runs on every user switch).
  await refreshAll();
  // Infinite scroll: observe the sentinel once at bootstrap (refreshAll()
  // re-runs on user switches, so wiring here avoids duplicate observers).
  // Both lists page the same way, and each sentinel must only speak for its own
  // view: a hidden view's sentinel has a zero-size box, and letting it fire
  // would load pages nobody is looking at — or, worse, interleave with the
  // visible list's own paging.
  function sentinelIsVisible(el) {
    // offsetParent is null for anything inside a `hidden` container.
    return Boolean(el && el.offsetParent !== null);
  }

  const taskSentinelObserver = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting && sentinelIsVisible(e.target))) {
      void loadNextPage();
    }
  }, { rootMargin: "200px" });
  const _sentinelEl = document.getElementById("task-sentinel");
  if (_sentinelEl) taskSentinelObserver.observe(_sentinelEl);

  const librarySentinelObserver = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting && sentinelIsVisible(e.target))) {
      void loadLibraryPage();
    }
  }, { rootMargin: "200px" });
  const _librarySentinel = document.getElementById("library-sentinel");
  if (_librarySentinel) librarySentinelObserver.observe(_librarySentinel);
  document.getElementById("library-load-more")
    ?.addEventListener("click", () => void loadLibraryPage());
  // Same call the observer makes; loadNextPage() already guards against
  // re-entry and against there being no next page.
  document.getElementById("task-load-more")
    ?.addEventListener("click", () => void loadNextPage());
  await loadPushConfig();
  await loadProgressWeights();
  await loadUploadConfig();
}

// ---------------------------------------------------------------------------
// Delivery: connections (credentials) and destinations (targets) — vts-j2kh
//
// The browser cannot import adapters, so /api/delivery-adapters serves each
// adapter's JSON Schema plus the names of the fields that form its CONNECTION.
// Forms are generated from that: connection fields go on the credential,
// everything else on the target. The core never assumes what a connection is
// (vts-929) and neither does this UI.
// ---------------------------------------------------------------------------

const deliveryDialog = document.getElementById("delivery-dialog");
const deliverySelect = document.getElementById("delivery-select");
const deliverySelectField = document.getElementById("delivery-select-field");

// Same as the prompt multiselect: the checkbox `change` bubbles out of the
// popover. Without this the delivery set could be edited without the preset
// ever being marked dirty, and the edit was dropped on save.
// Registered HERE, not beside the other recomputePresetDirty listeners ~4000
// lines up: `deliverySelect` is a const declared on the line above, so touching
// it earlier is a temporal-dead-zone error that kills the whole bootstrap.
deliverySelect?.addEventListener("change", recomputePresetDirty);
const presetDeliverySelect = document.getElementById("preset-edit-delivery");
const presetDeliveryField = document.getElementById("preset-delivery-field");

/** Destinations known right now.
 *
 * Bootstrap calls loadPresets() -> applyPresetOptions() before delivery data
 * has been fetched, so every reader must tolerate "not loaded yet" rather
 * than assume an array is already in place.
 */
function deliveryTargetsList() {
  return Array.isArray(deliveryState.targets) ? deliveryState.targets : [];
}

function deliveryAdapter(name) {
  return deliveryState.adapters.find((a) => a.name === name) || null;
}

/** Schema properties split into connection fields and per-destination ones. */
function splitSchemaFields(adapter, { connection }) {
  if (!adapter) return [];
  const schema = adapter.config_schema || {};
  const props = schema.properties || {};
  const required = new Set(schema.required || []);
  const isConnection = new Set(adapter.connection_fields || []);
  const secrets = new Set(adapter.secret_keys || []);

  const out = [];
  for (const [name, spec] of Object.entries(props)) {
    if (isConnection.has(name) !== connection) continue;
    out.push({
      name,
      spec: spec || {},
      required: required.has(name),
      secret: secrets.has(name),
    });
  }
  // Secret keys are declared separately from config_schema, so an adapter may
  // list a secret that has no schema entry (Outline's api_token does exactly
  // this). Without these the credential form would have no password field.
  if (connection) {
    for (const key of secrets) {
      if (!isConnection.has(key)) continue;
      if (out.some((f) => f.name === key)) continue;
      out.push({ name: key, spec: { type: "string" }, required: false, secret: true });
    }
  }
  return out;
}

/** Human label for a config field, in the user's language where possible.
 *
 * Order matters, and so does why:
 *   1. an i18n key for a well-known field name — the ONLY multilingual
 *      option, because the locale lives in the browser and the server never
 *      sees it, so a plugin's schema string can only ever be one language;
 *   2. the schema's own `title`, which lets a plugin name a field we do not
 *      know about (in whatever language it chose);
 *   3. the raw key, so a field is never unlabelled.
 */
function deliveryFieldLabel(field) {
  const key = `delivery.field.${field.name}`;
  const translated = t(key);
  if (translated !== key) return translated;
  return (field.spec || {}).title || field.name;
}

/** Build one input for a schema property. Returns the element to read from. */
function buildSchemaInput(field, value) {
  const spec = field.spec || {};
  let input;
  if (Array.isArray(field.options)) {
    // Values enumerated by the adapter: {value, label} pairs, so the name is
    // shown while the stable id is stored (vts-6o37). The enum branch below
    // cannot express this — there value and label are the same string.
    input = document.createElement("select");
    for (const option of field.options) {
      const el = document.createElement("option");
      el.value = option.value;
      el.textContent = option.label;
      input.appendChild(el);
    }
    if (value !== undefined && value !== null) input.value = String(value);
  } else if (Array.isArray(spec.enum)) {
    input = document.createElement("select");
    // A non-required enum needs an empty choice, else the first option is
    // silently submitted for a field the user never touched.
    if (!field.required) {
      const blank = document.createElement("option");
      blank.value = "";
      blank.textContent = "—";
      input.appendChild(blank);
    }
    for (const option of spec.enum) {
      const el = document.createElement("option");
      el.value = String(option);
      el.textContent = String(option);
      input.appendChild(el);
    }
    if (value !== undefined && value !== null) input.value = String(value);
  } else if (spec.type === "boolean") {
    input = document.createElement("input");
    input.type = "checkbox";
    input.checked = Boolean(value);
  } else if (spec.type === "integer" || spec.type === "number") {
    input = document.createElement("input");
    input.type = "number";
    if (spec.type === "integer") input.step = "1";
    if (value !== undefined && value !== null) input.value = String(value);
  } else if (spec.type === "object" || spec.type === "array") {
    // No guessing at a widget for a composite type: an editor that cannot
    // represent the value would silently drop part of it. Show the JSON.
    input = document.createElement("textarea");
    input.rows = 3;
    input.dataset.json = "1";
    if (value !== undefined) input.value = JSON.stringify(value, null, 2);
  } else {
    input = document.createElement("input");
    input.type = field.secret ? "password" : "text";
    if (value !== undefined && value !== null) input.value = String(value);
  }
  input.dataset.field = field.name;
  if (field.secret) input.dataset.secret = "1";
  if (field.required) input.required = true;
  if (spec.description) input.title = spec.description;
  return input;
}

/** Ask the adapter to enumerate a field's values, via the core.
 *
 * Returns null when the external system could not be reached. There is
 * deliberately NO free-text fallback (Victor, 2026-08-05) — the caller shows
 * an explicit message instead, because a picker that quietly becomes a text
 * box hides why it did, and an empty list is indistinguishable from "there
 * are none".
 */
async function fetchFieldOptions(credentialId, field) {
  if (!credentialId) return null;
  try {
    const body = await api(
      `/api/delivery-credentials/${credentialId}/options/${encodeURIComponent(field)}`
    );
    return Array.isArray(body?.options) ? body.options : [];
  } catch (err) {
    return { error: deliveryErrorText(err, "delivery.options.unavailable") };
  }
}

function renderSchemaFields(container, adapter, { connection, values, secretsSet, options }) {
  if (!container) return;
  container.innerHTML = "";
  const fields = splitSchemaFields(adapter, { connection });
  for (const field of fields) {
    // Adapter-enumerated values, when the core managed to fetch them.
    if (options && Array.isArray(options[field.name])) field.options = options[field.name];
    const row = document.createElement("label");
    row.className = "delivery-field";

    const label = document.createElement("span");
    label.className = "delivery-field-label";
    label.textContent = deliveryFieldLabel(field) + (field.required ? " *" : "");

    const input = buildSchemaInput(field, (values || {})[field.name]);
    // The check button rides alongside the endpoint field rather than sitting
    // in the form actions: it tests THAT value, and putting it there keeps it
    // out of the primary/secondary button row where its colour states would
    // clash with the submit button (vts-6o37 followup).
    const attachCheck = connection && field.name === (adapter?.connection_fields || [])[0];
    if (field.secret) {
      // Values of stored secrets are never served; only whether one is set.
      const isSet = Boolean((secretsSet || {})[field.name]?.set);
      input.placeholder = isSet
        ? t("delivery.secret.set")
        : t("delivery.secret.unset");
    }
    if (attachCheck) {
      const wrap = document.createElement("span");
      wrap.className = "delivery-field-with-check";
      wrap.append(input, buildDeliveryCheckButton());
      row.append(label, wrap);
    } else {
      row.append(label, input);
    }
    container.appendChild(row);
  }
}

/** Read a generated form back into a config object (+ secrets separately). */
function readSchemaFields(container) {
  const config = {};
  const secrets = {};
  if (!container) return { config, secrets };
  container.querySelectorAll("[data-field]").forEach((input) => {
    const name = input.dataset.field;
    let value;
    if (input.type === "checkbox") {
      value = input.checked;
    } else if (input.dataset.json === "1") {
      const raw = (input.value || "").trim();
      if (!raw) return;
      try {
        value = JSON.parse(raw);
      } catch {
        // Leave it out rather than send something the adapter cannot read;
        // the server validates against the schema and will say what is wrong.
        return;
      }
    } else if (input.type === "number") {
      const raw = (input.value || "").trim();
      if (raw === "") return;
      value = Number(raw);
    } else {
      const raw = input.value || "";
      // An untouched password field means "keep what is stored", not "clear".
      if (raw === "") return;
      value = raw;
    }
    if (input.dataset.secret === "1") {
      secrets[name] = value;
    } else {
      config[name] = value;
    }
  });
  return { config, secrets };
}

async function loadDeliveryAdapters() {
  try {
    const body = await api("/api/delivery-adapters");
    deliveryState.adapters = body.adapters || [];
    deliveryState.incompatible = body.incompatible || {};
    // Offered by the core, not by any adapter (vts-6fya) — includes this
    // user's own prompts, so it cannot come from a plugin's static schema.
    deliveryState.variants = Array.isArray(body.variants) ? body.variants : [];
  } catch (err) {
    console.error("Failed to load delivery adapters", err);
    deliveryState.adapters = [];
    deliveryState.incompatible = {};
    // Cleared with the rest, and for a stronger reason: `variants` is PERSONAL
    // (it lists this user's prompts), and refreshAll() is the user-switch path.
    // Keeping it on failure showed the previous account's prompt names, and let
    // one be picked and saved into a destination (vts-n7fm).
    deliveryState.variants = [];
  }
}

async function loadDeliveryEntities() {
  try {
    const [credentials, targets] = await Promise.all([
      api("/api/delivery-credentials"),
      api("/api/delivery-targets"),
    ]);
    // Array.isArray, not `|| []`: api() returns a STRING for a non-JSON
    // response, and a string is truthy — it would survive the fallback and
    // then blow up in `for...of` / `.some()` at the call sites.
    deliveryState.credentials = Array.isArray(credentials) ? credentials : [];
    deliveryState.targets = Array.isArray(targets) ? targets : [];
  } catch (err) {
    console.error("Failed to load delivery settings", err);
    deliveryState.credentials = [];
    deliveryState.targets = [];
  }
}

// The connection / destination currently open in the editor. Every action
// (save, delete) reads this rather than closing over a row, so it can never act
// on something the user is not looking at. Same shape as the prompts and
// presets managers (redesign v2); the per-row edit/delete icon buttons are gone.
let deliveryEditingCredential = null;
let deliveryEditingTarget = null;

// Shared builder for a selectable list row: name on top, a muted detail line
// under it, and an optional warning. No actions — those belong to the editor.
function deliveryListRow({ name, meta, warning, active, onPick }) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = "mgr-item";
  if (active) row.classList.add("active");

  const body = document.createElement("span");
  body.className = "mgr-item-body";

  const nameEl = document.createElement("span");
  nameEl.className = "mgr-item-name";
  nameEl.textContent = name;
  body.appendChild(nameEl);

  if (meta) {
    const sub = document.createElement("span");
    sub.className = "mgr-item-sub";
    sub.textContent = meta;
    body.appendChild(sub);
  }
  if (warning) {
    const warn = document.createElement("span");
    warn.className = "delivery-unavailable";
    warn.textContent = warning;
    body.appendChild(warn);
  }

  row.appendChild(body);
  row.addEventListener("click", onPick);
  return row;
}

function renderDeliveryCredentials() {
  const list = document.getElementById("delivery-credentials-list");
  if (!list) return;
  list.innerHTML = "";
  for (const cred of deliveryState.credentials) {
    list.appendChild(deliveryListRow({
      name: cred.name,
      meta: `${cred.adapter} · ${t("delivery.used_by", { count: cred.used_by || 0 })}`,
      warning: cred.adapter_available ? "" : t("delivery.adapter_missing"),
      active: !!deliveryEditingCredential && deliveryEditingCredential.id === cred.id,
      onPick: () => editDeliveryCredential(cred),
    }));
  }
}

function renderDeliveryTargets() {
  const list = document.getElementById("delivery-targets-list");
  if (!list) return;
  list.innerHTML = "";
  for (const target of deliveryTargetsList()) {
    const cred = deliveryState.credentials.find((c) => c.id === target.credential_id);
    list.appendChild(deliveryListRow({
      name: target.name,
      meta: `${target.adapter} · ${cred ? cred.name : "—"}`,
      warning: target.adapter_available ? "" : t("delivery.adapter_missing"),
      active: !!deliveryEditingTarget && deliveryEditingTarget.id === target.id,
      onPick: () => editDeliveryTarget(target),
    }));
  }
}

function fillAdapterSelect() {
  const select = document.getElementById("delivery-credential-adapter");
  if (!select) return;
  const previous = select.value;
  select.innerHTML = "";
  for (const adapter of deliveryState.adapters) {
    const option = document.createElement("option");
    option.value = adapter.name;
    option.textContent = adapter.name;
    select.appendChild(option);
  }
  if (previous && deliveryAdapter(previous)) select.value = previous;
}

/** Connections offered for a target, filtered to the target's adapter: an
 *  Outline token cannot authenticate an S3 destination, and the server
 *  rejects the mismatch anyway. */
function fillCredentialSelect(adapterName, selectedId) {
  const select = document.getElementById("delivery-target-credential");
  if (!select) return;
  select.innerHTML = "";
  const usable = deliveryState.credentials.filter(
    (c) => !adapterName || c.adapter === adapterName
  );
  for (const cred of usable) {
    const option = document.createElement("option");
    option.value = cred.id;
    option.textContent = cred.name + " (" + cred.adapter + ")";
    select.appendChild(option);
  }
  if (selectedId) select.value = selectedId;
}

function resetDeliveryCredentialForm() {
  deliveryEditingCredential = null;
  document.getElementById("delivery-credential-delete")?.classList.add("hidden");
  document.getElementById("delivery-credential-edit-id").value = "";
  document.getElementById("delivery-credential-name").value = "";
  document.getElementById("delivery-credential-submit").textContent =
    t("delivery.credentials.create");
  document.getElementById("delivery-credential-cancel").classList.add("hidden");
  resetDeliveryCheck();
  const adapterName = document.getElementById("delivery-credential-adapter")?.value;
  renderSchemaFields(
    document.getElementById("delivery-credential-fields"),
    deliveryAdapter(adapterName),
    { connection: true, values: {}, secretsSet: {} },
  );
}

/** Fill the target form's variant picker from the core-supplied list. */
function fillVariantSelect(selected) {
  const select = document.getElementById("delivery-target-variant");
  if (!select) return;
  select.innerHTML = "";
  for (const variant of deliveryState.variants || []) {
    const option = document.createElement("option");
    option.value = variant.value;
    option.textContent = variant.label.startsWith("delivery.variant.")
      ? t(variant.label)
      : variant.label;
    select.appendChild(option);
  }
  // "summary" is the core's own fallback when a target names no variant
  // (see vts/delivery/queue.py), so the form opens on the same choice the
  // backend would have made.
  select.value = selected || "summary";
}

/** Render the target form, turning enumerable fields into pickers.
 *
 * Async because the values live in the external system. When it cannot be
 * reached the field is still rendered (as text) but an explicit message says
 * so — no silent degradation.
 */
async function renderTargetFields(adapter, credentialId, values) {
  const container = document.getElementById("delivery-target-fields");
  const notice = document.getElementById("delivery-target-notice");
  if (notice) {
    notice.hidden = true;
    notice.textContent = "";
  }
  renderSchemaFields(container, adapter, {
    connection: false, values: values || {}, secretsSet: {},
  });
  if (!adapter || !credentialId) return;

  const enumerable = (adapter.option_fields || []);
  if (!enumerable.length) return;

  const problems = [];
  const resolved = {};
  for (const field of enumerable) {
    const result = await fetchFieldOptions(credentialId, field);
    if (result && result.error) {
      problems.push(`${field}: ${result.error}`);
    } else if (Array.isArray(result)) {
      resolved[field] = result;
    }
  }
  if (Object.keys(resolved).length) {
    renderSchemaFields(container, adapter, {
      connection: false, values: values || {}, secretsSet: {}, options: resolved,
    });
  }
  if (problems.length && notice) {
    notice.textContent = problems.join("; ");
    notice.hidden = false;
  }
}

function resetDeliveryTargetForm() {
  deliveryEditingTarget = null;
  document.getElementById("delivery-target-delete")?.classList.add("hidden");
  document.getElementById("delivery-target-edit-id").value = "";
  document.getElementById("delivery-target-name").value = "";
  document.getElementById("delivery-target-submit").textContent =
    t("delivery.targets.create");
  document.getElementById("delivery-target-cancel").classList.add("hidden");
  const cred = deliveryState.credentials[0];
  fillVariantSelect("summary");
  fillCredentialSelect(cred ? cred.adapter : null, cred ? cred.id : null);
  void renderTargetFields(
    deliveryAdapter(cred ? cred.adapter : null), cred ? cred.id : null, {},
  );
}

function editDeliveryCredential(cred) {
  deliveryEditingCredential = cred;
  document.getElementById("delivery-credential-delete")?.classList.remove("hidden");
  document.getElementById("delivery-credential-edit-id").value = cred.id;
  document.getElementById("delivery-credential-name").value = cred.name;
  const adapterSelect = document.getElementById("delivery-credential-adapter");
  if (adapterSelect) adapterSelect.value = cred.adapter;
  document.getElementById("delivery-credential-submit").textContent =
    t("delivery.form.save");
  document.getElementById("delivery-credential-cancel").classList.remove("hidden");
  resetDeliveryCheck();
  renderSchemaFields(
    document.getElementById("delivery-credential-fields"),
    deliveryAdapter(cred.adapter),
    { connection: true, values: cred.config || {}, secretsSet: cred.secrets || {} },
  );
  // Re-render so the picked row shows as active — the list is the only thing
  // that says which connection the editor is showing.
  renderDeliveryCredentials();
}

function editDeliveryTarget(target) {
  deliveryEditingTarget = target;
  document.getElementById("delivery-target-delete")?.classList.remove("hidden");
  document.getElementById("delivery-target-edit-id").value = target.id;
  document.getElementById("delivery-target-name").value = target.name;
  fillVariantSelect((target.config || {}).default_variant);
  fillCredentialSelect(target.adapter, target.credential_id);
  document.getElementById("delivery-target-submit").textContent =
    t("delivery.form.save");
  document.getElementById("delivery-target-cancel").classList.remove("hidden");
  void renderTargetFields(
    deliveryAdapter(target.adapter), target.credential_id, target.config || {},
  );
  renderDeliveryTargets();
}

/** Pull the server's message out of an api() error.
 *
 * api() throws Error("<status>: <body>") where body is the JSON error
 * envelope, so the useful part (e.g. "Credential is used by 2 delivery
 * target(s)") needs digging out. Falls back to a generic message. */
function deliveryErrorText(err, fallbackKey) {
  const raw = String(err?.message || "");
  const jsonStart = raw.indexOf("{");
  if (jsonStart >= 0) {
    try {
      const parsed = JSON.parse(raw.slice(jsonStart));
      if (parsed && parsed.detail) return String(parsed.detail);
    } catch {
      // fall through to the generic message
    }
  }
  return t(fallbackKey);
}

async function deleteDeliveryCredential(cred) {
  if (!window.confirm(t("delivery.credentials.confirm_delete", { name: cred.name }))) {
    return;
  }
  try {
    await api(`/api/delivery-credentials/${cred.id}`, { method: "DELETE" });
  } catch (err) {
    // A connection still in use comes back as 409 with a count. Surface the
    // server's message rather than a generic failure: the fix is "remove
    // those destinations first", which the count tells the user.
    window.alert(deliveryErrorText(err, "delivery.credentials.delete_failed"));
    return;
  }
  resetDeliveryCredentialForm();
  await refreshDeliveryManager();
}

async function deleteDeliveryTarget(target) {
  if (!window.confirm(t("delivery.targets.confirm_delete", { name: target.name }))) {
    return;
  }
  try {
    await api(`/api/delivery-targets/${target.id}`, { method: "DELETE" });
  } catch (err) {
    window.alert(deliveryErrorText(err, "delivery.targets.delete_failed"));
    return;
  }
  resetDeliveryTargetForm();
  await refreshDeliveryManager();
}

async function refreshDeliveryManager() {
  await loadDeliveryEntities();
  renderDeliveryCredentials();
  renderDeliveryTargets();
  resetDeliveryCredentialForm();
  resetDeliveryTargetForm();
  renderDeliverySelectors();
}

// --- selectors in the new-task card and in a preset -------------------------

/** One selectable destination: a checkbox plus its own variant picker.
 *
 * The variant is PER destination, not one setting for the whole task: two
 * collections on the same Outline can legitimately receive different
 * artifacts, which is the case vts-929 exists to support.
 */
/** One selectable destination.
 *
 * No per-delivery variant picker: which artifact a destination receives is a
 * property OF THE DESTINATION, set once when the target is configured
 * (vts-6fya). Sending two different artifacts to the same place is not a use
 * case — that is what a second target is for. The delivery entry is therefore
 * just {deliver_to}; the API still accepts an explicit `variant`, the UI
 * simply no longer sets one.
 */
function buildDeliveryRow(target, selected) {
  const chosen = selected.some((d) => d.deliver_to === target.id);
  const label = document.createElement("label");
  label.className = "prompt-row delivery-row";

  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.checked = chosen;
  checkbox.dataset.targetId = target.id;
  // A destination whose plugin is not loaded cannot be submitted (the server
  // rejects it with 422), so it is shown but not selectable.
  checkbox.disabled = !target.adapter_available;

  const name = document.createElement("span");
  name.className = "prompt-name";
  name.textContent = target.name;

  // What this destination will send, so the choice is visible at the point of
  // use without being editable here.
  const variant = document.createElement("span");
  variant.className = "delivery-row-variant";
  variant.textContent = deliveryVariantLabel(
    (target.config || {}).default_variant || "summary"
  );

  label.append(checkbox, name, variant);
  if (!target.adapter_available) {
    const warn = document.createElement("span");
    warn.className = "delivery-unavailable";
    warn.textContent = t("delivery.adapter_missing");
    label.appendChild(warn);
  }
  return label;
}

/** Human name for a variant value, for display only. */
function deliveryVariantLabel(value) {
  const known = (deliveryState.variants || []).find((v) => v.value === value);
  if (known) {
    // Fixed variants carry an i18n key; a prompt carries its own name.
    return known.label.startsWith("delivery.variant.") ? t(known.label) : known.label;
  }
  return value;
}

function renderDeliveryMultiselect(container, selected) {
  if (!container) return;
  const chosen = Array.isArray(selected) ? selected : [];
  container.innerHTML = "";

  // A pill with a count pip, matching the preset control (redesign v2): the
  // destinations are a short list, so a summary line saying "2 selected" told
  // the user less than the pill plus the list itself does.
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "option-pill prompt-select-toggle delivery-pill";
  toggle.setAttribute("aria-haspopup", "true");
  toggle.setAttribute("aria-expanded", "false");
  // The sibling label is gone (the pill says it), so the explanation it carried
  // moves here. Only `data-i18n-title` — applyI18n() below turns that into the
  // styled `data-tooltip` bubble. Setting `title` here as well left a raw title
  // on a node built AFTER applyI18n had already run over the page, so nothing
  // converted it and the browser drew its own native tooltip: the third,
  // odd-looking tooltip style in the UI.
  toggle.setAttribute("data-i18n-title", "new_task.delivery_tooltip");
  toggle.innerHTML =
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7h11v10H3z"/><path d="M14 10h4l3 3v4h-7"/><circle cx="7" cy="18" r="1.8"/><circle cx="17" cy="18" r="1.8"/></svg>';

  const label = document.createElement("span");
  label.className = "pill-label";
  label.textContent = t("new_task.delivery");
  toggle.appendChild(label);

  // The count is the whole state: which destinations, in a list this short, is
  // a question the popover answers.
  const pip = document.createElement("span");
  pip.className = "count-pip hidden";
  toggle.appendChild(pip);

  // Kept for updateDeliverySummary(), which several paths call; it carries the
  // accessible summary rather than visible text now.
  const summary = document.createElement("span");
  summary.className = "prompt-select-summary sr-only";
  toggle.appendChild(summary);

  const chev = document.createElement("span");
  chev.className = "prompt-select-caret";
  chev.textContent = "▾";
  chev.setAttribute("aria-hidden", "true");
  toggle.appendChild(chev);

  const popover = document.createElement("div");
  popover.className = "prompt-select-popover popover w-sm";
  popover.hidden = true;
  const title = document.createElement("div");
  title.className = "popover-title";
  title.textContent = t("delivery.where_to_send");
  popover.appendChild(title);
  for (const target of deliveryTargetsList()) {
    popover.appendChild(buildDeliveryRow(target, chosen));
  }
  // A way out to the full settings, as in the design: picking destinations and
  // configuring them are different jobs, and the second one lives in a dialog.
  const sep = document.createElement("div");
  sep.className = "popover-sep";
  popover.appendChild(sep);
  const manage = document.createElement("button");
  manage.type = "button";
  manage.className = "menu-item delivery-manage-btn";
  manage.innerHTML =
    '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>' +
    `<span>${t("delivery.configure")}</span>`;
  manage.addEventListener("click", () => {
    setPromptPopoverOpen(container, false);
    document.getElementById("delivery-btn")?.click();
  });
  popover.appendChild(manage);

  toggle.addEventListener("click", () => togglePromptPopover(container));
  popover.addEventListener("change", () => updateDeliverySummary(container));

  container.append(toggle, popover);
  // Render this subtree's data-i18n-* attributes: it is built after the page's
  // own applyI18n pass, so without this its tooltip stays an unconverted title.
  applyI18n(container);
  updateDeliverySummary(container);
}

function updateDeliverySummary(container) {
  const summary = container?.querySelector(".prompt-select-summary");
  if (!summary) return;
  const count = container.querySelectorAll(
    '.prompt-select-popover input[type="checkbox"]:checked'
  ).length;
  container.querySelector(".prompt-select-toggle")
    ?.classList.toggle("has-selection", count > 0);
  const pip = container.querySelector(".count-pip");
  if (pip) {
    pip.textContent = String(count);
    pip.classList.toggle("hidden", count === 0);
  }
  summary.textContent = count
    ? t("delivery.selected_count", { count })
    : t("delivery.none_selected");
}

/** Read a delivery selector into the API's `delivery` list.
 *  deliver_to carries the target's ID, never its name (vts-929). */
function selectedDeliveryRefs(container) {
  if (!container) return [];
  const out = [];
  container
    .querySelectorAll('.prompt-select-popover input[type="checkbox"]:checked')
    .forEach((cb) => {
      // Just the destination: the variant belongs to the target itself
      // (vts-6fya), so nothing here overrides it.
      out.push({ deliver_to: cb.dataset.targetId });
    });
  return out;
}

/** Selectors stay hidden until at least one destination exists, so a user
 *  with no plugins never sees an empty control they cannot act on. */
function renderDeliverySelectors() {
  const has = deliveryTargetsList().length > 0;
  if (deliverySelectField) deliverySelectField.hidden = !has;
  if (presetDeliveryField) presetDeliveryField.hidden = !has;
  if (has) {
    renderDeliveryMultiselect(deliverySelect, selectedDeliveryRefs(deliverySelect));
  }
}

function renderPresetDeliverySelect(selected) {
  if (presetDeliveryField) {
    presetDeliveryField.hidden = deliveryTargetsList().length === 0;
  }
  renderDeliveryMultiselect(presetDeliverySelect, selected || []);
}

function resetDeliverySelection() {
  renderDeliveryMultiselect(deliverySelect, []);
}

// --- wiring -----------------------------------------------------------------

document.getElementById("delivery-btn")?.addEventListener("click", async () => {
  if (!deliveryDialog) return;
  await loadDeliveryAdapters();
  fillAdapterSelect();
  await refreshDeliveryManager();

  const noAdapters = document.getElementById("delivery-no-adapters");
  const sections = deliveryDialog.querySelector(".delivery-sections");
  const none = deliveryState.adapters.length === 0;
  if (noAdapters) noAdapters.hidden = !none;
  if (sections) sections.hidden = none;

  // Always open on connections: a destination cannot exist without one, so
  // that is where a first-time user has to start.
  showDeliveryTab("credentials");
  if (typeof deliveryDialog.showModal === "function") {
    deliveryDialog.showModal();
  } else {
    deliveryDialog.setAttribute("open", "");
  }
});

document.getElementById("delivery-close-btn")?.addEventListener("click", () => {
  deliveryDialog?.close();
});

/** Show one delivery tab and hide the other.
 *
 * `hidden` alone is not enough: `.delivery-section` sets `display`, which has
 * the same specificity as the browser's [hidden] default and beats it — the
 * exact trap that left the delivery selector visible with zero destinations
 * (vts-j2kh). The CSS carries a matching `[hidden] { display: none }` rule;
 * this only flips the attribute and the button state.
 */
function showDeliveryTab(name) {
  if (!deliveryDialog) return;
  deliveryDialog.querySelectorAll("[data-delivery-tab]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.deliveryTab === name);
  });
  deliveryDialog.querySelectorAll("[data-delivery-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.deliveryPanel !== name;
  });
}

deliveryDialog?.querySelectorAll("[data-delivery-tab]").forEach((btn) => {
  btn.addEventListener("click", () => showDeliveryTab(btn.dataset.deliveryTab));
});

// --- connection check (vts-6o37) ---

const ICON_CHECK_OK = '<svg viewBox="0 0 24 24" aria-hidden="true" class="check-icon-ok"><path d="m5 13 4 4L19 7" /></svg>';
const ICON_CHECK_BAD = '<svg viewBox="0 0 24 24" aria-hidden="true" class="check-icon-bad"><circle cx="12" cy="12" r="9" /><path d="M12 7v6" /><path d="M12 16h.01" /></svg>';

/** The icon-only "test connection" button that sits beside the endpoint field.
 *
 * No visible label: it lives inline next to an input, where a word of text
 * would crowd the row. The name is carried by tooltip and aria-label instead
 * — and NOT via data-i18n, because applyI18n assigns textContent and would
 * wipe the inline SVG.
 */
function buildDeliveryCheckButton() {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.id = "delivery-check-btn";
  btn.className = "icon-btn ghost check-btn";
  btn.innerHTML = ICON_CHECK_OK;
  btn.setAttribute("data-tooltip", t("delivery.check.button"));
  btn.setAttribute("aria-label", t("delivery.check.button"));
  // Only meaningful for a SAVED connection: the check runs server-side
  // against stored secrets, so an unsaved form has no id to check.
  const editId = document.getElementById("delivery-credential-edit-id")?.value || "";
  const adapterName = document.getElementById("delivery-credential-adapter")?.value;
  if (!editId || !deliveryAdapter(adapterName)?.supports_check) {
    btn.classList.add("hidden");
  }
  btn.addEventListener("click", runDeliveryCheck);
  return btn;
}

/** Put the check button back to neutral.
 *
 * Called on ANY edit to the connection form: once a field changes, the last
 * result describes settings that no longer exist, and a stale green tick is
 * worse than no tick at all.
 */
function resetDeliveryCheck() {
  const btn = document.getElementById("delivery-check-btn");
  const msg = document.getElementById("delivery-check-message");
  if (btn) {
    btn.classList.remove("check-ok", "check-bad");
    btn.innerHTML = ICON_CHECK_OK;
  }
  if (msg) {
    msg.hidden = true;
    msg.textContent = "";
    msg.classList.remove("is-error");
  }
}

function showDeliveryCheckMessage(text, { error = false } = {}) {
  const msg = document.getElementById("delivery-check-message");
  if (!msg) return;
  msg.textContent = text;
  msg.classList.toggle("is-error", error);
  msg.hidden = false;
}

/** Whether the connection form currently describes a SAVED credential.
 *
 * The check runs server-side against stored secrets, so there has to be
 * something stored: an unsaved form has no id to check. Hence the button only
 * appears while editing an existing connection.
 */
async function runDeliveryCheck() {
  const btn = document.getElementById("delivery-check-btn");
  const editId = document.getElementById("delivery-credential-edit-id")?.value;
  if (!btn || !editId) return;

  resetDeliveryCheck();
  btn.disabled = true;
  showDeliveryCheckMessage(t("delivery.check.running"));
  let body;
  try {
    body = await api(`/api/delivery-credentials/${editId}/check`, { method: "POST" });
  } catch (err) {
    btn.disabled = false;
    btn.classList.add("check-bad");
    btn.innerHTML = ICON_CHECK_BAD;
    showDeliveryCheckMessage(deliveryErrorText(err, "delivery.check.failed"), { error: true });
    return;
  }
  btn.disabled = false;

  if (body?.ok) {
    btn.classList.add("check-ok");
    showDeliveryCheckMessage(t("delivery.check.ok"));
    return;
  }
  btn.classList.add("check-bad");
  btn.innerHTML = ICON_CHECK_BAD;
  // The server sends a CODE; the wording is ours, so it can be localised.
  // An unknown code still says something useful rather than nothing.
  const known = ["unreachable", "unauthorized", "not_found",
                 "unexpected_response", "timeout"];
  const key = known.includes(body?.outcome)
    ? `delivery.check.outcome.${body.outcome}`
    : "delivery.check.failed";
  const detail = body?.detail ? ` (${body.detail})` : "";
  showDeliveryCheckMessage(t(key) + detail, { error: true });
}

// Any edit invalidates the previous result — Victor's rule, applied to both
// the success and the failure state.
document.getElementById("delivery-credential-form")
  ?.addEventListener("input", resetDeliveryCheck);
document.getElementById("delivery-credential-form")
  ?.addEventListener("change", resetDeliveryCheck);

document.getElementById("delivery-credential-cancel")?.addEventListener("click", () => {
  resetDeliveryCredentialForm();
  renderDeliveryCredentials();
});

document.getElementById("delivery-target-cancel")?.addEventListener("click", () => {
  resetDeliveryTargetForm();
  renderDeliveryTargets();
});

// The rows only select, so creating starts from an explicit empty editor.
document.getElementById("delivery-credential-new")?.addEventListener("click", () => {
  resetDeliveryCredentialForm();
  renderDeliveryCredentials();
  document.getElementById("delivery-credential-name")?.focus();
});

document.getElementById("delivery-target-new")?.addEventListener("click", () => {
  resetDeliveryTargetForm();
  renderDeliveryTargets();
  document.getElementById("delivery-target-name")?.focus();
});

// Delete acts on what is OPEN in the editor, never on a row the user is not
// looking at — the reason the per-row icon buttons went away.
document.getElementById("delivery-credential-delete")?.addEventListener("click", () => {
  if (deliveryEditingCredential) void deleteDeliveryCredential(deliveryEditingCredential);
});

document.getElementById("delivery-target-delete")?.addEventListener("click", () => {
  if (deliveryEditingTarget) void deleteDeliveryTarget(deliveryEditingTarget);
});

document.getElementById("delivery-credential-adapter")?.addEventListener("change", (event) => {
  renderSchemaFields(
    document.getElementById("delivery-credential-fields"),
    deliveryAdapter(event.target.value),
    { connection: true, values: {}, secretsSet: {} },
  );
});

document.getElementById("delivery-target-credential")?.addEventListener("change", (event) => {
  const cred = deliveryState.credentials.find((c) => c.id === event.target.value);
  void renderTargetFields(deliveryAdapter(cred?.adapter), cred?.id, {});
});

document.getElementById("delivery-credential-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const editId = document.getElementById("delivery-credential-edit-id").value;
  const name = document.getElementById("delivery-credential-name").value.trim();
  const adapterName = document.getElementById("delivery-credential-adapter").value;
  if (!name || !adapterName) return;

  const { config, secrets } = readSchemaFields(
    document.getElementById("delivery-credential-fields")
  );
  const payload = { name, config };
  // Omitting `secrets` keeps the stored ones; sending {} would be a no-op
  // anyway, but being explicit avoids ever clearing them by accident.
  if (Object.keys(secrets).length) payload.secrets = secrets;

  try {
    if (editId) {
      await api(`/api/delivery-credentials/${editId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } else {
      await api("/api/delivery-credentials", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...payload, adapter: adapterName }),
      });
    }
  } catch (err) {
    window.alert(deliveryErrorText(err, "delivery.credentials.save_failed"));
    return;
  }
  await refreshDeliveryManager();
});

document.getElementById("delivery-target-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const editId = document.getElementById("delivery-target-edit-id").value;
  const name = document.getElementById("delivery-target-name").value.trim();
  const credentialId = document.getElementById("delivery-target-credential").value;
  if (!name || !credentialId) return;
  const cred = deliveryState.credentials.find((c) => c.id === credentialId);

  const { config } = readSchemaFields(
    document.getElementById("delivery-target-fields")
  );
  // A core-owned key living in the same config blob as the adapter's own
  // settings; the server strips it before validating against the plugin
  // schema (vts-6fya).
  const variant = document.getElementById("delivery-target-variant")?.value;
  if (variant) config.default_variant = variant;
  const payload = { name, config, credential_id: credentialId };

  try {
    if (editId) {
      await api(`/api/delivery-targets/${editId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } else {
      await api("/api/delivery-targets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...payload, adapter: cred?.adapter }),
      });
    }
  } catch (err) {
    window.alert(deliveryErrorText(err, "delivery.targets.save_failed"));
    return;
  }
  await refreshDeliveryManager();
});

// ---------------------------------------------------------------------------
// Task list filters — name / date / type (vts-rhx, VOS-84b)
//
// The filters narrow the same server-side cursor query the list already pages
// over, so filtering and infinite scroll compose: changing a filter resets
// paging (via the existing epoch mechanism) and every subsequent page carries
// the same filters.
//
// Kept in sessionStorage, not localStorage: a filter should survive a page
// reload (Victor, 2026-08-04) but a fresh tab must start unfiltered, so a
// half-empty list is never a mystery left over from days ago.
// ---------------------------------------------------------------------------

function currentFilters() {
  return {
    q: (filterInputs.q?.value || "").trim(),
    source_type: filterInputs.type?.value || "",
    created_from: filterInputs.from?.value || "",
    created_to: filterInputs.to?.value || "",
    tags: tagFilterNames("tasks"),
    tag_match: tagFilters.tasks.match,
  };
}

// tag_match alone narrows nothing, so it does not count (the server agrees).
function hasActiveFilters() {
  const f = currentFilters();
  return Boolean(f.q || f.source_type || f.created_from || f.created_to || f.tags.length);
}

/** Append the active filters to a task-list query.
 *
 * A <input type="date"> yields "YYYY-MM-DD". `created_to` is pushed to the END
 * of that day, otherwise picking the same day for both bounds matches only
 * tasks created exactly at midnight — which reads as "the filter is broken".
 */
const tasksCountEl = document.getElementById("tasks-count");

/** Total matching the current filters (all tasks when none are set).
 *
 *  Cannot be derived from the rendered list: it is paginated, so counting cards
 *  would show one page's worth and creep upward as the user scrolls. The count
 *  comes from the server with the SAME filter params the list used
 *  (appendFilterParams), so the two cannot disagree.
 *
 *  `epoch` is the paging epoch at request time; a response that arrives after
 *  the filters changed again is dropped rather than shown against the new list.
 */
async function refreshTasksCount(epoch) {
  if (!tasksCountEl) return;
  try {
    const params = appendFilterParams(new URLSearchParams());
    const body = await api(`/api/tasks/count?${params.toString()}`);
    if (epoch !== undefined && epoch !== state.taskPaging.epoch) return;
    const total = Number(body && body.total);
    if (!Number.isFinite(total)) {
      tasksCountEl.classList.add("hidden");
      return;
    }
    tasksCountEl.textContent = String(total);
    tasksCountEl.classList.remove("hidden");
  } catch (err) {
    // A failed count must not look like "you have 0 tasks": hide the pip and
    // leave the list, which is the real content, speaking for itself.
    console.error("Failed to load task count", err);
    tasksCountEl.classList.add("hidden");
  }
}

function appendFilterParams(params) {
  const f = currentFilters();
  if (f.q) params.set("q", f.q);
  if (f.source_type) params.set("source_type", f.source_type);
  if (f.created_from) params.set("created_from", `${f.created_from}T00:00:00`);
  if (f.created_to) params.set("created_to", `${f.created_to}T23:59:59`);
  return appendTagParams(params, "tasks");
}

function saveFilters() {
  try {
    if (!hasActiveFilters()) {
      window.sessionStorage.removeItem(FILTERS_STORAGE_KEY);
    } else {
      window.sessionStorage.setItem(FILTERS_STORAGE_KEY, JSON.stringify(currentFilters()));
    }
  } catch {
    // Private mode / storage disabled: filtering still works, it just does
    // not survive a reload. Never break the list over this.
  }
}

function restoreFilters() {
  let saved = null;
  try {
    saved = JSON.parse(window.sessionStorage.getItem(FILTERS_STORAGE_KEY) || "null");
  } catch {
    saved = null;
  }
  if (saved && typeof saved === "object") {
    if (filterInputs.q) filterInputs.q.value = saved.q || "";
    if (filterInputs.type) filterInputs.type.value = saved.source_type || "";
    if (filterInputs.from) filterInputs.from.value = saved.created_from || "";
    if (filterInputs.to) filterInputs.to.value = saved.created_to || "";
    // Names only for now; pruneTagFilters() checks them once the tags load.
    setTagFilter(
      "tasks",
      Array.isArray(saved.tags) ? saved.tags.filter((n) => typeof n === "string") : [],
      saved.tag_match
    );
    // Same reason as the clear button: a restored filter has to show up on the
    // segmented skin, and .value assignment fires no event.
    renderFilterTypeSegments();
  }
  syncFilterChrome();
}

function syncFilterChrome() {
  const clearBtn = document.getElementById("filter-clear");
  if (clearBtn) clearBtn.classList.toggle("hidden", !hasActiveFilters());
}

/** Show "nothing matches" only when a filter is what emptied the list —
 *  a genuinely empty account is not a filtering problem. */
function updateEmptyState() {
  const empty = document.getElementById("task-empty");
  if (!empty) return;
  const noCards = !taskList.querySelector(".task");
  // Two different empties. A filter that matched nothing says so; an account
  // with no tasks at all gets told how to start — it used to see only the
  // paging footer, "no more tasks", under nothing.
  let key = "";
  if (noCards && hasActiveFilters()) key = "filters.no_matches";
  else if (noCards && state.taskPaging?.exhausted) key = "tasks.empty";
  empty.hidden = !key;
  if (key) {
    // Through data-i18n, so a locale switch re-renders the right sentence.
    empty.dataset.i18n = key;
    empty.textContent = t(key);
  }
}

/** Does this task belong in the list as currently filtered?
 *
 * SSE delivers events for EVERY task of the user, so without this a task
 * excluded by the filter would pop into a filtered list on its next update.
 * Mirrors the server's predicates; the server stays the authority for what a
 * page contains.
 */
function taskMatchesFilters(task) {
  const f = currentFilters();
  if (f.source_type) {
    const isFile = String(task.source_url || "").startsWith("file://");
    if (f.source_type === "file" && !isFile) return false;
    if (f.source_type === "url" && isFile) return false;
  }
  if (f.q) {
    const needle = f.q.toLowerCase();
    const haystack = `${task.source_title || ""} ${task.source_url || ""}`.toLowerCase();
    if (!haystack.includes(needle)) return false;
  }
  if (f.created_from && task.created_at) {
    if (new Date(task.created_at) < new Date(`${f.created_from}T00:00:00`)) return false;
  }
  if (f.created_to && task.created_at) {
    if (new Date(task.created_at) > new Date(`${f.created_to}T23:59:59`)) return false;
  }
  if (f.tags.length) {
    const have = new Set(tagList(task.tags).map((tag) => tagKey(tag.name)));
    const want = f.tags.map(tagKey);
    const hit = f.tags.length >= 2 && f.tag_match === "any"
      ? want.some((key) => have.has(key))
      : want.every((key) => have.has(key));
    if (!hit) return false;
  }
  return true;
}

let filterDebounceTimer = null;

function applyFilters() {
  saveFilters();
  syncFilterChrome();
  // loadFirstPage() bumps the epoch, which discards any page fetch already in
  // flight for the previous filter set — reusing that instead of inventing a
  // second reset path.
  void loadFirstPage();
}

function onFilterChanged({ debounce = false } = {}) {
  if (filterDebounceTimer) window.clearTimeout(filterDebounceTimer);
  if (!debounce) {
    applyFilters();
    return;
  }
  // Typing must not fire a request per keystroke.
  filterDebounceTimer = window.setTimeout(applyFilters, 300);
}

// Segmented source-type filter: a skin over the hidden #filter-type <select>.
// Buttons are built FROM the select's options, so the labels follow
// applyI18nToPage() (each option carries its own data-i18n) and a new option
// needs no change here. The select keeps being the source of truth — writing to
// it and dispatching `change` is exactly what the native control did.
const filterTypeSeg = document.getElementById("filter-type-seg");

function renderFilterTypeSegments() {
  const select = filterInputs.type;
  if (!select || !filterTypeSeg) return;
  filterTypeSeg.textContent = "";
  for (const option of Array.from(select.options)) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = option.textContent;
    btn.dataset.value = option.value;
    const active = option.value === select.value;
    btn.className = active ? "active" : "";
    btn.setAttribute("aria-pressed", String(active));
    btn.addEventListener("click", () => {
      if (select.value === option.value) return;
      select.value = option.value;
      // Programmatic .value does NOT fire change, so dispatch it: every filter
      // path (fetch, persistence, URL state) hangs off that event.
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    filterTypeSeg.appendChild(btn);
  }
}

// Keep the buttons in step whenever the select moves for any other reason:
// restore-from-storage, the clear button, or a future programmatic filter.
filterInputs.type?.addEventListener("change", renderFilterTypeSegments);

filterInputs.q?.addEventListener("input", () => onFilterChanged({ debounce: true }));
filterInputs.type?.addEventListener("change", () => onFilterChanged());
filterInputs.from?.addEventListener("change", () => onFilterChanged());
filterInputs.to?.addEventListener("change", () => onFilterChanged());

document.getElementById("filter-clear")?.addEventListener("click", () => {
  if (filterInputs.q) filterInputs.q.value = "";
  if (filterInputs.type) filterInputs.type.value = "";
  if (filterInputs.from) filterInputs.from.value = "";
  if (filterInputs.to) filterInputs.to.value = "";
  setTagFilter("tasks", [], "all");
  // Assigning .value does not fire `change`, so the segmented skin would keep
  // showing the cleared filter as active.
  renderFilterTypeSegments();
  onFilterChanged();
});

void bootstrap();
