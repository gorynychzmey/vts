// recording-actions.js — recording actions by id: rename, tags, archive, delete,
// cancel a run, mark seen.
// Classic script: shares the global scope with the files index.html loads before it.
//
// Like the *Confirmed() task actions, these only call the API and return the
// answer; the caller (a library card, the recording page) repaints itself.

// Why the server refused to reprocess, edit or resume a run: its code as a
// sentence. A broken setting dependency comes worded already.
function reprocessRefusalText(code) {
  const key = `reprocess.error.${code}`;
  const text = t(key);
  return text === key ? String(code) : text;
}

// Why the server refused an action on a recording: a code it has a sentence
// for (`reprocess.error.*`), else what apiErrorText makes of the error.
function actionErrorText(err) {
  const code = apiStatus(err) === 409 ? apiErrorDetail(err) : "";
  return code ? reprocessRefusalText(code) : apiErrorText(err);
}

// Give the recording a name of its own. Returns the server's RecordingOut.
async function renameRecording(recordingId, name) {
  return api(`/api/recordings/${encodeURIComponent(recordingId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ display_name: name }),
  });
}

// Replace the recording's tags with `names`. Returns the saved tags.
async function saveRecordingTags(recordingId, names) {
  const answer = await api(`/api/recordings/${encodeURIComponent(recordingId)}/tags`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ names }),
  });
  return tagList(answer);
}

// Archive the recording: its media goes, its text and results stay, and it
// can no longer be reprocessed. False when the user declined. The server
// refuses (409) while a run of it is in progress, or its files are not in
// order; that error is thrown for the caller to show (actionErrorText).
async function archiveRecordingConfirmed(recordingId) {
  if (!window.confirm(t("confirm.archive_recording"))) return false;
  await api(`/api/recordings/${encodeURIComponent(recordingId)}/archive`, { method: "POST" });
  return true;
}

// Delete the recording with every run and result of it. False when the user
// declined or the recording was already gone (a 404 deleted nothing here).
async function deleteRecordingConfirmed(recordingId) {
  if (!window.confirm(t("confirm.delete_recording"))) return false;
  try {
    const outcome = await api(`/api/recordings/${encodeURIComponent(recordingId)}`, { method: "DELETE" });
    return Boolean(outcome && outcome.status === "deleted");
  } catch (err) {
    if (apiStatus(err) === 404) return false;
    throw err;
  }
}

// Cancel a run that is still processing: the run is deleted (the server
// cancels it first and settles the recording's state); what it already
// produced stays with the recording. Answers "deleted", or "deleting" for a
// reprocessing run a worker holds: its delete was accepted, and the worker
// deletes it and announces `deleted` once it lets go; "" when the user
// declined or the run was not found.
async function cancelRunConfirmed(taskId) {
  if (!window.confirm(t("confirm.cancel_processing"))) return "";
  const outcome = await api("/api/tasks", {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ task_ids: [taskId] }),
  });
  const result = String(outcome?.results?.[String(taskId)] || "");
  return result === "deleted" || result === "deleting" ? result : "";
}

// The owner has seen the recording: it stops being New. The server ignores
// it for an admin acting as the owner, for a recording still processing and
// for one whose newest run is still in Processing. Answers {seen_at}.
async function markRecordingSeen(recordingId) {
  return api(`/api/recordings/${encodeURIComponent(recordingId)}/seen`, { method: "POST" });
}
