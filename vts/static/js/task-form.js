// task-form.js — prompt picker, presets applied to the new-task form, preset pill.
// Classic script: shares the global scope with the files index.html loads before it.

let promptsCache = [];
// Whether promptsCache is this user's list. A failed first read leaves the
// picker empty, which must not be taken for "no prompts chosen" (vts-kmkv).
let promptsLoadedOk = false;
// Whether reading it has failed; says nothing once it has been read.
let promptsReadFailed = false;
function setPromptsCache(prompts) {
  promptsCache = prompts;
}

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
  // UI said "Summary" in the prompt picker and the managers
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

/** Place the open picker: below its pill when it fits there, above when only
 * that fits, and otherwise on the roomier side, cut to the room there: the
 * picker scrolls inside, so no row is ever out of reach.
 *
 * The room is the window's. A dialog that scrolls would clip an absolutely
 * placed picker, or grow and push the form around; there the picker is fixed
 * to the window instead, and follows its pill when the dialog scrolls (see the
 * listeners below).
 */
const PICKER_GAP = 6;
const PICKER_GUTTER = 8;
// Under this on both sides of the pill, the dialog's footer is not spared.
const PICKER_MIN = 120;

function placePromptPopover(toggle, popover) {
  popover.classList.remove("drop-up");
  for (const side of ["position", "top", "bottom", "left", "minWidth", "maxHeight"]) popover.style[side] = "";
  const dialog = toggle.closest("dialog");
  const clipped = Boolean(dialog) && getComputedStyle(dialog).overflowY !== "visible";
  const pill = toggle.getBoundingClientRect();
  if (clipped) {
    popover.style.position = "fixed";
    popover.style.left = `${pill.left}px`;
    // A percentage of a fixed box is of the window's width, not the pill's.
    if (getComputedStyle(popover).minWidth.endsWith("%")) popover.style.minWidth = `${pill.width}px`;
  }
  const needed = popover.getBoundingClientRect().height;
  const above = pill.top - PICKER_GAP - PICKER_GUTTER;
  let below = window.innerHeight - PICKER_GUTTER - (pill.bottom + PICKER_GAP);
  // The reprocess dialog's "Start from" and "Start" stay uncovered: below the
  // pill, the room ends where that footer begins (vts-em3p).
  const footer = dialog?.querySelector(".reprocess-footer")?.getBoundingClientRect();
  if (footer && footer.height && footer.top >= pill.bottom) {
    const spared = Math.min(below, footer.top - pill.bottom - 2 * PICKER_GAP);
    if (Math.max(spared, above) >= PICKER_MIN) below = spared;
  }
  const up = needed > below && above > below;
  const room = Math.max(up ? above : below, 0);
  // No style hangs on it: tests read the direction from it.
  popover.classList.toggle("drop-up", up);
  if (needed > room) popover.style.maxHeight = `${room}px`;
  const offset = up ? window.innerHeight - pill.top : pill.bottom;
  popover.style[up ? "top" : "bottom"] = "auto";
  popover.style[up ? "bottom" : "top"] = clipped ? `${offset + PICKER_GAP}px` : `calc(100% + ${PICKER_GAP}px)`;
  // Horizontally the picker hangs from the pill's left edge. A pill far to
  // the right (German labels widen the row) or a narrow phone pushed it past
  // the viewport, cutting names off and scrolling the page sideways: slide it
  // left just enough to keep an 8px gutter.
  const box = popover.getBoundingClientRect();
  let overflow = box.right - (document.documentElement.clientWidth - PICKER_GUTTER);
  // A list that reaches up to the reprocess dialog's close button passes
  // beside it, never over it (vts-em3p).
  const close = dialog?.querySelector("#reprocess-close-btn")?.getBoundingClientRect();
  if (close && box.top < close.bottom && box.bottom > close.top && box.left < close.right) {
    overflow = Math.max(overflow, box.right - (close.left - PICKER_GAP));
  }
  const shift = Math.min(overflow, box.left - PICKER_GUTTER);
  if (shift > 0) popover.style.left = clipped ? `${pill.left - shift}px` : `${-shift}px`;
}

// A picker fixed to the window follows its pill: a dialog scrolled under it,
// or a window resized. Its own scrolling moves nothing.
function followPickerPills(event) {
  document.querySelectorAll(".prompt-select.open").forEach((container) => {
    const popover = container.querySelector(".prompt-select-popover");
    if (!popover || popover.style.position !== "fixed") return;
    if (event.target instanceof Node && popover.contains(event.target)) return;
    const at = popover.scrollTop;
    placePromptPopover(container.querySelector(".prompt-select-toggle"), popover);
    popover.scrollTop = at;
  });
}
document.addEventListener("scroll", followPickerPills, true);
window.addEventListener("resize", followPickerPills);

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
// {source,id} appears in `selectedRefs`. Used by the create-form selector and
// the preset editor.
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
  // scrollable list — no toggle, no popover, no summary (used by the preset
  // editor, where there is plenty of vertical room).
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

// The vendor prompt under its fixed name: restoring it gives the row a new id.
function promptsByFixedName(refs) {
  return (refs || []).map((ref) => (isSystemPromptRef(ref) ? { source: "system", id: "summary" } : ref));
}

// What the preset put in the form, as far as it still exists: a prompt or a
// destination deleted since is no change made by hand (vts-2seh). Lists that
// could not be read say nothing about that.
function dropDeletedFromApplied(applied) {
  if (!applied) return applied;
  const kept = { ...applied };
  if (promptsLoadedOk) {
    kept.prompts = promptsCache
      .filter((p) => (applied.prompts || []).some((ref) => promptMatchesRef(p, ref)))
      .map((p) => ({ source: p.source, id: p.id }));
  }
  if (deliveryState.targetsKnown) {
    kept.delivery = (applied.delivery || []).filter((d) =>
      deliveryTargetsList().some((target) => target.id === d.deliver_to)
    );
  }
  return kept;
}

function renderPromptSelect(prompts) {
  if (!promptSelect) {
    return;
  }
  // Reading the list again never undoes a choice, made by hand (vts-kmkv) or
  // by a preset (vts-8qlj).
  const chosen = promptsLoadedOk || composerTouched.has("prompts")
    ? promptsByFixedName(getSelectedPrompts())
    : null;
  const applied = appliedPresetOptions && promptsByFixedName(appliedPresetOptions.prompts);
  const firstLoad = !promptsLoadedOk;
  promptsCache = Array.isArray(prompts) ? prompts : [];
  promptsLoadedOk = true;
  // They could not be read when the preset was applied.
  const preset = firstLoad ? findPreset(selectedPresetRef) : null;
  const ofPreset = preset ? filterDanglingPrompts(preset.options?.prompts).filtered : null;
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
    chosen || ofPreset || (defaults.length ? defaults : [{ source: "system", id: "summary" }])
  );
  syncSummaryToggle();
  if (applied) {
    appliedPresetOptions = dropDeletedFromApplied({
      ...appliedPresetOptions,
      prompts: ofPreset && !chosen ? ofPreset : applied,
    });
  }
  // The dialog previews again only what did change.
  const lost = chosen && getSelectedPrompts().length !== chosen.length;
  if (formInReprocessMode() ? lost : applied) recomputePresetDirty();
  refreshTaskSettingsSummary();
}

async function loadPrompts() {
  if (!promptSelect) {
    return;
  }
  // An answer that was asked for another user is dropped (vts-kmkv).
  const gate = composerGate;
  try {
    const prompts = await api("/api/prompts");
    if (gate !== composerGate) return false;
    renderPromptSelect(prompts);
    return true;
  } catch (err) {
    console.error("Failed to load prompts", err);
    if (gate === composerGate) {
      promptsReadFailed = true;
      refreshTaskSettingsSummary();
    }
    return false;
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
    delivery: deliveryState.wanted || selectedDeliveryRefs(deliverySelect),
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

// `tags: false` leaves the tag field alone: the reprocess dialog fills the
// form with a recording's settings, and tags are not one of them (they change
// without processing).
function applyPresetOptions(options, { tags = true } = {}) {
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
  setDeliveryChoice(opts.delivery);
  // Snapshot AFTER every control has been written, so it reflects the filtered
  // refs and anything syncSummaryToggle() normalised — this is the baseline
  // recomputePresetDirty() compares against.
  appliedPresetOptions = currentFormOptions();
  // Tags typed by hand stay; the previous preset's tags give way (vts-qwcj).
  if (tags) applyPresetTags(opts.tags);
  return dangling;
}

// ---- The form inside the reprocess dialog ----------------------------------
//
// record/reprocess-dialog.js moves #task-form itself into its dialog and marks
// it .reprocess-mode (the dialog's settings ARE the new-task form, not a copy).
// There the preset pill only says which preset the settings equal, "Custom"
// otherwise: nothing about presets is stored from the dialog, so it never
// reads as "changed" and never offers saving.

function formInReprocessMode() {
  return form.classList.contains("reprocess-mode");
}

// The options as the form would show them: the vendor prompt under one name
// (presets store the historical {system, summary}, a task the row's own ref),
// refs to deleted prompts and destinations dropped as applyPresetOptions()
// drops them.
function presetComparable(options) {
  const opts = options || {};
  const prompts = filterDanglingPrompts(opts.prompts).filtered.map((ref) =>
    isSystemPromptRef(ref) ? { source: "system", id: "summary" } : { source: ref.source, id: ref.id }
  );
  const delivery = (Array.isArray(opts.delivery) ? opts.delivery : []).filter((d) =>
    deliveryTargetsList().some((target) => target.id === d.deliver_to)
  );
  return { ...opts, prompts, delivery };
}

// The preset whose options equal `options`, as {source, id}; null for none.
function presetMatching(options) {
  const want = presetComparable(options);
  const hit = presetsCache.find((p) => optionsEqual(presetComparable(p.options), want));
  return hit ? { source: hit.source, id: hit.id } : null;
}

// The reprocess dialog previews "Start from…" again on every settings change:
// a control the user changed, or a preset picked from the menu.
function announceReprocessChange() {
  if (formInReprocessMode()) form.dispatchEvent(new Event("reprocess-settings-change"));
}

// In the dialog the pill follows the settings: the matching preset or Custom.
function matchPresetToForm() {
  selectedPresetRef = presetMatching(currentFormOptions());
  if (presetSelect) presetSelect.value = presetRefStr(selectedPresetRef);
  presetDirty = false;
  updatePresetSaveBtn();
}

// What the composer holds, preset state included, so the dialog can give the
// list's form back as it found it.
function composerSnapshot() {
  const options = currentFormOptions();
  const named = (opts) => opts && { ...opts, prompts: promptsByFixedName(opts.prompts) };
  return {
    options: named(options),
    presetRef: selectedPresetRef ? { ...selectedPresetRef } : null,
    applied: named(appliedPresetOptions),
    dirty: presetDirty,
    selectValue: presetSelect ? presetSelect.value : "",
    settingsOpen: !taskSettings.hidden,
    danglingRefs: danglingResaveRefs,
    danglingShown: Boolean(presetDanglingHint && !presetDanglingHint.hidden),
  };
}

function restoreComposer(snapshot) {
  applyPresetOptions(snapshot.options, { tags: false });
  selectedPresetRef = snapshot.presetRef;
  appliedPresetOptions = dropDeletedFromApplied(snapshot.applied);
  presetDirty = snapshot.dirty
    && !(appliedPresetOptions && optionsEqual(currentFormOptions(), appliedPresetOptions));
  danglingResaveRefs = snapshot.danglingRefs;
  if (presetSelect) presetSelect.value = snapshot.selectValue;
  showDanglingHint(snapshot.danglingShown);
  updatePresetSaveBtn();
  setTaskSettingsOpen(snapshot.settingsOpen);
}

// The prompts, presets and destinations the composer's pickers need. The
// list's boot loads them (refreshAll(), which then calls markFormDataLoaded());
// the recording page does not run it, so the dialog asks here first. Once per
// page; on the list it resolves at once, as loading the presets again would
// re-apply the default preset over what the user has set. Resolves to false
// when a load failed (each loader reports false); that is not remembered, so
// the next call tries again.
let formDataReady = null;

function markFormDataLoaded() {
  formDataReady = Promise.resolve(true);
}

function ensureFormData() {
  if (!formDataReady) {
    formDataReady = (async () => {
      // Delivery first: applying the default preset keeps only the
      // destinations that exist.
      const loaded = await Promise.all([loadDeliveryAdapters(), loadDeliveryEntities()]);
      renderDeliverySelectors();
      loaded.push(await loadPrompts(), await loadPresets());
      if (!loaded.includes(false)) return true;
      formDataReady = null;
      return false;
    })();
  }
  return formDataReady;
}

// ---- What loading may and may not do to the form (vts-kmkv) -----------------
//
// The form is on screen before its data is read. Two rules follow: data that
// arrives never overwrites what the person typed or chose, and a press on
// "Create task" that comes first waits for the data (task-submit.js).

// The settings changed by hand since the form was last filled on purpose (a
// preset picked, a task created, another user), and "preset" when the preset
// itself was picked. Tags need no entry: a preset only adds and removes its own.
const composerTouched = new Set();

form.addEventListener("change", (event) => {
  if (formInReprocessMode() || !(event.target instanceof Element)) return;
  if (event.target.id === "preset-select") return;
  if (event.target.closest("#prompt-select")) composerTouched.add("prompts");
  else if (event.target.closest("#delivery-select")) composerTouched.add("delivery");
  // A setting; the link and the file are not.
  else if (event.target.name in currentFormOptions()) composerTouched.add(event.target.name);
});

// A preset the person picked: a choice of all its settings.
function pickPreset(ref) {
  // In the reprocess dialog the picks are the dialog's; the list's form comes
  // back afterwards with its own.
  if (!formInReprocessMode()) {
    composerTouched.clear();
    composerTouched.add("preset");
  }
  applyPresetById(ref);
}

// The presets were read again. What the person chose stays (vts-8qlj): their
// preset, applied afresh only when its settings have changed, or their own
// settings. A form nobody has touched follows the default preset.
function showLoadedPresets(before, defaultRef) {
  const current = findPreset(selectedPresetRef);
  if (current && composerTouched.size) {
    // Without a `before` it was picked while this was loading: from this list.
    if (before && JSON.stringify(before.options) !== JSON.stringify(current.options)) {
      applyLoadedPreset(selectedPresetRef);
    } else {
      presetSelect.value = presetRefStr(selectedPresetRef);
      updatePresetSaveBtn();
    }
    return;
  }
  composerTouched.delete("preset");
  const ref = findPreset(defaultRef) ? defaultRef : presetsCache[0] || null;
  if (ref) {
    applyLoadedPreset({ source: ref.source, id: ref.id });
  } else {
    updatePresetSaveBtn();
  }
}

// A preset applied because data arrived, not because the person picked it.
function applyLoadedPreset(ref) {
  const now = currentFormOptions();
  applyPresetById(ref);
  if (!composerTouched.size) return;
  for (const key of composerTouched) {
    if (key === "prompts") renderPromptMultiselect(promptSelect, promptsCache, now.prompts);
    else if (key === "delivery") setDeliveryChoice(now.delivery);
    else if (key === "language") form.language.value = now.language;
    else if (key in now) form[key].checked = now[key];
  }
  syncSummaryToggle();
  recomputePresetDirty();
}

// How long a press on "Create task" waits for one thing to load: a request that
// never answers must not hold the form for ever.
const COMPOSER_WAIT_MS = 15_000;

// One gate per user whose data the form is waiting for. `loaded` says what has
// been read so far, `missing` names what has not once the gate is open; `told`
// that the person has been told. `left` resolves when another user takes over.
function newComposerGate() {
  let open;
  let leave;
  const gate = {
    promise: new Promise((r) => { open = r; }),
    left: new Promise((r) => { leave = r; }),
    done: false,
    loaded: { delivery: false, presets: false },
    missing: [],
    told: false,
    // A send from this form is under way; its upload settings were waited for.
    busy: false,
    uploadConfigAwaited: false,
    // Called again when the data arrives after all: then less is missing.
    settle() {
      gate.done = true;
      gate.missing = missingComposerData(gate);
      open();
    },
    leave() {
      leave();
      open();
    },
  };
  return gate;
}

function missingComposerData(gate) {
  const missing = [];
  if (!promptsLoadedOk) missing.push("prompts");
  if (!gate.loaded.delivery) missing.push("delivery");
  if (!gate.loaded.presets) missing.push("presets");
  const presetTags = findPreset(selectedPresetRef)?.options?.tags;
  if (!tagsLoadedOk && presetTags && presetTags.length) missing.push("tags");
  return missing;
}

// Waits for `promise`, but no longer than the limit and not past a user switch.
// Returns false when the user was switched.
async function waitForComposer(gate, promise) {
  let timer;
  await Promise.race([
    promise,
    gate.left,
    new Promise((resolve) => { timer = setTimeout(resolve, COMPOSER_WAIT_MS); }),
  ]);
  clearTimeout(timer);
  return gate === composerGate;
}

let composerGate = newComposerGate();
let defaultPresetFailed = false;

// The last step of refreshAll()'s form data; opens the gate.
async function finishComposerLoad(gate, deliveryLoaded) {
  gate.loaded.delivery = !deliveryLoaded.includes(false);
  // Only a file needs these, and a press that sends one waits for them itself.
  void loadUploadConfig();
  const presetsLoaded = await loadPresets();
  if (gate !== composerGate) return;
  gate.loaded.presets = presetsLoaded !== false && !defaultPresetFailed;
  // The composer is filled: the reprocess dialog must not load it again.
  markFormDataLoaded();
  gate.settle();
}

// Another user: nothing of the previous one's stays, and a press still waiting
// for their data is dropped. The link and the listed files do stay: they are
// what the person at the keyboard put in, not data read for that user, and a
// press dropped by the switch has to be repeatable. What did go out is taken
// out once the server has answered (task-submit.js, dropWhatWasSent).
function resetComposerForUserSwitch() {
  const previous = composerGate;
  composerGate = newComposerGate();
  previous.leave();
  // A send still under way is the previous user's: it holds nothing here.
  showSubmitState("");
  releaseUploadUi();
  composerTouched.clear();
  promptsCache = [];
  promptsLoadedOk = false;
  promptsReadFailed = false;
  deliveryState.wanted = null;
  presetsCache = [];
  selectedPresetRef = null;
  appliedPresetOptions = null;
  presetDirty = false;
  danglingResaveRefs = null;
  showDanglingHint(false);
  clearTaskFormError();
  form.language.value = "";
  form.audio_only.checked = false;
  form.transcript.checked = true;
  form.diarize.checked = false;
  form.speaker_no_manual_stop.checked = false;
  if (promptSelect) promptSelect.innerHTML = "";
  if (deliverySelect) deliverySelect.innerHTML = "";
  if (deliverySelectField) deliverySelectField.hidden = true;
  if (presetSelect) presetSelect.innerHTML = "";
  if (formTagField) formTagField.setNames([]);
  setPresetTagContribution([]);
  syncSummaryToggle();
  updatePresetSaveBtn();
  setTaskSettingsOpen(false);
}

function updatePresetSaveBtn() {
  const preset = findPreset(selectedPresetRef);
  const isUserPreset = preset && preset.source === "user" && preset.editable;

  // The pill carries the current preset's name and a "changed" badge — that
  // badge replaces the old button-label trick, where the only sign the settings
  // had drifted was a button relabelling itself.
  const pillLabel = document.getElementById("preset-pill-label");
  const noPreset = formInReprocessMode() ? t("new_task.preset_custom") : t("new_task.preset_none");
  if (pillLabel) pillLabel.textContent = preset ? presetLabel(preset) : noPreset;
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
  refreshTaskSettingsSummary();
}

// task-form-summary.js is loaded after this file.
function refreshTaskSettingsSummary() {
  if (typeof renderTaskSettingsSummary === "function") renderTaskSettingsSummary();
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
function setAppliedPresetOptions(options) {
  appliedPresetOptions = options;
}

function recomputePresetDirty() {
  if (formInReprocessMode()) {
    matchPresetToForm();
    announceReprocessChange();
    return;
  }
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
  // In the reprocess dialog a preset fills the settings only: no tags, and no
  // offer to re-save it.
  const reprocess = formInReprocessMode();
  const dangling = applyPresetOptions(preset.options, { tags: !reprocess });
  if (dangling && promptsLoadedOk && !reprocess && preset.source === "user" && preset.editable) {
    danglingResaveRefs = filterDanglingPrompts(preset.options.prompts).filtered;
    showDanglingHint(true);
  } else {
    danglingResaveRefs = null;
    showDanglingHint(false);
  }
  presetDirty = false;
  updatePresetSaveBtn();
  if (reprocess) announceReprocessChange();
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
  const gate = composerGate;
  try {
    const presets = await api("/api/presets");
    if (gate !== composerGate) return false;
    const before = findPreset(selectedPresetRef);
    presetsCache = Array.isArray(presets) ? presets : [];
    populatePresetSelect();
    let defaultRef = null;
    defaultPresetFailed = false;
    try {
      defaultRef = await api("/api/me/default_preset");
    } catch (err) {
      console.error("Failed to load default preset", err);
      defaultPresetFailed = true;
    }
    if (gate !== composerGate) return false;
    showLoadedPresets(before, defaultRef);
    return true;
  } catch (err) {
    console.error("Failed to load presets", err);
    return false;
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
    // Unread, the list still holds the old settings: leave the form as saved.
    if ((await loadPresets()) !== false) pickPreset({ source: preset.source, id: preset.id });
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
  if ((await loadPresets()) !== false && created && created.id) {
    pickPreset({ source: created.source || "user", id: created.id });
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
  pickPreset(keep);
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
  if (!wasOpen) return;
  document.getElementById("preset-pill")?.focus({ preventScroll: true });
  // The first Escape closes the innermost thing: the menu, not the reprocess
  // dialog it sits in.
  event.preventDefault();
});

if (presetSelect) {
  presetSelect.addEventListener("change", () => {
    const [source, id] = (presetSelect.value || "").split(":");
    pickPreset({ source, id });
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

// Moved from task-submit.js: this file uses it at load time, and a function
// declaration does not hoist across scripts (vts-r07q).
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
