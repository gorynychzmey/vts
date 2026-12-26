// task-submit.js — new-task form errors and submission.
// Classic script: shares the global scope with the files index.html loads before it.

const taskFormError = document.getElementById("task-form-error");

function showTaskFormError(message) {
  if (!taskFormError) return;
  taskFormError.textContent = message;
  taskFormError.classList.remove("hidden");
}

function clearTaskFormError() {
  if (!taskFormError) return;
  taskFormError.textContent = "";
  taskFormError.classList.add("hidden");
}

// Chrome throws these DOMExceptions when a File selected earlier can no longer
// be read: the file was modified/moved/deleted after selection, or it is an
// unsynced cloud placeholder (OneDrive/Google Drive "files on demand").
function isFileReadError(err) {
  return err instanceof DOMException
    && ["NotReadableError", "NotFoundError", "SecurityError"].includes(err.name);
}

const taskFormStatus = document.getElementById("task-form-status");
// How long a link may wait for its task: far more than creating one takes.
const TASK_ANSWER_LIMIT_MS = 120000;

// `what`: the text key of what is going on, "" when nothing is.
function showSubmitState(what) {
  const button = document.getElementById("submit-btn");
  button?.classList.toggle("is-waiting", Boolean(what));
  button?.setAttribute("aria-busy", String(Boolean(what)));
  if (!taskFormStatus) return;
  taskFormStatus.textContent = what ? t(what) : "";
  taskFormStatus.classList.toggle("hidden", !what);
}

// Waits for `promise` (what the form is still loading); says so, and that the
// press is dropped when the user was switched meanwhile.
async function waitBeforeSending(gate, promise) {
  showSubmitState("new_task.waiting");
  if (await waitForComposer(gate, promise)) return true;
  showTaskFormError(t("new_task.load_switched"));
  return false;
}

// Whether a press may send now. Before the form's data has arrived it waits
// for it; when some of it could not be read, the first press only says what,
// and the next one sends without it.
async function formReadyToSend(gate) {
  let waited = false;
  if (!gate.done) {
    waited = true;
    if (!(await waitBeforeSending(gate, gate.promise))) return false;
    // It took too long: what has not arrived counts as missing.
    if (!gate.done) gate.settle();
  }
  // Without them every file goes out in one piece, as when reading them fails.
  // The limit is spent on them once, not on every file.
  if (getSourceType() === "file" && !uploadConfig && !gate.uploadConfigAwaited) {
    waited = true;
    if (!(await waitBeforeSending(gate, uploadConfigLoad || loadUploadConfig()))) return false;
    gate.uploadConfigAwaited = true;
  }
  // The person may have edited the form while it waited.
  if (waited && !form.reportValidity()) return false;
  if (!gate.missing.length || gate.told) return true;
  gate.told = true;
  // The reason names settings: they are not to be hidden behind it.
  setTaskSettingsOpen(true);
  const what = gate.missing.map((key) => t(`new_task.missing.${key}`)).join(", ");
  showTaskFormError(t("new_task.load_failed", { what, button: t("action.create") }));
  return false;
}

async function createTask(event) {
  event.preventDefault();
  // In the reprocess dialog the form holds a recording's settings; it never
  // creates a task from there (record/reprocess-dialog.js also stops it).
  if (form.classList.contains("reprocess-mode")) return;
  // From a press until the task is made or has failed, a second press does
  // nothing: it would make a second task. The mark is the gate's, so another
  // user's form is free.
  const gate = composerGate;
  if (gate.busy) return;
  gate.busy = true;
  clearTaskFormError();
  try {
    if (await formReadyToSend(gate)) await sendTask(gate);
  } finally {
    gate.busy = false;
    if (gate === composerGate) showSubmitState("");
  }
}

// Creates the task from a link. With no answer the task may exist all the same.
async function postTask(payload) {
  const abort = new AbortController();
  const limit = setTimeout(() => abort.abort(), TASK_ANSWER_LIMIT_MS);
  try {
    return await api("/api/tasks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: abort.signal,
    });
  } finally {
    clearTimeout(limit);
  }
}

// After a user switch: what has gone out leaves the form, so that the next
// press does not send it again. What was changed meanwhile stays.
function dropWhatWasSent({ url, files }) {
  if (!files) {
    if (form.url.value === url) form.url.value = "";
    return;
  }
  const fileInput = document.getElementById("file-input");
  const listed = stagedFiles.length ? stagedFiles : Array.from(fileInput?.files || []);
  if (listed.length !== files.length || !files.every((file) => listed.includes(file))) return;
  clearStagedFiles();
  if (fileInput) fileInput.value = "";
}

// The server's refusals name the option at fault in words ("diarize requires
// transcript", "unknown prompt: …", "Unknown delivery target: …").
function refusalNamesASetting(err) {
  // The single-request upload carries the status beside the message.
  return (err.status || apiStatus(err)) === 422
    && /prompt|diariz|speaker|transcript|deliver|language|audio_only|\btags?\b/i.test(apiErrorDetail(err));
}

// Sends what the form holds. `gate` tells whose form that is.
async function sendTask(gate) {
  showSubmitState("new_task.sending");
  const isFile = getSourceType() === "file";
  const fileInput = document.getElementById("file-input");
  let created = null;
  let sent = null;
  // Typed but not yet a chip still counts: the user saw it in the field.
  if (formTagField) formTagField.commitPending();
  const tags = formTagField ? formTagField.getNames() : [];
  // Without a transcript the API rejects prompts, diarize and
  // speaker_no_manual_stop ("prompts require transcript"). The form keeps those
  // values in its dimmed controls (clearing them would mark a preset dirty,
  // vts-86k), so drop them here, at the boundary (vts-8tjk).
  const withTranscript = form.transcript.checked;
  // Prompts that were never read are left out, not sent as "none": the server
  // then makes its standard summary.
  let prompts = [];
  if (withTranscript) prompts = promptsLoadedOk ? getSelectedPrompts() : undefined;
  const diarize = withTranscript && form.diarize.checked;
  const speakerNoManualStop = diarize && form.speaker_no_manual_stop.checked;
  try {
    if (isFile && fileInput) {
      const selected = stagedFiles.length ? stagedFiles.slice() : Array.from(fileInput.files || []);
      if (!selected.length) {
        showTaskFormError(t("upload.file_unreadable"));
        return;
      }
      // Probe one byte of each before starting: a stale file reference fails
      // here with a clear message instead of mid-upload (covers the
      // single-shot XHR path, which reads the file natively and only reports
      // a generic network error).
      for (const file of selected) {
        await file.slice(0, 1).arrayBuffer();
        stopIfSwitched(gate);
      }
      sent = { files: selected };
      // audio_only is a yt-dlp download hint: DownloadStep skips the download
      // entirely for an uploaded file, so the flag is meaningless here. Drop it
      // at the boundary rather than clearing the control — the form keeps the
      // user's choice for presets and for switching back to a URL source.
      const fields = {
        language: form.language.value || "",
        audio_only: false,
        transcript: form.transcript.checked,
        diarize,
        speaker_no_manual_stop: speakerNoManualStop,
        prompts: prompts === undefined ? undefined : JSON.stringify(prompts),
        delivery: JSON.stringify(selectedDeliveryRefs(deliverySelect)),
        display_name: "",
        // An array, unlike prompts/delivery above: /api/uploads/init takes a
        // real list; only the multipart form below needs it encoded.
        tags,
      };
      if (selected.length > 1) {
        // A set of 2+ files is always a multi-file recording: upload it as
        // one session with per-file chunking (vts-vm0). Only a single
        // selection takes the existing single-shot/chunked-by-threshold path.
        // `files` are sent as listed; `order` says to join them that way.
        if (stagedOrderByHand) fields.order = selected.map((_, index) => index);
        created = await uploadFilesChunked(gate, selected, fields);
      } else {
        const file = selected[0];
        const threshold = uploadConfig && Number.isFinite(uploadConfig.chunked_threshold_bytes)
          ? uploadConfig.chunked_threshold_bytes
          : Infinity; // no config -> always single-shot (unchanged behavior)
        if (file.size > threshold) {
          created = await uploadFileChunked(gate, file, fields);
        } else {
          const fd = new FormData();
          fd.append("file", file);
          if (fields.language) fd.append("language", fields.language);
          fd.append("audio_only", fields.audio_only ? "true" : "false");
          fd.append("transcript", fields.transcript ? "true" : "false");
          fd.append("diarize", fields.diarize ? "true" : "false");
          fd.append("speaker_no_manual_stop", fields.speaker_no_manual_stop ? "true" : "false");
          if (fields.prompts !== undefined) fd.append("prompts", fields.prompts);
          fd.append("delivery", fields.delivery);
          fd.append("tags", JSON.stringify(fields.tags));
          created = await uploadFileWithProgress(gate, fd, file.name);
        }
      }
    } else {
      const payload = {
        url: form.url.value,
        language: form.language.value || null,
        audio_only: form.audio_only.checked,
        transcript: form.transcript.checked,
        diarize,
        speaker_no_manual_stop: speakerNoManualStop,
        prompts,
        delivery: selectedDeliveryRefs(deliverySelect),
        tags,
      };
      sent = { url: payload.url };
      created = await postTask(payload);
    }
  } catch (err) {
    if (err instanceof UserSwitched) {
      showTaskFormError(t("new_task.load_switched"));
    } else if (err.name === "AbortError") {
      showTaskFormError(t("upload.no_answer", { button: t("action.create") }));
    } else if (isFileReadError(err)) {
      // After a switch the files in the form may be others.
      if (gate === composerGate) {
        if (fileInput) fileInput.value = "";
        clearStagedFiles();
      }
      showTaskFormError(t("upload.file_unreadable"));
    } else {
      showTaskFormError(t("upload.failed", { message: apiErrorText(err) }));
      if (gate === composerGate && refusalNamesASetting(err)) setTaskSettingsOpen(true);
    }
    return;
  }
  // The user was switched meanwhile: the form and the lists are another's now.
  if (gate !== composerGate) {
    dropWhatWasSent(sent);
    return;
  }
  // Asked before the pickers are built anew, which drops their focus.
  const focusWasInSettings = taskSettings.contains(document.activeElement);
  form.reset();
  const presetPicked = composerTouched.has("preset");
  composerTouched.clear();
  if (presetPicked) composerTouched.add("preset");
  composerGate.told = false;
  clearStagedFiles();
  form.transcript.checked = true;
  resetPromptSelection();
  resetDeliverySelection();
  resetFormTags();
  // The pill goes on naming the preset, so the next task gets its settings and
  // not the bare defaults (vts-8qlj).
  if (selectedPresetRef) applyPresetById(selectedPresetRef);
  // The create may have made new tags; suggestions should know them.
  void loadTags();
  syncSummaryToggle();
  syncSourceType();
  setTaskSettingsOpen(false);
  if (focusWasInSettings) taskSettingsToggle.focus({ preventScroll: true });
  if (created && created.id) {
    // Claim it before rendering, so a task_status event still in flight for
    // this task cannot flag it as new (vts-3iw).
    state.taskPaging.ownIds.add(String(created.id));
    // A newly submitted task can fall outside the active filter; showing it
    // anyway would put a row in the list that a reload then removes.
    if (typeof taskMatchesFilters !== "function" || taskMatchesFilters(created)) {
      prependTaskCard(created);
    }
    updateHeadTail();
    forgetOwnTask(created.id);
    void reconcileCreatedTask(String(created.id));
    void refreshQueuePositions();
  } else {
    await loadFirstPage();
  }
}

// Here, in a classic script, so that it is there as early as the form can be
// used: without it a submit reloads the page.
form.addEventListener("submit", createTask);

function syncSummaryToggle() {
  const disabled = !form.transcript.checked;
  // Language only feeds the transcription/summarization steps, which do not run
  // without a transcript. Dim it alongside the prompts so the dependency reads,
  // but never clear the value: currentFormOptions() reads it, so clearing would
  // mark a preset dirty and let a later save overwrite it (see vts-86k).
  const languageControl = document.getElementById("language-control");
  if (languageControl) {
    languageControl.classList.toggle("disabled", disabled);
  }
  form.language.disabled = disabled;
  // Diarization labels transcript segments, so it cannot run without one — the
  // API rejects that pair outright ("diarize requires transcript"). Dim it like
  // the language control, and for the same reason never clear the checkbox:
  // currentFormOptions() reads it, so clearing would mark a preset dirty (vts-86k).
  const diarizePill = document.getElementById("diarize-pill");
  if (diarizePill) {
    diarizePill.classList.toggle("disabled", disabled);
  }
  form.diarize.disabled = disabled;
  syncSpeakerNoManualStopToggle();
  if (!promptSelect) {
    return;
  }
  promptSelect.classList.toggle("disabled", disabled);
  const toggle = promptSelect.querySelector(".prompt-select-toggle");
  if (toggle) {
    toggle.disabled = disabled;
  }
  promptSelect.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
    cb.disabled = disabled;
  });
  if (disabled) {
    setPromptPopoverOpen(promptSelect, false);
  }
}

