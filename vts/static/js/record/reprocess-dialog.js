// record/reprocess-dialog.js — "Process again": a recording's settings, to
// run it again or to change an unfinished run (vts-6ybt).
// ES module. It uses the classic scripts' globals: ensureFormData,
// applyPresetOptions, matchPresetToForm, composerSnapshot, restoreComposer,
// selectedPromptRefs, setPromptPopoverOpen and closePresetMenu — all defined
// by the time a module runs.
//
// The settings panel IS the new-task form: #task-form itself moves into the
// dialog's slot and is marked .reprocess-mode, which hides what belongs to a
// new task only (the URL row, the file input, the tags row, the submit
// button). On close it goes back where it was, with the values it had, so the
// list's form is untouched whichever page this tab shows next.

const dialog = document.getElementById("reprocess-dialog");
const slot = document.getElementById("reprocess-form-slot");

// While the form is in the dialog: where it came from and what it held.
let borrowed = null;
// An open in progress (it waits for the form's data).
let opening = false;

function taskForm() {
  return document.getElementById("task-form");
}

// The settings to show: an unfinished run is edited in place and starts
// from its own options; otherwise the recording's current recipe. Prompts
// are read the way a task's are (a list of refs, or the legacy fallback).
function startingOptions(ctx, run) {
  const options = (run ? run.options : ctx.recording && ctx.recording.options) || {};
  return { ...options, prompts: selectedPromptRefs(options) };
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
}

// Open the dialog for `ctx.recording`, or for the unfinished `run` it shows.
// A second call while one is open (or opening) does nothing.
export async function openReprocessDialog(ctx, { run = null } = {}) {
  if (!dialog || !slot || opening || borrowed) return;
  opening = true;
  try {
    await ensureFormData();
    borrowForm();
    applyPresetOptions(startingOptions(ctx, run), { tags: false });
    matchPresetToForm();
    dialog.showModal();
  } catch (err) {
    returnForm();
    throw err;
  } finally {
    opening = false;
  }
}

// Escape, the close button and close() all end here.
dialog?.addEventListener("close", returnForm);

document.getElementById("reprocess-close-btn")?.addEventListener("click", () => dialog.close());

// The form's own submit creates a new task; from inside the dialog it must
// never run. Captured here, before the event reaches the form.
dialog?.addEventListener("submit", (event) => {
  event.preventDefault();
  event.stopPropagation();
}, true);
