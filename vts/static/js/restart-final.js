// restart-final.js — restart-final dialog.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------- Restart final dialog ----------

const restartFinalDialog = document.getElementById("restart-final-dialog");
const restartFinalSelect = document.getElementById("restart-final-select");
const restartFinalCloseBtn = document.getElementById("restart-final-close-btn");
const restartFinalSubmitBtn = document.getElementById("restart-final-submit-btn");
const restartFinalPreset = document.getElementById("restart-final-preset");
let restartFinalTaskId = null;
let restartFinalOnDone = null;

// What the task list does after a rebuild was submitted from a card.
async function restartFinalDefaultDone() {
  await loadTasks();
}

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

// `onDone(taskId)` runs after a successful submit; a view without a task list
// passes its own, the cards keep the default (rebuild the list).
async function openRestartFinalDialog(task, { onDone } = {}) {
  if (!restartFinalDialog || !restartFinalSelect) {
    // No dialog to pick prompts in: rebuild with the task's own. A view that
    // passed onDone gets it after the restart; the cards keep their aftermath.
    if (typeof onDone !== "function") {
      await restartSummary(task.id, "final_only");
      return;
    }
    if ((await restartSummaryConfirmed(task.id, "final_only")) !== null) await onDone(task.id);
    return;
  }
  restartFinalTaskId = task.id;
  restartFinalOnDone = typeof onDone === "function" ? onDone : restartFinalDefaultDone;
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
  const taskId = restartFinalTaskId;
  const onDone = restartFinalOnDone || restartFinalDefaultDone;
  await apiBatchPost("/api/tasks/" + encodeURIComponent(taskId) + "/restart_summary", {
    mode: "final_only",
    prompts,
  });
  restartFinalDialog?.close();
  await onDone(taskId);
});

