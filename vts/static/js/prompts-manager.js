// prompts-manager.js — prompts manager dialog.
// ES module; its own <script type="module"> tag in index.html loads it. It uses
// the classic scripts' globals (t, api, buildPath, promptDisplayName,
// VENDOR_PROMPT_NAME, loadPrompts), which all exist by the time a module runs.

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

