// core.js — global state, constants, i18n, api() and URL helpers.
// Classic script: shares the global scope with the files index.html loads before it.

const ICON_EDIT = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.58z"/></svg>';
const ICON_DELETE = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/></svg>';
const ICON_DUPLICATE = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
// Two arrows converging into one — "merge these people into one person".
const ICON_MERGE = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><path d="M6 3v4a5 5 0 0 0 5 5h6M6 21v-4a5 5 0 0 1 5-5h6"/><path d="M14 9l3 3-3 3"/></svg>';
// Arrow leaving a box — "move this fragment somewhere else".
const ICON_MOVE = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><path d="M10 4H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5"/><path d="M14 4h6v6"/><path d="M20 4l-8 8"/></svg>';
const taskList = document.getElementById("task-list");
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
// Setters, here and in other files: a file does not assign another's variable,
// since an ES module cannot (docs/superpowers/plans/2026-12-26-es-modules.md).
function setTagsCache(tags) {
  tagsCache = tags;
}
function setTagsLoadedOk(ok) {
  tagsLoadedOk = ok;
}
const presetSelect = document.getElementById("preset-select");
const presetSaveBtn = document.getElementById("preset-save-btn");
const presetDanglingHint = document.getElementById("preset-dangling-hint");
const presetResaveBtn = document.getElementById("preset-resave-btn");
const BUILD_VERSION = String(window.__VTS_BUILD_VERSION__ || "0.0.0");
const VERSION_CHECK_INTERVAL_MS = 300000;
const QUEUE_POLL_INTERVAL_MS = 5000;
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
function setServerWeights(weights, finalFallback) {
  serverStepWeights = weights;
  serverFinalFallback = finalFallback;
}
function setUploadConfig(config) {
  uploadConfig = config;
}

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
    loading: false, exhausted: false, epoch: 0,
    // Runs the "New runs" banner announces: id -> {ts, id}, their place.
    newIds: new Map(),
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

// What a file repaints itself when the page's texts change: text composed of
// translated words, which no data-i18n attribute describes.
const i18nRepaints = [];
function onPageI18n(repaint) {
  i18nRepaints.push(repaint);
}

function applyI18nToPage() {
  document.documentElement.lang = state.locale;
  // The tab title is not a [data-i18n] node; it carries the product name, which
  // differs per locale while the rename is rolled out (de: Ohrchiv).
  document.title = t("app.name");
  applyI18n(document);
  i18nRepaints.forEach((repaint) => repaint());
}

// Show a line at the foot of the window for a few seconds (#app-toast). As
// a popover it goes to the top layer, or an open dialog would cover it;
// a browser without popovers shows it as a fixed element. A second line shown
// within the first one's time stacks under it: each goes after its own
// seconds, and the same text shown again is one line with a fresh timer. A line
// with the `key` of one still shown answers it and takes its place ("will
// apply after this step", then "was not applied").
const TOAST_MS = 6000;
const toastLines = [];

function showToast(text, { key = "" } = {}) {
  const el = document.getElementById("app-toast");
  if (!el) return;
  const layered = typeof el.showPopover === "function";
  const same = toastLines.find((line) => line.text === text || (key && line.key === key));
  if (same) {
    clearTimeout(same.timer);
    same.text = text;
    same.node.textContent = text;
  } else {
    const node = document.createElement("span");
    node.className = "app-toast-line";
    node.textContent = text;
    el.appendChild(node);
    toastLines.push({ text, node, key, timer: null });
  }
  const line = same || toastLines[toastLines.length - 1];
  line.timer = setTimeout(() => {
    toastLines.splice(toastLines.indexOf(line), 1);
    line.node.remove();
    if (toastLines.length) return;
    if (layered && el.matches(":popover-open")) el.hidePopover();
    el.hidden = true;
  }, TOAST_MS);
  // Shown again it goes above a dialog opened since.
  if (layered && el.matches(":popover-open")) el.hidePopover();
  el.hidden = false;
  if (layered) el.showPopover();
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
  return formatLocaleDate(ts);
}

// Dates and times follow the language chosen in the app, not the browser's
// locale: a German browser with the UI in English would otherwise mix
// "14.12.2026" into English text (vts-6ybt).
function formatLocaleDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString(dateLocale());
}

function formatLocaleDateTime(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString(dateLocale());
}

// The UI language, in the browser's regional variant of it when there is one
// (UI English in an en-GB browser keeps day-first dates); otherwise the bare
// language.
function dateLocale() {
  const lang = state.locale || "en";
  const variant = (navigator.languages || []).find((l) => String(l).split("-")[0].toLowerCase() === lang);
  return variant || lang;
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

// The recording id when this page is the recording page (/r/{id}), else "".
// The same shell serves both views; a record URL boots the recording page's
// module instead of the task list (start.js), and a few shared paths (user
// switch, reconnect) behave differently there.
// The server's /r/{uuid} route takes the forms its UUID parser does: hex
// digits in any case, dashed or as 32 digits, and the dashed form in braces or
// after "urn:uuid:". The id comes back in one form (lower case, dashed), the
// form the API and the canonical address use.
function recordPageId() {
  const segment = /^\/r\/([^/]+)\/?$/.exec(window.location.pathname);
  if (!segment) return "";
  let raw;
  try {
    raw = decodeURIComponent(segment[1]); // braces arrive as %7B…%7D
  } catch {
    return "";
  }
  const hex = "[0-9a-fA-F]";
  const dashed = `(${hex}{8})-(${hex}{4})-(${hex}{4})-(${hex}{4})-(${hex}{12})`;
  const match =
    new RegExp(`^(?:${dashed}|\\{${dashed}\\}|urn:uuid:${dashed})$`).exec(raw) ||
    new RegExp(`^(${hex}{8})(${hex}{4})(${hex}{4})(${hex}{4})(${hex}{12})$`).exec(raw);
  if (!match) return "";
  return match.slice(1).filter(Boolean).join("-").toLowerCase();
}

function buildPath(path) {
  const url = new URL(path, window.location.origin);
  if (state.actingAs) {
    url.searchParams.set("as_user", state.actingAs);
  }
  return url.pathname + url.search;
}

// ---- the server's clock ----
//
// A step's start is the server's time, the browser's clock may be minutes off.
// Every API answer carries the server's time in its Date header, to the second.

const CLOCK_TOLERANCE_MS = 2000;
let serverClockAheadMs = 0;

function noteServerClock(dateHeader) {
  const at = Date.parse(dateHeader || "");
  if (!Number.isFinite(at)) return;
  const ahead = at - Date.now();
  serverClockAheadMs = Math.abs(ahead) > CLOCK_TOLERANCE_MS ? ahead : 0;
}

// A server timestamp in ms as this browser's clock would have read it.
function fromServerClock(ms) {
  return ms === null ? null : ms - serverClockAheadMs;
}

// ---- the API ----

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  const response = await fetch(buildPath(path), { ...options, headers });
  noteServerClock(response.headers.get("date"));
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

