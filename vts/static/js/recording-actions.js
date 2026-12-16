// recording-actions.js — recording actions by id: rename, tags, archive, delete,
// cancel a run, mark seen.
// Classic script: shares the global scope with the files index.html loads before it.
//
// Like the *Confirmed() task actions, these only call the API and return the
// answer; the caller (a library card, the recording page) repaints itself.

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
// refuses (409) while a run of it is in progress; that error is thrown for
// the caller to show (apiErrorText reads the server's reason).
async function archiveRecordingConfirmed(recordingId) {
  if (!window.confirm(t("confirm.archive_recording"))) return false;
  await api(`/api/recordings/${encodeURIComponent(recordingId)}/archive`, { method: "POST" });
  return true;
}

// Delete the recording with every run and result of it. True only when the
// server answered "deleted"; a 404 (already gone) deleted nothing here.
async function deleteRecordingConfirmed(recordingId) {
  if (!window.confirm(t("confirm.delete_recording"))) return false;
  try {
    const outcome = await api(`/api/recordings/${encodeURIComponent(recordingId)}`, { method: "DELETE" });
    return outcome?.status === "deleted";
  } catch (err) {
    if (apiStatus(err) === 404) return false;
    throw err;
  }
}

// Cancel a run that is still processing: the run is deleted (the server
// cancels it first and settles the recording's state); what it already
// produced stays with the recording. True when the run was deleted, or, for a
// reprocessing run a worker holds, when its delete was accepted ("deleting"):
// the worker deletes it and announces `deleted` once it lets go.
async function cancelRunConfirmed(taskId) {
  if (!window.confirm(t("confirm.cancel_processing"))) return false;
  const outcome = await api("/api/tasks", {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ task_ids: [taskId] }),
  });
  const result = outcome?.results?.[String(taskId)];
  return result === "deleted" || result === "deleting";
}

// The owner has seen the recording: it stops being New. The server ignores
// it for an admin acting as the owner, for a recording still processing and
// for one whose newest run is still in Processing. Answers {seen_at}.
async function markRecordingSeen(recordingId) {
  return api(`/api/recordings/${encodeURIComponent(recordingId)}/seen`, { method: "POST" });
}
