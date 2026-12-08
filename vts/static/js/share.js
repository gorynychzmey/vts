// share.js — share dialog.
// Classic script: shares the global scope with the files index.html loads before it.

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

