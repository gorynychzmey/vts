// task-runtime.js — version watcher, duration ticker, progress weights, task stats, a run's About block, steps.
// Classic script: shares the global scope with the files index.html loads before it.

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
  // moved into the run's About block (formatResultStats).
  return resolveFailureMessage(runtime);
}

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
  // Unchanged: left alone (the block is filled again on every re-read).
  if (el.classList.contains(value ? "is-yes" : "is-no") && el.querySelector("svg")
    && el.getAttribute("aria-label") === (value ? t("about.yes") : t("about.no"))) {
    return;
  }
  el.classList.add("about-bool");
  el.classList.toggle("is-yes", value);
  el.classList.toggle("is-no", !value);
  el.innerHTML = value ? ABOUT_ICON_YES : ABOUT_ICON_NO;
  el.setAttribute("aria-label", value ? t("about.yes") : t("about.no"));
  el.setAttribute("title", value ? t("about.yes") : t("about.no"));
}

// How long the pipeline worked on a run, in seconds, or null when nothing
// says. Work time is the sum of the steps' own durations, not the span from
// the first start: a run can sit paused or awaiting input for hours between
// steps, and that is not work (the backend's _processing_seconds_for_task
// counts the same way). In a running run, a step still running adds its
// time so far, so the figure counts on; otherwise the server's figure is used.
function runWorkSeconds(task, now = Date.now()) {
  let running = 0;
  let anyRunning = false;
  // Only a running run is working. A pause, a cancel, an archive or a
  // re-queue interrupts a step without finishing it, so its step can still
  // read "running" (the card gates its timer the same way).
  const working = String(task.status || "") === "running";
  for (const step of working ? task.steps || [] : []) {
    if (step.status !== "running" || step.finished_at) continue;
    const started = parseIsoMs(step.started_at);
    if (started === null) continue;
    anyRunning = true;
    running += Math.max(0, now - started);
  }
  const stats = parseTaskStats(task);
  if (!anyRunning && Number.isInteger(stats.processingSeconds) && stats.processingSeconds >= 0) {
    return stats.processingSeconds;
  }
  const total = computeCompletedStepMs(task) + running;
  return total > 0 || anyRunning ? Math.floor(total / 1000) : null;
}

// Fill one run's "About" block (a clone of #run-about-template, `rootEl`)
// from the task: the files it was built from, one flat table of facts, the
// results of a finished run and the steps. Every node is optional, so the
// template can drop one without breaking the rest. All text from the task is
// set as text.
function renderRunAbout(task, rootEl) {
  if (!rootEl) {
    return;
  }
  const options = task.options || {};
  const stats = parseTaskStats(task);
  const runtime = { stats, baseStatus: String(task.status || "") };
  const q = (sel) => rootEl.querySelector(sel);
  // Only a changed cell is written: renderRunAbout runs again on every
  // re-read, and rewriting an unchanged one would drop the reader's
  // selection in it (vts-4k1e).
  const setText = (sel, value) => {
    const el = q(sel);
    if (el && el.textContent !== value) el.textContent = value;
  };
  const sourceUrl = task.source_url || "";
  const isUpload = sourceUrl.startsWith("file://");

  // The files this run was built from — only for a genuine multi-file set:
  // one file is the recording itself, so listing it is noise. The order rule is shown because the user cannot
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
      const text = `${t("about.source_files")} (${t(orderKey)}): ${lines.join("; ")}`;
      if (filesEl.textContent !== text) filesEl.textContent = text;
      filesEl.classList.remove("hidden");
    } else {
      if (filesEl.textContent) filesEl.textContent = "";
      filesEl.classList.add("hidden");
    }
  }

  setText(".about-id", String(task.id || ""));
  // The same localized status word the card's chip shows, so the two never
  // disagree; statusText() falls back to the raw value for an unkeyed status.
  setText(".about-status", statusText(String(task.status || "")));

  setText(".about-source-type", sourceFiles.length > 1
    ? t("about.source_type_uploads", { count: sourceFiles.length })
    : isUpload
      ? t("about.source_type_upload")
      : t("about.source_type_link"));

  setText(".about-created", task.created_at ? new Date(task.created_at).toLocaleString() : "");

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
  setText(".about-media", mediaParts.join(" · "));
  q(".about-row-media")?.classList.toggle("hidden", mediaParts.length === 0);

  // How long WE spent on it, as opposed to how long the recording is; a
  // running run's counts on (record/runs.js ticks it).
  const work = runWorkSeconds(task);
  setText(".about-total-time", work === null ? "" : formatDuration(work));
  q(".about-row-worktime")?.classList.toggle("hidden", work === null);

  // Upper case, as the recording's own About shows a language code.
  setText(".about-language", options.language ? String(options.language).toUpperCase() : t("about.language_auto"));
  setAboutBool(q(".about-audio-only"), Boolean(options.audio_only));
  setAboutBool(q(".about-transcript"), options.transcript !== false);
  // Unlike transcript (default on), diarize defaults off — a task predating the
  // flag, or one whose options never carried it, did not diarize.
  setAboutBool(q(".about-diarize"), Boolean(options.diarize));
  setText(".about-prompts", aboutPromptNames(options).join(", ") || "—");

  // Original url: a real link for http(s), plain text otherwise. isHttpUrl
  // guards against javascript:/data: hrefs (vts-dcc). Uploads have no original
  // url at all — the filename is already the subtitle — so the row is dropped.
  const sourceUrlEl = q(".about-source-url");
  const showUrlRow = !isUpload && !!sourceUrl;
  if (sourceUrlEl) {
    if (sourceUrlEl.textContent !== sourceUrl) sourceUrlEl.textContent = sourceUrl;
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
  // `.run-about section` in styles.css.
  resultsSection?.classList.toggle("hidden", !completed);
  const tbody = q(".about-prompt-timings");
  if (completed && tbody) {
    const fmt = formatResultStats(runtime);
    setText(".about-raw-chars", fmt.raw);
    setText(".about-processed-chars", fmt.processed);
    setText(".about-summary-chars", fmt.summary);
    const rows = aboutPromptTimings(task);
    const key = JSON.stringify(rows);
    if (tbody.dataset.key !== key) {
      tbody.dataset.key = key;
      tbody.replaceChildren();
    }
    if (!tbody.children.length) rows.forEach((row) => {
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

  renderAboutSteps(task, rootEl);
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
// silently omitting it. Without a card (the recording page) the task's own
// steps are used: that page re-reads the runs on every step event.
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

function renderAboutSteps(task, rootEl) {
  const wrap = rootEl?.querySelector(".about-steps");
  const section = rootEl?.querySelector(".about-steps-section");
  if (!wrap) return;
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
  // Rows are reused and only changed cells written: the block is filled
  // again on every re-read, and the reader may have selected a row's text.
  while (wrap.children.length > steps.length) wrap.lastElementChild.remove();
  const put = (el, text) => {
    if (el.textContent !== text) el.textContent = text;
  };

  steps.forEach((step, i) => {
    let row = wrap.children[i];
    if (!row) {
      row = document.createElement("div");
      for (const cls of ["about-step-dot", "about-step-name", "about-step-state", "about-step-time mono"]) {
        const cell = document.createElement("span");
        cell.className = cls;
        row.appendChild(cell);
      }
      wrap.appendChild(row);
    }
    const status = String(step.status || "");
    // Same status vocabulary as the task card's dot, so the colours mean the
    // same thing in both places.
    const cls = `about-step-row status-${status || "pending"}`;
    if (row.className !== cls) row.className = cls;
    put(row.querySelector(".about-step-name"), `${i + 1}. ${stepText(step.name)}`);
    put(row.querySelector(".about-step-state"), status ? statusText(status) : t("about.step_pending"));
    // Only a step that actually ran has a duration; a pending one would render
    // a misleading 0:00.
    const startedMs = parseIsoMs(step.started_at);
    const finishedMs = parseIsoMs(step.finished_at);
    put(
      row.querySelector(".about-step-time"),
      startedMs && finishedMs && finishedMs >= startedMs
        ? formatDuration(Math.round((finishedMs - startedMs) / 1000))
        : "",
    );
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

