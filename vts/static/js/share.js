// share.js — share dialog.
// ES module, imported by record/actions.js. It uses the classic scripts' globals
// (t, shareOptionKey, canShareFiles, copyTextToClipboard, shareTabArtifact),
// which all exist by the time a module runs.

// ---------- Share dialog ----------
//
// One question only — WHICH artifact. See shareTabArtifact
// for why there is no "via Telegram / WhatsApp / mail" choice.
//
// The dialog knows nothing about cards. It is opened with a share SOURCE:
//   { key, options: [{tab, view?, label}], loadText(option) -> Promise<string>,
//     fileBase, pageUrl? }
// The recording page builds one (record/actions.js).
// With a pageUrl the dialog also offers "Copy link" for that page.

const shareDialog = document.getElementById("share-dialog");
const shareOptionsEl = document.getElementById("share-options");
const shareNoteEl = document.getElementById("share-note");
const shareCloseBtn = document.getElementById("share-close-btn");
const shareSubmitBtn = document.getElementById("share-submit-btn");
const shareCopyLinkBtn = document.getElementById("share-copy-link-btn");
const shareLinkStatusEl = document.getElementById("share-link-status");
let shareSource = null;
let shareChoices = [];
let preparedShare = null;

async function prepareShareChoice(key) {
  const option = shareChoices.find((o) => shareOptionKey(o) === key);
  preparedShare = null;
  if (shareSubmitBtn) shareSubmitBtn.disabled = true;
  if (!option || !shareSource) return;
  const source = shareSource;
  const text = String((await source.loadText(option)) || "");
  // Ignore a result from a selection (or source) that changed while loading.
  const selected = shareOptionsEl?.querySelector('input[name="share-choice"]:checked');
  // By identity: two opens for the same recording build two sources, and a
  // load for the earlier one must not fill the later dialog.
  if (shareSource !== source || selected?.value !== key) return;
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

export function openShareDialog(source) {
  if (!shareDialog || !source) return;
  shareSource = source;
  shareChoices = Array.isArray(source.options) ? source.options : [];
  renderShareOptions(shareChoices);
  if (shareCopyLinkBtn) shareCopyLinkBtn.hidden = !source.pageUrl;
  if (shareLinkStatusEl) {
    shareLinkStatusEl.hidden = true;
    shareLinkStatusEl.textContent = "";
  }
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

shareCopyLinkBtn?.addEventListener("click", async () => {
  const link = shareSource?.pageUrl;
  if (!link) return;
  let copied = false;
  try {
    copied = await copyTextToClipboard(link);
  } catch (err) {
    console.warn("copying the page link failed", err);
  }
  if (shareLinkStatusEl && copied) {
    shareLinkStatusEl.textContent = t("share.link_copied");
    shareLinkStatusEl.hidden = false;
  }
});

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
  if (!option || !shareSource || preparedShare?.option !== option) {
    return;
  }
  const source = shareSource;
  // Share BEFORE closing: navigator.share() must be called from within the
  // user-gesture window, and closing the dialog first has been known to end it.
  // The dialog closes afterwards, once the system sheet has been handed the
  // file (or the download fallback has run).
  try {
    await shareTabArtifact(source, option, preparedShare.text);
  } finally {
    shareDialog?.close();
  }
});

