// record/reprocess-dialog.js — "Process again": a recording's settings, to
// run it again or to change an unfinished run (vts-6ybt).
// ES module. It uses the classic scripts' globals: ensureFormData,
// applyPresetOptions, matchPresetToForm, composerSnapshot, restoreComposer,
// selectedPromptRefs, currentFormOptions, setPromptPopoverOpen,
// closePresetMenu, api, apiStatus, apiErrorDetail, apiErrorText and t — all
// defined by the time a module runs.
//
// The settings panel IS the new-task form: #task-form itself moves into the
// dialog's slot and is marked .reprocess-mode, which hides what belongs to a
// new task only (the URL row, the file input, the tags row, the submit
// button). On close it goes back where it was, with the values it had, so the
// list's form is untouched whichever page this tab shows next.
//
// Under the form: "Start from…" over the pipeline's stages, "Send again" and
// Start. Every settings change asks the server (the preview) which stages a
// start may begin at: the stage of the first changed setting and those
// before it, every stage when nothing changed. The server decides what
// changed, from the options exactly as the form would send them.

const dialog = document.getElementById("reprocess-dialog");
const slot = document.getElementById("reprocess-form-slot");
const stageSelect = document.getElementById("reprocess-stage");
const startBtn = document.getElementById("reprocess-start-btn");
const resendRow = document.getElementById("reprocess-resend-row");
const resendBox = document.getElementById("reprocess-resend");
const errorLine = document.getElementById("reprocess-error");
const toast = document.getElementById("reprocess-toast");

const PREVIEW_DEBOUNCE_MS = 250;
const TOAST_MS = 6000;

// While the form is in the dialog: where it came from and what it held.
let borrowed = null;
// An open in progress (it waits for the form's data).
let opening = false;
// The open dialog's state: what it was opened for, the edit lock it holds on
// an unfinished run (Task 5 acquires it), the last preview, the stage the
// user picked, and whether a start is under way or the lock was lost.
let session = null;

function taskForm() {
  return document.getElementById("task-form");
}

// What an absent key means: a new task's defaults, as the server reads an
// order without it (vts/services/reprocess_stages.py _SCALAR_DEFAULTS).
const DEFAULTS = { audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false };

// The settings to show: an unfinished run is edited in place and starts
// from its own options; otherwise the recording's current recipe. Prompts
// are read the way a task's are (a list of refs, or the legacy fallback).
function startingOptions(ctx, run) {
  const options = (run ? run.options : ctx.recording && ctx.recording.options) || {};
  const out = { ...options, prompts: selectedPromptRefs(options) };
  for (const [key, value] of Object.entries(DEFAULTS)) {
    if (out[key] === undefined || out[key] === null) out[key] = value;
  }
  return out;
}

// A language the select does not list would show as "auto" and be sent as
// auto: a real change nobody made. It gets an option of its own while the
// dialog is open.
function offerLanguage(language) {
  const select = taskForm().language;
  const value = String(language || "");
  if (!value || Array.from(select.options).some((o) => o.value === value)) return;
  const option = document.createElement("option");
  option.value = value;
  option.textContent = value;
  option.dataset.reprocessOnly = "true";
  select.appendChild(option);
}

function borrowForm() {
  const form = taskForm();
  const submit = document.getElementById("submit-btn");
  borrowed = {
    parent: form.parentNode,
    next: form.nextSibling,
    hidden: form.hidden,
    submitDisabled: submit ? submit.disabled : false,
    composer: composerSnapshot(),
  };
  slot.appendChild(form);
  // The recording page hides the list's form; in the dialog it shows.
  form.hidden = false;
  form.classList.add("reprocess-mode");
  // Enter in a field submits through the default button; a disabled one
  // does not. The capturing listener below catches any other way.
  if (submit) submit.disabled = true;
}

function returnForm() {
  if (!borrowed) return;
  const home = borrowed;
  borrowed = null;
  const form = taskForm();
  document.querySelectorAll("#task-form .prompt-select.open").forEach((container) => {
    setPromptPopoverOpen(container, false);
  });
  closePresetMenu();
  form.classList.remove("reprocess-mode");
  home.parent.insertBefore(form, home.next && home.next.parentNode === home.parent ? home.next : null);
  form.hidden = home.hidden;
  const submit = document.getElementById("submit-btn");
  if (submit) submit.disabled = home.submitDisabled;
  // After the class is gone: the pill reads as the list's again.
  restoreComposer(home.composer);
  form.language.querySelectorAll("option[data-reprocess-only]").forEach((o) => o.remove());
}

// The options a start sends, as the new-task form's own submit shapes them:
// without a transcript the dimmed prompts and speakers are not part of it
// (task-submit.js createTask).
function formOptions() {
  const options = currentFormOptions();
  if (!options.transcript) {
    options.prompts = [];
    options.diarize = false;
  }
  if (!options.diarize) options.speaker_no_manual_stop = false;
  return options;
}

// ---- messages ----

// A refusal code from the preview or the start, as a sentence; a broken
// setting dependency comes worded already.
function refusalText(code) {
  const key = `reprocess.error.${code}`;
  const text = t(key);
  return text === key ? String(code) : text;
}

function showError(text) {
  errorLine.textContent = text || "";
  errorLine.hidden = !text;
}

function showToast(text) {
  toast.textContent = text;
  toast.hidden = false;
  clearTimeout(showToast.timer);
  showToast.timer = setTimeout(() => { toast.hidden = true; }, TOAST_MS);
}

// ---- the footer ----

function updateStart() {
  const s = session;
  const ready = Boolean(
    s && !s.dataFailed && !s.pending && s.preview && !s.preview.error && !s.starting && !s.lockLost
    && stageSelect.value
    && !stageSelect.selectedOptions[0]?.disabled,
  );
  startBtn.disabled = !ready;
  dialog.dataset.previewing = s && s.pending ? "true" : "false";
}

function resetFooter() {
  for (const option of stageSelect.options) option.disabled = Boolean(option.value);
  stageSelect.value = "";
  resendBox.checked = true;
  resendRow.hidden = true;
  showError("");
}

function applyPreview(preview, options) {
  const s = session;
  s.preview = preview;
  s.previewed = options;
  const selectable = new Set(
    (preview.stages || []).filter((stage) => stage.selectable).map((stage) => stage.stage),
  );
  for (const option of stageSelect.options) {
    if (option.value) option.disabled = !selectable.has(option.value);
  }
  // The user's own pick while it is still allowed; else the stage of the
  // first change; with nothing changed, no stage until the user picks one.
  if (s.userPick && selectable.has(s.userPick)) {
    stageSelect.value = s.userPick;
  } else if (preview.first_changed && selectable.has(preview.first_changed)) {
    stageSelect.value = preview.first_changed;
  } else {
    stageSelect.value = "";
  }
  resendRow.hidden = !(Array.isArray(options.delivery) && options.delivery.length);
  showError(preview.error ? refusalText(preview.error) : "");
}

// ---- the preview ----

function schedulePreview() {
  const s = session;
  if (!s) return;
  // A newer change makes any preview in flight stale.
  s.seq += 1;
  s.pending = true;
  clearTimeout(s.timer);
  s.timer = setTimeout(() => void runPreview(s), PREVIEW_DEBOUNCE_MS);
  updateStart();
}

async function runPreview(s) {
  const mine = s.seq;
  const options = formOptions();
  const rid = encodeURIComponent(s.ctx.recording.id);
  let preview = null;
  let failure = "";
  try {
    preview = await api(`/api/recordings/${rid}/reprocess/preview`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ options, lock_token: s.lockToken }),
    });
  } catch (err) {
    failure = apiErrorText(err);
  }
  if (session !== s || mine !== s.seq) return;
  s.pending = false;
  if (preview) {
    applyPreview(preview, options);
  } else {
    s.preview = null;
    showError(failure);
  }
  updateStart();
}

// ---- starting ----

// The dialog's `close` event, which gives the form back, is queued after
// close(): what comes after a close waits for it.
function closeDialog() {
  return new Promise((resolve) => {
    if (!dialog.open) {
      resolve();
      return;
    }
    dialog.addEventListener("close", () => setTimeout(resolve, 0), { once: true });
    dialog.close();
  });
}

async function reread(ctx) {
  if (typeof ctx.refresh !== "function") return;
  try {
    await ctx.refresh();
  } catch (err) {
    console.warn("re-reading the recording after a start failed", err);
    ctx.live?.resync();
  }
}

async function start() {
  const s = session;
  if (!s || startBtn.disabled) return;
  s.starting = true;
  updateStart();
  showError("");
  const rid = encodeURIComponent(s.ctx.recording.id);
  let answer = null;
  try {
    answer = await api(`/api/recordings/${rid}/reprocess`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        options: s.previewed,
        start_stage: stageSelect.value,
        resend: resendBox.checked,
        lock_token: s.lockToken,
      }),
    });
  } catch (err) {
    if (session !== s) return;
    s.starting = false;
    const status = apiStatus(err);
    const code = status === 409 || status === 422 ? apiErrorDetail(err) : "";
    if (code === "lock_lost") s.lockLost = true;
    showError(code ? refusalText(code) : t("reprocess.error.failed", { message: apiErrorText(err) }));
    updateStart();
    return;
  }
  // 200 applied, 202 pending the running step: either way the lock is used
  // up (no release, no heartbeat after this). 201: a new run.
  s.consumed = true;
  const pending = Boolean(answer && answer.pending === true);
  await closeDialog();
  if (pending) showToast(t("reprocess.pending_toast"));
  // The page follows the run: the new one, or the edited one.
  await reread(s.ctx);
}

// ---- open / close ----

// Open the dialog for `ctx.recording`, or for the unfinished `run` it shows.
// `lockToken` is the dialog's edit lock on that run. A second call while one
// is open (or opening) does nothing.
export async function openReprocessDialog(ctx, { run = null, lockToken = null } = {}) {
  if (!dialog || !slot || opening || borrowed) return;
  opening = true;
  try {
    // Without its prompts and destinations the form would show (and a start
    // would send) settings that drop them: no Start then, only the reason.
    const dataLoaded = (await ensureFormData()) !== false;
    borrowForm();
    const options = startingOptions(ctx, run);
    offerLanguage(options.language);
    applyPresetOptions(options, { tags: false });
    matchPresetToForm();
    session = {
      ctx, run, lockToken, seq: 0, timer: null, pending: false, preview: null,
      previewed: null, userPick: null, starting: false, lockLost: false, consumed: false,
      dataFailed: !dataLoaded,
    };
    resetFooter();
    dialog.showModal();
    if (dataLoaded) {
      schedulePreview();
    } else {
      showError(t("reprocess.error.form_data"));
      updateStart();
    }
  } catch (err) {
    session = null;
    returnForm();
    throw err;
  } finally {
    opening = false;
  }
}

// Escape, the close button and close() all end here.
dialog?.addEventListener("close", () => {
  if (session) clearTimeout(session.timer);
  session = null;
  returnForm();
});

document.getElementById("reprocess-close-btn")?.addEventListener("click", () => dialog.close());

// task-form.js announces every settings change made in reprocess mode.
taskForm()?.addEventListener("reprocess-settings-change", schedulePreview);

stageSelect?.addEventListener("change", () => {
  if (session) session.userPick = stageSelect.value || null;
  updateStart();
});

startBtn?.addEventListener("click", () => void start());

// The form's own submit creates a new task; from inside the dialog it must
// never run. Captured here, before the event reaches the form.
dialog?.addEventListener("submit", (event) => {
  event.preventDefault();
  event.stopPropagation();
}, true);
