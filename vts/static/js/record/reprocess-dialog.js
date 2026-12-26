// record/reprocess-dialog.js — "Process again": a recording's settings, to
// run it again or to change an unfinished run (vts-6ybt).
// ES module. It uses the classic scripts' globals: ensureFormData,
// applyPresetOptions, matchPresetToForm, composerSnapshot, restoreComposer,
// selectedPromptRefs, currentFormOptions, setPromptPopoverOpen,
// setTaskSettingsOpen, closePresetMenu, statusPred, api, apiStatus, apiErrorBody, apiErrorDetail,
// apiErrorText, reprocessRefusalText, showToast and t — all defined by the time a module runs.
//
// The settings panel IS the new-task form: #task-form itself moves into the
// dialog's slot and is marked .reprocess-mode, which hides what belongs to a
// new task only (the URL row, the file input, the tags row, the submit
// button). On close it goes back where it was, with the values it had, so the
// list's form is untouched whichever page this tab shows next.
//
// Under the form: "Start from" over the pipeline's stages and Start; next to
// "Deliver to", "Send the results again". Every settings change asks the server (the preview) which stages a
// start may begin at: the stage of the first changed setting and those
// before it, every stage when nothing changed. The server decides what
// changed, from the options exactly as the form would send them.
//
// An unfinished run is edited under its edit lock (vts/services/edit_lock.py):
// a running one asks first (it will restart), then the dialog takes the lock,
// renews it every 30 s while it is open, and gives it back when it closes or
// the page goes away. A Start uses the lock up (the server releases it), so
// nothing gives it back while one is under way: the dialog may be closed
// meanwhile, and the Start's answer is then told by a toast. The page names
// the lock's token itself, so a lock whose answer never came can be given back
// too. A finished recording takes no lock.

import { reread } from "./load.js";

const dialog = document.getElementById("reprocess-dialog");
const slot = document.getElementById("reprocess-form-slot");
const stageSelect = document.getElementById("reprocess-stage");
const startBtn = document.getElementById("reprocess-start-btn");
const hintLine = document.getElementById("reprocess-hint");
const mediaGoneLine = document.getElementById("reprocess-media-gone");
const resendRow = document.getElementById("reprocess-resend-row");
const resendBox = document.getElementById("reprocess-resend");
const errorLine = document.getElementById("reprocess-error");
const titleEl = document.getElementById("reprocess-dialog-title");

const PREVIEW_DEBOUNCE_MS = 250;
// A keepalive request's body may be 64 KB at most; the rest is headroom.
const KEEPALIVE_BODY_MAX = 60 * 1024;
// The server's HEARTBEAT_EVERY; the lock lives EDIT_LOCK_TTL = 120 s.
const HEARTBEAT_MS = 30_000;

// While the form is in the dialog: where it came from and what it held.
let borrowed = null;
// An open in progress (it waits for the form's data).
let opening = false;
// The lock an open is asking for, until the session takes it over or the
// server refuses it: a page that goes away meanwhile gives it back.
let acquiring = null;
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

// The settings to show: an unfinished run is edited in place and starts from
// the settings it will have (`expected`, the lock's answer: a change that
// still waits for the running step is in them, and nowhere else); otherwise
// the recording's current recipe. Prompts are read the way a task's are (a
// list of refs, or the legacy fallback).
function startingOptions(ctx, run, expected) {
  const options = (run ? expected || run.options : ctx.recording && ctx.recording.options) || {};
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
  // Here the settings are the point.
  setTaskSettingsOpen(true);
  document.getElementById("delivery-select-field").after(resendRow);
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
  slot.after(resendRow);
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

function showError(text) {
  errorLine.textContent = text || "";
  errorLine.hidden = !text;
}

// ---- the footer ----

function updateStart() {
  const s = session;
  const allowed = Boolean(
    s && !s.dataFailed && !s.lockRefused && s.preview && !s.preview.error && !s.starting && !s.lockLost && !s.outdated,
  );
  startBtn.disabled = !(allowed && !s.pending && stageSelect.value && !stageSelect.selectedOptions[0]?.disabled);
  // Only a stage is missing: say so. A preview on its way changes nothing yet.
  hintLine.hidden = !(allowed && !stageSelect.value);
  dialog.dataset.previewing = s && s.pending ? "true" : "false";
}

function resetFooter({ resend = true } = {}) {
  for (const option of stageSelect.options) option.disabled = Boolean(option.value);
  stageSelect.value = "";
  resendBox.checked = resend;
  resendRow.hidden = true;
  hintLine.hidden = true;
  mediaGoneLine.hidden = true;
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
  // Not when no stage is left: the error says that the media is gone.
  mediaGoneLine.hidden = !(preview.media_gone && preview.error !== "no_media");
  // The user's own pick while it is still allowed; else the stage of the
  // first change; with nothing changed, only the stage a waiting change starts
  // from. The stage a run stands at is NOT offered: Start would run it again.
  if (s.userPick && selectable.has(s.userPick)) {
    stageSelect.value = s.userPick;
  } else if (preview.first_changed && selectable.has(preview.first_changed)) {
    stageSelect.value = preview.first_changed;
  } else if (s.standsAt && selectable.has(s.standsAt)) {
    stageSelect.value = s.standsAt;
  } else {
    stageSelect.value = "";
  }
  resendRow.hidden = !(Array.isArray(options.delivery) && options.delivery.length);
  // An error that is a sentence (English, for the API) comes with its code.
  showError(preview.error ? reprocessRefusalText(preview.error_code || preview.error) : "");
}

// ---- the preview ----

function schedulePreview() {
  const s = session;
  // Without the form's data, without the lock or once it is lost there is
  // nothing a preview could allow: the message that says why stays.
  if (!s || s.dataFailed || s.lockRefused || s.lockLost || s.outdated) return;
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

async function start() {
  const s = session;
  if (!s || startBtn.disabled) return;
  s.starting = true;
  updateStart();
  showError("");
  const rid = encodeURIComponent(s.ctx.recording.id);
  const body = JSON.stringify({
    options: s.previewed,
    start_stage: stageSelect.value,
    resend: resendBox.checked,
    lock_token: s.lockToken,
    // The settings this dialog was opened on: the server refuses when the run
    // has others by now.
    ...(s.base ? { base: s.base } : {}),
  });
  let answer = null;
  try {
    answer = await api(`/api/recordings/${rid}/reprocess`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
      // A page left right after the click still starts.
      keepalive: new Blob([body]).size <= KEEPALIVE_BODY_MAX,
    });
  } catch (err) {
    s.starting = false;
    const status = apiStatus(err);
    const code = status === 409 || status === 422 ? apiErrorBody(err).code || apiErrorDetail(err) : "";
    if (code === "lock_lost") {
      s.lockLost = true;
      stopHeartbeat(s);
    }
    // The form shows settings the run no longer has: only opening it again
    // helps. The lock stays this dialog's and goes back when it closes.
    // The same once the server kept these changes to apply them later.
    if (code === "settings_changed" || code === "edit_stored") s.outdated = true;
    const message = code ? reprocessRefusalText(code) : t("reprocess.error.failed", { message: apiErrorText(err) });
    if (session !== s) {
      // The dialog was closed meanwhile: the lock goes back now.
      releaseLock(s);
      showToast(message);
      return;
    }
    // A page put away and brought back during the Start stopped it.
    if (s.lockToken && !s.lockLost && !s.beat) startHeartbeat(s);
    showError(message);
    updateStart();
    return;
  }
  // 200 applied, 202 pending the running step: either way the lock is used
  // up (no release, no heartbeat after this). 201: a new run.
  s.consumed = true;
  stopHeartbeat(s);
  const pending = Boolean(answer && answer.pending === true);
  // Closed meanwhile, the dialog may be open again for something else.
  if (session === s) await closeDialog();
  // The key lets a refusal of this change take the line's place (record/live.js).
  if (pending) showToast(t("reprocess.pending_toast"), { key: `edit:${s.run.id}` });
  // The page follows the run: the new one, or the edited one.
  if (typeof s.ctx.refresh === "function") await reread(s.ctx, "a start");
}

// ---- the edit lock ----

function lockPath(s) {
  return `/api/tasks/${encodeURIComponent(s.run.id)}/edit-lock`;
}

// A random UUID (v4). crypto.randomUUID exists only on a secure origin.
function newLockToken() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return hex.replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, "$1-$2-$3-$4-$5");
}

// Take the lock on `run` under a token of the page's own making. Answers the
// lock ({run, lockToken, mode, refusal}): `refusal` is the sentence to show,
// with no token then; `mode` is the run's state as the server found it;
// `expected` the settings it will have, `base` their name, `standsAt` the
// stage to offer and `resend` the waiting change's choice.
async function acquireLock(run) {
  const lock = { run, lockToken: newLockToken(), mode: "", refusal: "" };
  acquiring = lock;
  try {
    const answer = await api(lockPath(lock), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: lock.lockToken }),
    });
    lock.lockToken = answer.token;
    lock.mode = String(answer.mode || "");
    lock.expected = answer.options || null;
    lock.base = answer.base || "";
    lock.standsAt = answer.pending_start_stage || "";
    lock.resend = answer.resend !== false;
  } catch (err) {
    const status = apiStatus(err);
    const code = status === 409 || status === 422 ? apiErrorDetail(err) : "";
    // No answer, or a server error: the server may have taken the lock under
    // the page's token before it failed. Give it back (best effort).
    // (A copy: `released` on the lock itself means the page went away.)
    if ((!status || status >= 500) && !lock.released) releaseLock({ ...lock });
    lock.lockToken = null;
    lock.refusal = code ? reprocessRefusalText(code) : apiErrorText(err);
    acquiring = null;
  }
  return lock;
}

function startHeartbeat(s) {
  s.beat = setInterval(() => void heartbeat(s), HEARTBEAT_MS);
}

function stopHeartbeat(s) {
  clearInterval(s.beat);
  s.beat = null;
}

// Renew the lock. Only the server's lock_lost, or the run being gone (404),
// ends it; a network blip or a server error leaves it to the next beat (the
// lock outlives three misses). While a Start is under way, which uses the lock
// up, neither says anything: the Start's own answer does.
async function heartbeat(s) {
  if (!s.lockToken || s.consumed || s.lockLost || s.released) return;
  try {
    await api(lockPath(s), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: s.lockToken }),
    });
  } catch (err) {
    const gone = apiStatus(err) === 404;
    if (!gone && (apiStatus(err) !== 409 || apiErrorDetail(err) !== "lock_lost")) {
      console.warn("renewing the edit lock failed", err);
      return;
    }
    if (s.starting || s.consumed || s.released) return;
    s.lockLost = true;
    stopHeartbeat(s);
    if (session === s) {
      showError(reprocessRefusalText(gone ? "run_gone" : "lock_lost"));
      updateStart();
    }
  }
}

// Give the lock back, once: nothing changed (a Start would have used it up).
// A lock that was refused, lost or used up is not this dialog's to release,
// nor one a Start under way is using (its refusal releases it).
// `keepalive` lets the request outlive a page that is going away.
function releaseLock(s, { keepalive = false } = {}) {
  stopHeartbeat(s);
  if (!s.lockToken || s.starting || s.consumed || s.lockLost || s.released) return;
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
// the user declines, nothing is opened or locked. A run the page did not know
// to be running asks once the lock says so. A second call while one is open
// (or opening) does nothing.
export async function openReprocessDialog(ctx, { run = null } = {}) {
  if (!dialog || !slot || opening || borrowed) return;
  const asks = Boolean(run) && statusPred.isActive(String(run.status || ""));
  if (asks && !window.confirm(t("reprocess.confirm_running"))) return;
  opening = true;
  let lock = { run, lockToken: null, mode: "", refusal: "" };
  try {
    // Without its prompts and destinations the form would show (and a start
    // would send) settings that drop them: no Start then, only the reason.
    const dataLoaded = (await ensureFormData()) !== false;
    if (run && dataLoaded) lock = await acquireLock(run);
    // The page went away meanwhile and gave the lock back (it is back from
    // the page cache now): there is nothing to edit under.
    if (lock.released) return;
    if (lock.mode === "running" && !asks && !window.confirm(t("reprocess.confirm_running"))) {
      releaseLock(lock);
      return;
    }
    borrowForm();
    const options = startingOptions(ctx, run, lock.expected);
    offerLanguage(options.language);
    applyPresetOptions(options, { tags: false });
    matchPresetToForm();
    session = {
      ctx, run, lockToken: lock.lockToken, seq: 0, timer: null, beat: null, pending: false, preview: null,
      previewed: null, userPick: null, starting: false, lockLost: false, consumed: false,
      released: false, lockRefused: Boolean(lock.refusal), dataFailed: !dataLoaded,
      base: lock.base || "", standsAt: lock.standsAt || "", outdated: false,
    };
    resetFooter({ resend: lock.resend !== false });
    // An unfinished run is edited, not processed again.
    titleEl.dataset.i18n = run ? "reprocess.title_edit" : "reprocess.title";
    titleEl.textContent = t(titleEl.dataset.i18n);
    dialog.showModal();
    if (lock.lockToken) startHeartbeat(session);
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
    releaseLock(session || lock);
    session = null;
    returnForm();
    throw err;
  } finally {
    opening = false;
    acquiring = null;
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

// A tab closed or navigated away while the dialog is open, or while it is
// asking for the lock: the lock goes back with a request that outlives the
// page. Back from the page cache, the dialog no longer holds it and closes.
window.addEventListener("pagehide", () => {
  const held = session || acquiring;
  if (held) releaseLock(held, { keepalive: true });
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
