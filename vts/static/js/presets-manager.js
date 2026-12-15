// presets-manager.js — presets manager dialog.
// Classic script: shares the global scope with the files index.html loads before it.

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
    // A Library row has no runtime; it holds its recording's tags.
    const tags = card._runtime ? card._runtime.tags : card._recording && tagList(card._recording.tags);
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


