// recording-actions.js — recording actions by id: rename, tags.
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
