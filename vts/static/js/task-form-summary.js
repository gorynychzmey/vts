// task-form-summary.js — the collapsed new-task form: what its settings are now,
// in one line, and opening them (vts-esuy).
// Classic script: shares the global scope with the files index.html loads before it.
// Earlier scripts call renderTaskSettingsSummary() behind a typeof check; the
// first of those calls with a dictionary is bootstrap's syncSourceType().

const taskSettings = document.getElementById("task-settings");
const taskSettingsToggle = document.getElementById("task-settings-toggle");
const taskSettingsToggleLabel = document.getElementById("task-settings-toggle-label");
const taskSettingsSummary = document.getElementById("task-settings-summary");
const taskSettingsChanged = document.getElementById("task-settings-changed");
const taskSettingsSave = document.getElementById("task-settings-save");

// "First +N", as the prompt pill names a selection.
function firstAndMore(names) {
  if (names.length < 2) return names[0] || "";
  return t("new_task.prompts_more", { name: names[0], count: names.length - 1 });
}

// What a task created now would be made with; what is off is left out.
function taskSettingsSummaryParts() {
  // Without a dictionary t() answers with the key: better no line.
  if (!I18N[state.locale]) return [];
  const parts = [];
  const withTranscript = form.transcript.checked;
  if (form.audio_only.checked && getSourceType() !== "file") parts.push(t("new_task.audio_only"));
  parts.push(t(withTranscript ? "new_task.transcript" : "new_task.no_transcript"));
  if (withTranscript) {
    if (form.diarize.checked) {
      parts.push(t("new_task.diarize"));
      if (form.speaker_no_manual_stop.checked) parts.push(t("new_task.speaker_no_manual_stop"));
    }
    const prompts = getSelectedPrompts()
      .map((ref) => promptsCache.find((p) => p.source === ref.source && p.id === ref.id))
      .filter(Boolean)
      .map(promptDisplayName);
    // A task sent without the list gets the server's standard summary.
    if (promptsReadFailed && !promptsLoadedOk) prompts.push(t("new_task.summary_standard_prompt"));
    parts.push(firstAndMore(prompts));
  }
  const targets = selectedDeliveryRefs(deliverySelect)
    .map((ref) => deliveryTargetsList().find((target) => target.id === ref.deliver_to)?.name)
    .filter(Boolean);
  if (targets.length) parts.push(t("new_task.summary_delivery", { names: firstAndMore(targets) }));
  if (withTranscript && form.language.value) {
    parts.push(form.language.selectedOptions[0]?.textContent.trim());
  }
  const tags = formTagField ? formTagField.getNames() : [];
  if (tags.length) parts.push(t("new_task.summary_tags", { names: tags.join(", ") }));
  return parts.filter(Boolean);
}

// Hiding what holds the focus would drop it to <body>.
function moveFocusToSettingsToggle(hiding) {
  if (hiding.contains(document.activeElement)) taskSettingsToggle.focus({ preventScroll: true });
}

function renderTaskSettingsSummary() {
  taskSettingsSummary.textContent = taskSettingsSummaryParts().join(" · ");
  taskSettingsSummary.hidden = !taskSettings.hidden;
  const changed = Boolean(findPreset(selectedPresetRef) && presetDirty);
  if (!changed) moveFocusToSettingsToggle(taskSettingsChanged);
  taskSettingsChanged.hidden = !changed;
  // The preset menu's own label: "save as new" or "save changes".
  taskSettingsSave.textContent = document.getElementById("preset-save-label")?.textContent || "";
}

function setTaskSettingsOpen(open) {
  if (!open) {
    taskSettings.querySelectorAll(".prompt-select.open").forEach((container) => {
      setPromptPopoverOpen(container, false);
    });
    moveFocusToSettingsToggle(taskSettings);
  }
  taskSettings.hidden = !open;
  taskSettingsToggle.setAttribute("aria-expanded", String(open));
  taskSettingsToggleLabel.dataset.i18n = open ? "new_task.collapse" : "new_task.customize";
  // Before the dictionary is there the markup's own text stays.
  if (I18N[state.locale]) taskSettingsToggleLabel.textContent = t(taskSettingsToggleLabel.dataset.i18n);
  renderTaskSettingsSummary();
}

taskSettingsToggle.addEventListener("click", () => setTaskSettingsOpen(taskSettings.hidden));
taskSettingsSummary.addEventListener("click", () => {
  setTaskSettingsOpen(true);
  taskSettingsToggle.focus({ preventScroll: true });
});
taskSettingsSave.addEventListener("click", () => void savePresetClicked());
