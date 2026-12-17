// record/reprocess-dialog.js — "Process again": a recording's settings, to
// run it again or to change an unfinished run (vts-6ybt).
// ES module. It uses the classic scripts' globals: ensureFormData,
// applyPresetOptions, matchPresetToForm, composerSnapshot, restoreComposer,
// selectedPromptRefs, currentFormOptions, setPromptPopoverOpen,
// closePresetMenu, statusPred, api, apiStatus, apiErrorDetail, apiErrorText
// and t — all defined by the time a module runs.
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
//
// An unfinished run is edited under its edit lock (vts/services/edit_lock.py):
// a running one asks first (it will restart), then the dialog takes the lock,
// renews it every 30 s while it is open, and gives it back when it closes or
// the page goes away. A Start uses the lock up (the server releases it). A
// finished recording takes no lock.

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
// The server's HEARTBEAT_EVERY; the lock lives EDIT_LOCK_TTL = 120 s.
const HEARTBEAT_MS = 30_000;

// While the form is in the dialog: where it came from and what it held.
let borrowed = null;
// An open in progress (it waits for the form's data).
let opening = false;
// The open dialog's state: what it was opened for, the edit lock it holds on
// an unfinished run, the last preview, the stage the user picked, and whether
// a start is under way, the lock was refused, lost, used up or given back.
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
    s && !s.dataFailed && !s.lockRefused && !s.pending && s.preview && !s.preview.error && !s.starting && !s.lockLost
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
  // Without the form's data, without the lock or once it is lost there is
  // nothing a preview could allow: the message that says why stays.
  if (!s || s.dataFailed || s.lockRefused || s.lockLost) return;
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
    if (code === "lock_lost") {
      s.lockLost = true;
      stopHeartbeat(s);
    }
    showError(code ? refusalText(code) : t("reprocess.error.failed", { message: apiErrorText(err) }));
    updateStart();
    return;
  }
  // 200 applied, 202 pending the running step: either way the lock is used
  // up (no release, no heartbeat after this). 201: a new run.
  s.consumed = true;
  stopHeartbeat(s);
  const pending = Boolean(answer && answer.pending === true);
  await closeDialog();
  if (pending) showToast(t("reprocess.pending_toast"));
  // The page follows the run: the new one, or the edited one.
  await reread(s.ctx);
}

// ---- the edit lock ----

function lockPath(s) {
  return `/api/tasks/${encodeURIComponent(s.run.id)}/edit-lock`;
}

// Take the lock on `run`: {token} or {refusal} (the sentence to show).
async function acquireLock(run) {
  try {
    const answer = await api(`/api/tasks/${encodeURIComponent(run.id)}/edit-lock`, { method: "POST" });
    return { token: answer.token };
  } catch (err) {
    const status = apiStatus(err);
    const code = status === 409 || status === 422 ? apiErrorDetail(err) : "";
    return { refusal: code ? refusalText(code) : apiErrorText(err) };
  }
}

function startHeartbeat(s) {
  s.beat = setInterval(() => void heartbeat(s), HEARTBEAT_MS);
}

function stopHeartbeat(s) {
  clearInterval(s.beat);
  s.beat = null;
}

// Renew the lock. Only the server's lock_lost ends it; a network blip or a
// server error leaves it to the next beat (the lock outlives three misses).
async function heartbeat(s) {
  if (!s.lockToken || s.consumed || s.lockLost || s.released) return;
  try {
    await api(lockPath(s), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: s.lockToken }),
    });
  } catch (err) {
    if (apiStatus(err) !== 409 || apiErrorDetail(err) !== "lock_lost") {
      console.warn("renewing the edit lock failed", err);
      return;
    }
    if (s.consumed || s.released) return;
    s.lockLost = true;
    stopHeartbeat(s);
    if (session === s) {
      showError(refusalText("lock_lost"));
      updateStart();
    }
  }
}

// Give the lock back, once: nothing changed (a Start would have used it up).
// A lock that was refused, lost or used up is not this dialog's to release.
// `keepalive` lets the request outlive a page that is going away.
function releaseLock(s, { keepalive = false } = {}) {
  stopHeartbeat(s);
  if (!s.lockToken || s.consumed || s.lockLost || s.released) return;
  s.released = true;
  api(lockPath(s), {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token: s.lockToken, changed: false }),
    keepalive,
  }).catch((err) => console.warn("releasing the edit lock failed", err));
}

// ---- open / close ----

// Open the dialog for `ctx.recording`, or for the unfinished `run` it shows,
// which it edits under the run's edit lock. A running run asks first; when
// the user declines, nothing is opened or locked. A second call while one is
// open (or opening) does nothing.
export async function openReprocessDialog(ctx, { run = null } = {}) {
  if (!dialog || !slot || opening || borrowed) return;
  if (run && statusPred.isActive(String(run.status || "")) && !window.confirm(t("reprocess.confirm_running"))) return;
  opening = true;
  let lock = { token: null, refusal: "" };
  try {
    // Without its prompts and destinations the form would show (and a start
    // would send) settings that drop them: no Start then, only the reason.
    const dataLoaded = (await ensureFormData()) !== false;
    if (run) lock = { token: null, refusal: "", ...(await acquireLock(run)) };
    borrowForm();
    const options = startingOptions(ctx, run);
    offerLanguage(options.language);
    applyPresetOptions(options, { tags: false });
    matchPresetToForm();
    session = {
      ctx, run, lockToken: lock.token, seq: 0, timer: null, beat: null, pending: false, preview: null,
      previewed: null, userPick: null, starting: false, lockLost: false, consumed: false,
      released: false, lockRefused: Boolean(lock.refusal), dataFailed: !dataLoaded,
    };
    resetFooter();
    dialog.showModal();
    if (lock.token) startHeartbeat(session);
    if (lock.refusal) {
      showError(lock.refusal);
      updateStart();
    } else if (dataLoaded) {
      schedulePreview();
    } else {
      showError(t("reprocess.error.form_data"));
      updateStart();
    }
  } catch (err) {
    // A lock taken for a dialog that never opened goes back at once.
    if (session) releaseLock(session);
    else if (lock.token) releaseLock({ run, lockToken: lock.token });
    session = null;
    returnForm();
    throw err;
  } finally {
    opening = false;
  }
}

// Escape, the close button and close() all end here. A Start has used the
// lock up by now (session.consumed), so this reads it before the session goes.
dialog?.addEventListener("close", () => {
  const s = session;
  if (s) {
    clearTimeout(s.timer);
    releaseLock(s);
  }
  session = null;
  returnForm();
});

// A tab closed or navigated away while the dialog is open: the lock goes
// back with a request that outlives the page. Back from the page cache, the
// dialog no longer holds it and closes.
window.addEventListener("pagehide", () => {
  if (session) releaseLock(session, { keepalive: true });
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted && session && session.released && dialog.open) dialog.close();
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
