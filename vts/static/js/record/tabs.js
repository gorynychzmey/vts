// record/tabs.js — the recording page's tab strip: transcript, clean text,
// summary, one tab per prompt result, and "About processing" (the runs and
// their log, record/runs.js; only when the recording has runs).
// ES module. It uses the classic scripts' globals (api, apiStatus,
// apiErrorText, t, selectedPromptRefs, isSystemPromptRef,
// promptTabName, promptDisplayName, aboutResolvePromptName,
// bindTabsScrollHints, updateTabsScrollHints) and the shared VtsMarkdown,
// which all exist by the time a module runs.
//
// The transcript panel is fixed markup that record/media.js renders into;
// this module only shows and hides it. The side column's sections, when they
// are tabs (a phone, or no diarization: record/side.js lists them in
// ctx.sideTabs), come last; their panel holds the section node itself. Results render as documents
// (VtsMarkdown into .record-prose); clean text stays preformatted.
// Tabs are never disabled: a result that is not there yet while the task runs
// says when it will appear.
//
// The page adds no history entries (spec: tabs, not history), so a switch
// touches neither the address nor history. The last tab opened is remembered
// per recording in localStorage, best effort.
import { readDeepLink } from "./deeplink.js";
import { taskUnfinished } from "./task-state.js";
import { renderRuns } from "./runs.js";

const STORAGE_PREFIX = "vts_record_tab:";

const LABEL_KEYS = {
  transcript: "record.tab.transcript",
  redacted: "record.tab.redacted",
  summary: "record.tab.summary",
  processing: "record.tab.processing",
};

// What a tab says while its result does not exist yet and the run the page
// follows is not finished (spec decision 19: a rerun shows only what it has
// produced so far, never the previous version's text).
const APPEARS_AFTER_KEYS = {
  redacted: "record.appears_after.redacted",
  summary: "record.appears_after.summary",
  prompt: "record.appears_after.prompt",
};

// The summary and the prompt results wait for the transcript. With it there (a
// rerun that starts later than Transcription) the result itself is under way.
// The clean text comes in parts either way, and its line says so.
function appearsAfterKey(ctx, kind) {
  if (kind !== "redacted" && ctx.recording.has_transcript) return "record.being_prepared";
  return APPEARS_AFTER_KEYS[kind];
}

function readRemembered(recordingId) {
  try {
    return localStorage.getItem(STORAGE_PREFIX + recordingId);
  } catch {
    return null;
  }
}

function remember(recordingId, name) {
  try {
    localStorage.setItem(STORAGE_PREFIX + recordingId, name);
  } catch {
    // Private mode or blocked storage: the page just opens on the transcript.
  }
}

// The summary tab exists once there is a summary, or while a task runs that
// will write one (its prompts include the vendor summary) is not finished.
// The recording's summary during a run is the run's own: a rerun that
// recomputes it starts without one. The server says which prompt result the
// summary is (summary_ref): the vendor prompt has two refs, and a summary made
// under either is this one tab (vts-6ybt).
function wantsSummary(ctx) {
  if (ctx.recording.has_summary) return true;
  if (!taskUnfinished(ctx)) return false;
  return selectedPromptRefs(ctx.task.options || {}).some((ref) => isSystemPromptRef(ref));
}

// The tabs the recording has now, in strip order:
//   {name, kind, labelKey}  a built-in tab
//   {name, kind: "prompt", ref, label}  a prompt result
//   {name, kind: "side", labelKey, node}  a side column section
function tabSpecs(ctx) {
  const rec = ctx.recording;
  const specs = [{ name: "transcript", kind: "transcript" }];
  if (rec.has_redacted || taskUnfinished(ctx)) specs.push({ name: "redacted", kind: "redacted" });
  if (wantsSummary(ctx)) specs.push({ name: "summary", kind: "summary" });
  // While the run is not finished its prompts decide the prompt tabs: the
  // results it has written, and one saying when it appears for each it has
  // not. Otherwise the recording's results do, whatever any run asked for
  // (a parked rerun's recording shows the previous version's results).
  const running = taskUnfinished(ctx);
  const runRefs = running ? selectedPromptRefs(ctx.task.options || {}) : [];
  const summaryRef = rec.has_summary ? rec.summary_ref : null;
  const isSummary = (ref) => Boolean(summaryRef) && summaryRef.source === ref.source && summaryRef.id === ref.id;
  const runNames = new Set(runRefs.map((ref) => promptTabName(ref)));
  const seen = new Set();
  const addPrompt = (source, id, name, done = false) => {
    const ref = { source, id };
    // The recording's summary is the Summary tab, not a second tab beside it.
    if (isSummary(ref)) return;
    // Another result of the vendor prompt is only one made under its other
    // ref: with a text it gets a tab that says so, without one the Summary
    // tab already stands for it. A prompt without a result yet is told apart
    // and named through the prompt list, which the page loads with the user
    // context.
    const vendor = isSystemPromptRef(ref);
    if (vendor && !(done && summaryRef)) return;
    const tabName = promptTabName(ref);
    if (seen.has(tabName) || (running && !runNames.has(tabName))) return;
    seen.add(tabName);
    const label = vendor ? t("record.tab.another_summary") : name ? promptDisplayName({ source, id, name }) : aboutResolvePromptName(source, id);
    specs.push({ name: tabName, kind: "prompt", ref, label });
  };
  for (const entry of Array.isArray(rec.prompt_results) ? rec.prompt_results : []) {
    const source = String((entry && entry.source) || "");
    const id = String((entry && entry.id) || "");
    if (source && id) {
      addPrompt(source, id, entry.name ? String(entry.name) : "", !entry.status || entry.status === "completed");
    }
  }
  for (const ref of runRefs) {
    if (ref.source && ref.id) addPrompt(String(ref.source), String(ref.id), "");
  }
  if (Array.isArray(ctx.runs) && ctx.runs.length) specs.push({ name: "processing", kind: "processing" });
  for (const spec of specs) {
    if (spec.kind !== "prompt") spec.labelKey = LABEL_KEYS[spec.kind];
  }
  for (const side of Array.isArray(ctx.sideTabs) ? ctx.sideTabs : []) {
    specs.push({ name: side.name, kind: "side", labelKey: side.labelKey, node: side.node });
  }
  return specs;
}

// The address a tab's content is read from.
function contentPath(ctx, spec) {
  const rid = encodeURIComponent(ctx.recording.id);
  if (spec.kind === "redacted") return `/api/recordings/${rid}/text/redacted`;
  if (spec.kind === "summary") return `/api/recordings/${rid}/text/summary`;
  const { source, id } = spec.ref;
  return `/api/recordings/${rid}/results/${encodeURIComponent(source)}/${encodeURIComponent(id)}`;
}

// The result tabs the strip shows now, in its order — not About processing
// (diagnostics, not a result) and no side sections — each with `textPath`, the address its
// text is read from. The transcript tab renders /entries; as text it is the
// raw transcript. record/actions.js offers these to share.
export function resultTabs(ctx) {
  const rid = encodeURIComponent(ctx.recording.id);
  return tabSpecs(ctx)
    .filter((spec) => spec.kind !== "processing" && spec.kind !== "side")
    .map((spec) => ({
      ...spec,
      textPath: spec.kind === "transcript" ? `/api/recordings/${rid}/text/raw` : contentPath(ctx, spec),
    }));
}

// Put `node` right after `prev` (first when prev is null), touching the DOM
// only when it is not there already: moving a node resets the scroll position
// of everything inside it, and the transcript panel holds the scrolled list.
function place(parent, node, prev) {
  const next = prev ? prev.nextElementSibling : parent.firstElementChild;
  if (node === next) return;
  parent.insertBefore(node, next);
}

// Mount the strip into `stripEl` and the panels into `panelsEl` (which holds
// the transcript panel already); ctx = {recording, task, ...}. Returns
//   show(name)      open a tab, as a click does (remembered); false when the
//                   recording has no such tab
//   refresh(name?, {reload})  re-read the tabs from ctx (results that
//                   appeared or went away), keep the open tab when it still
//                   exists — or open `name` — and reload the open tab's
//                   content (not with reload: false)
//   appendStreaming(name, text)  add text a running task streams to a tab
export function mountTabs(ctx, stripEl, panelsEl) {
  const transcriptPanel = panelsEl.querySelector('.record-panel[data-tab="transcript"]');
  // Its text and key are index.html's (data-i18n); only shown or hidden here.
  const transcriptNote = transcriptPanel.querySelector(".record-appears-after");
  // What the result panels were read under: the run followed and the run the
  // content came from. When either changes (a rerun starts, fails and shows
  // the previous version, is retried), the panels are emptied, so text of
  // one is not shown, or streamed onto, under the other.
  const panelsKey = () => `${(ctx.task && ctx.task.id) || ""}\u0000${ctx.recording.source_task_id || ""}`;
  let panelsRun = panelsKey();
  // name -> {spec, button, panel, loaded, generation, text}
  const tabs = new Map();
  let active = null;

  function makeButton(spec) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "tab-btn";
    button.setAttribute("role", "tab");
    button.dataset.tab = spec.name;
    button.id = `record-tab-${spec.name}`;
    button.setAttribute("aria-controls", `record-panel-${spec.name}`);
    button.addEventListener("click", () => show(spec.name));
    return button;
  }

  function makePanel(spec) {
    const panel = document.createElement("div");
    panel.className = `record-panel record-panel-${spec.kind}`;
    panel.id = `record-panel-${spec.name}`;
    panel.dataset.tab = spec.name;
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", `record-tab-${spec.name}`);
    panel.hidden = true;
    return panel;
  }

  function setLabel(tab) {
    const { spec, button } = tab;
    if (spec.labelKey) {
      // A built-in label follows a locale switch through data-i18n.
      button.setAttribute("data-i18n", spec.labelKey);
      button.textContent = t(spec.labelKey);
    } else if (button.textContent !== spec.label) {
      // A prompt's name is the user's text: never markup, never a key.
      button.textContent = spec.label;
    }
  }

  function sync() {
    const specs = tabSpecs(ctx);
    const wanted = new Set(specs.map((s) => s.name));
    for (const [name, tab] of tabs) {
      if (wanted.has(name)) continue;
      tab.button.remove();
      if (tab.panel !== transcriptPanel) tab.panel.remove();
      tabs.delete(name);
    }
    let prevButton = null;
    let prevPanel = null;
    for (const spec of specs) {
      let tab = tabs.get(spec.name);
      if (!tab) {
        const panel = spec.kind === "transcript" ? transcriptPanel : makePanel(spec);
        tab = { spec, button: makeButton(spec), panel, loaded: false, generation: 0, text: null, state: "" };
        tabs.set(spec.name, tab);
      }
      tab.spec = spec;
      // A side section is moved, not copied, into its panel.
      if (spec.kind === "side" && spec.node.parentElement !== tab.panel) tab.panel.replaceChildren(spec.node);
      setLabel(tab);
      place(stripEl, tab.button, prevButton);
      place(panelsEl, tab.panel, prevPanel);
      prevButton = tab.button;
      prevPanel = tab.panel;
    }
    // Text that is streaming in says more than "appears once …".
    const streaming = Boolean(transcriptPanel.querySelector(".record-streaming"));
    transcriptNote.hidden = !(taskUnfinished(ctx) && !ctx.recording.has_transcript) || streaming;
    bindTabsScrollHints(stripEl);
    updateTabsScrollHints(stripEl);
  }

  // The panel's content: a document, preformatted text, or one line (not
  // ready yet, or the error).
  function renderPanel(tab, kind, text) {
    let node;
    if (kind === "note") {
      node = document.createElement("p");
      node.className = "record-appears-after";
      node.setAttribute("data-i18n", text);
      node.textContent = t(text);
    } else if (kind === "error") {
      node = document.createElement("p");
      node.className = "record-panel-error";
      node.textContent = text;
    } else if (tab.spec.kind === "summary" || tab.spec.kind === "prompt") {
      node = document.createElement("div");
      node.className = "record-prose";
      VtsMarkdown.render(node, text);
    } else {
      node = document.createElement("pre");
      node.className = "record-pre";
      node.textContent = text;
    }
    tab.panel.replaceChildren(node);
  }

  async function load(tab) {
    const mine = ++tab.generation;
    const spec = tab.spec;
    let kind = "text";
    let text;
    try {
      const body = await api(contentPath(ctx, spec));
      text = typeof body === "string" ? body : String(body ?? "");
    } catch (err) {
      if (apiStatus(err) === 404 && taskUnfinished(ctx) && APPEARS_AFTER_KEYS[spec.kind]) {
        kind = "note";
        text = appearsAfterKey(ctx, spec.kind);
      } else {
        kind = "error";
        text = apiErrorText(err);
      }
    }
    // A newer load started meanwhile, or the tab went away: not ours to paint.
    if (mine !== tab.generation || tabs.get(spec.name) !== tab) return;
    // Text streamed in by the running task beats "appears after …".
    if (kind === "note" && tab.panel.querySelector(".record-streaming")) return;
    tab.loaded = kind === "text";
    tab.state = kind;
    // Unchanged content is left as it is, so a refresh keeps the reader's
    // scroll and selection.
    const key = `${kind}\u0000${text}`;
    if (key === tab.text) {
      ctx.onTabState?.();
      return;
    }
    tab.text = key;
    renderPanel(tab, kind, text);
    ctx.onTabState?.();
  }

  function activate(name) {
    active = name;
    for (const [tabName, tab] of tabs) {
      const on = tabName === name;
      tab.button.classList.toggle("active", on);
      tab.button.setAttribute("aria-selected", on ? "true" : "false");
      tab.button.tabIndex = on ? 0 : -1;
      tab.panel.hidden = !on;
    }
    ctx.onTabState?.();
    const tab = tabs.get(name);
    if (!tab || tab.loaded) return;
    // The runs are in ctx already: rendered, not read.
    if (tab.spec.kind === "processing") {
      tab.loaded = true;
      renderRuns(ctx, tab.panel);
      return;
    }
    // The transcript and the side sections render themselves.
    if (tab.spec.kind !== "transcript" && tab.spec.kind !== "side") void load(tab);
  }

  function show(name) {
    if (!tabs.has(name)) return false;
    activate(name);
    remember(ctx.recording.id, name);
    return true;
  }

  // Add a part of a result as the running task writes it (the clean text
  // arrives one window at a time). It goes after what the panel shows; the
  // next read of the tab replaces it with the whole text.
  function appendStreaming(name, text) {
    const tab = tabs.get(name);
    const part = String(text || "").trim();
    if (!tab || !part) return;
    let pre = tab.panel.querySelector(".record-streaming") || tab.panel.querySelector("pre.record-pre");
    if (!pre) {
      pre = document.createElement("pre");
      pre.className = "record-pre record-streaming";
      tab.panel.replaceChildren(pre);
    }
    pre.textContent += (pre.textContent ? "\n\n" : "") + part;
    // What is on screen is no longer what was read: the next load repaints.
    tab.text = null;
    tab.state = "";
    ctx.onTabState?.();
  }

  function refresh(name, { reload = true } = {}) {
    sync();
    // What was read before may have changed (a summary regenerated, a log
    // grown): read it again when its tab is next open, and now for the open
    // one. Not when the recording is gone: there is nothing left to read.
    if (reload) for (const tab of tabs.values()) tab.loaded = false;
    const run = panelsKey();
    if (reload && run !== panelsRun) {
      panelsRun = run;
      for (const tab of tabs.values()) {
        if (!APPEARS_AFTER_KEYS[tab.spec.kind]) continue;
        tab.panel.replaceChildren();
        tab.text = null;
        tab.state = "";
      }
    }
    const target = name && tabs.has(name) ? name : tabs.has(active) ? active : "transcript";
    activate(target);
  }

  // The WAI-ARIA tabs pattern: only the open tab is in the Tab order, so the
  // arrows (wrapping), Home and End move between tabs, and the tab they reach
  // opens (automatic activation; every panel loads lazily and cheaply).
  stripEl.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const buttons = [...stripEl.querySelectorAll(".tab-btn")];
    const at = buttons.indexOf(document.activeElement);
    if (at < 0 || !buttons.length) return;
    let to;
    if (event.key === "ArrowRight") to = (at + 1) % buttons.length;
    else if (event.key === "ArrowLeft") to = (at - 1 + buttons.length) % buttons.length;
    else if (event.key === "Home") to = 0;
    else if (event.key === "End") to = buttons.length - 1;
    else return;
    event.preventDefault();
    const button = buttons[to];
    show(button.dataset.tab);
    button.focus();
  });

  // The first tab: a deep link names a moment in the transcript, so it opens
  // there whatever was remembered; otherwise the remembered tab, if the
  // recording still has it. Neither writes the remembered tab: only a click
  // does, so following a citation does not forget the reader's choice.
  sync();
  const link = readDeepLink(window.location);
  const remembered = readRemembered(ctx.recording.id);
  const deep = link.seconds !== null || link.cue !== null;
  activate(!deep && remembered && tabs.has(remembered) ? remembered : "transcript");

  // The open tab for Copy and Save (record/tools.js): its name and kind, and
  // whether it has a result to take now. The transcript has one with the
  // recording's transcript; the other results once their text was read.
  function current() {
    const tab = tabs.get(active);
    if (!tab) return null;
    const ready = tab.spec.kind === "transcript" ? Boolean(ctx.recording.has_transcript) : tab.state === "text";
    return { name: tab.spec.name, kind: tab.spec.kind, ready };
  }

  return { show, refresh, appendStreaming, current };
}
