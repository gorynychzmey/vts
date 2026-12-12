// task-tabs.js — log polling, task card tabs, prompt-result tabs, copy and share of tab content.
// Classic script: shares the global scope with the files index.html loads before it.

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

// The share source for a card (see share.js): its ready tabs, read the way
// the tabs read them. fileBase is the task id, which the file names have
// always been built from. No pageUrl: the card dialog has no "Copy link".
function cardShareSource(taskEl, taskId) {
  return {
    key: `card:${cardRecordingId(taskEl) || taskId}`,
    options: collectShareOptions(taskEl),
    loadText: (option) => loadShareContent(taskEl, taskId, option),
    fileBase: String(taskId || ""),
  };
}

function shareFileName(fileBase, option) {
  if (option.view === "subtitles") {
    const idPart = String(fileBase || "").replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 12) || "task";
    return `subtitles-${idPart}.vtt`;
  }
  return buildTabFilename(fileBase, option.tab);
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
async function shareTabArtifact(source, option, preparedText = null) {
  // Content is normally prepared while the dialog is open. Keeping all
  // asynchronous loading before the final click means navigator.share() is
  // invoked immediately inside that click's transient user activation.
  const text = preparedText === null
    ? String((await source.loadText(option)) || "")
    : preparedText;
  if (!text) {
    return "";
  }
  const fileName = shareFileName(source.fileBase, option);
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

