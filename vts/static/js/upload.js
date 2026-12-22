// upload.js — chunked and single-shot uploads with progress.
// Classic script: shares the global scope with the files index.html loads before it.

// The user was switched while a send was under way. Every request is made in
// the name of whoever is selected when it goes out, so none may follow.
class UserSwitched extends Error {}

// `gate` (task-form.js) tells whose form, and so whose send, this is.
function stopIfSwitched(gate) {
  if (gate !== composerGate) throw new UserSwitched();
}

// Puts the send button and the toast back to rest: when an upload ends, and at
// a user switch, after which the old upload has no say over them.
function releaseUploadUi() {
  const btn = document.getElementById("submit-btn");
  const icon = btn && btn.querySelector(".submit-icon");
  const ring = btn && btn.querySelector(".submit-progress");
  const fill = ring && ring.querySelector(".submit-progress-fill");
  if (btn) btn.disabled = false;
  if (icon) icon.classList.remove("hidden");
  if (ring) ring.classList.add("hidden");
  if (fill) fill.style.strokeDashoffset = 56.55;
  // Also on failure: an aborted upload must not leave the toast pinned to the
  // corner forever.
  uploadToast.stop();
}

// The pauses before trying a part again when the server holds no more of the
// file than before: 90 s in all, so that a short network outage passes.
const CHUNK_RETRY_PAUSES_MS = [1000, 2000, 4000, 8000, 15000, 30000, 30000];

// Whether an error may be gone on the next try: no answer, or the server's own.
function isPassingError(err) {
  const status = apiStatus(err);
  return !status || status >= 500 || status === 408 || status === 429;
}

// Sends one file of an upload session in chunks. `index` is the file's place in
// a set, null for a single file; `onOffset` gets what the server holds.
async function sendFileChunks(gate, file, uploadId, index, chunkSize, onOffset) {
  const headers = { "X-Forwarded-User": state.authUser };
  let offset = 0;
  let furthest = 0;
  let stalled = 0;
  while (offset < file.size) {
    const slice = file.slice(offset, Math.min(offset + chunkSize, file.size));
    const buf = await slice.arrayBuffer();
    stopIfSwitched(gate);
    let failure = null;
    try {
      const at = index === null ? "" : `&index=${index}`;
      const resp = await api(`/api/uploads/${uploadId}?offset=${offset}${at}`, {
        method: "PATCH",
        body: buf,
        headers: { ...headers, "Content-Type": "application/offset+octet-stream" },
      });
      offset = resp.received;
    } catch (err) {
      failure = err;
      stopIfSwitched(gate);
      // On offset conflict or transient error, re-sync from the server.
      try {
        const at = index === null ? "" : `?index=${index}`;
        offset = (await api(`/api/uploads/${uploadId}/offset${at}`, { headers })).received;
      } catch (offsetErr) {
        if (!isPassingError(offsetErr)) throw offsetErr;
      }
    }
    stopIfSwitched(gate);
    onOffset(offset);
    if (offset > furthest) {
      furthest = offset;
      stalled = 0;
    } else {
      if (stalled >= CHUNK_RETRY_PAUSES_MS.length) throw failure || new Error(t("error.network"));
      const pause = new Promise((resolve) => setTimeout(resolve, CHUNK_RETRY_PAUSES_MS[stalled]));
      await Promise.race([pause, gate.left]);
      stalled += 1;
      stopIfSwitched(gate);
    }
  }
}

function uploadFileWithProgress(gate, fd, fileName) {
  const btn = document.getElementById("submit-btn");
  const icon = btn && btn.querySelector(".submit-icon");
  const ring = btn && btn.querySelector(".submit-progress");
  const fill = ring && ring.querySelector(".submit-progress-fill");
  const circumference = 56.55;

  if (btn) btn.disabled = true;
  if (icon) icon.classList.add("hidden");
  if (ring) ring.classList.remove("hidden");
  if (fill) fill.style.strokeDashoffset = circumference;
  uploadToast.start(1);
  uploadToast.setCurrentFile(fileName || "");

  function setProgress(ratio) {
    if (gate !== composerGate) return;
    if (fill) fill.style.strokeDashoffset = circumference * (1 - ratio);
    // Single file: the files bar is hidden by `.single`, so the byte progress
    // goes on the per-file bar under the filename.
    uploadToast.setChunks(ratio);
  }

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", buildPath("/api/tasks/upload"));
    xhr.setRequestHeader("X-Forwarded-User", state.authUser);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) setProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      setProgress(1);
      if (xhr.status >= 200 && xhr.status < 300) {
        let task = null;
        try { task = JSON.parse(xhr.responseText); } catch (_) {}
        resolve(task);
      } else {
        let msg = `HTTP ${xhr.status}`;
        try { msg = JSON.parse(xhr.responseText)?.detail || msg; } catch (_) {}
        reject(new Error(msg));
      }
    };
    xhr.onerror = () => reject(new Error(t("error.network")));
    xhr.send(fd);
  }).finally(() => {
    if (gate === composerGate) releaseUploadUi();
  });
}

async function uploadFileChunked(gate, file, fields) {
  const btn = document.getElementById("submit-btn");
  const icon = btn && btn.querySelector(".submit-icon");
  const ring = btn && btn.querySelector(".submit-progress");
  const fill = ring && ring.querySelector(".submit-progress-fill");
  const circumference = 56.55;
  const setProgress = (r) => {
    if (gate !== composerGate) return;
    if (fill) fill.style.strokeDashoffset = circumference * (1 - r);
    // One file: the files bar is hidden by `.single`; the byte progress goes
    // on the per-file bar under the filename.
    uploadToast.setChunks(r);
  };
  // Declared out here so the catch below can release the ownIds claim.
  let uploadId = null;

  if (btn) btn.disabled = true;
  if (icon) icon.classList.add("hidden");
  if (ring) ring.classList.remove("hidden");
  uploadToast.start(1);
  uploadToast.setCurrentFile(file.name);
  setProgress(0); // determinate from the start

  try {
    const init = await api("/api/uploads/init", {
      method: "POST",
      body: JSON.stringify({
        filename: file.name,
        total_size: file.size,
        language: fields.language || null,
        audio_only: fields.audio_only,
        transcript: fields.transcript,
        diarize: fields.diarize,
        speaker_no_manual_stop: fields.speaker_no_manual_stop,
        prompts: fields.prompts,
        delivery: fields.delivery,
        display_name: fields.display_name || null,
        tags: fields.tags || [],
      }),
      headers: {
        "Content-Type": "application/json",
        "X-Forwarded-User": state.authUser,
      },
    });
    stopIfSwitched(gate);
    uploadId = init.upload_id;
    // The finalize endpoint creates the task with task_id = upload_id, so we
    // know our own task's id before it exists. Claim it now: uploading the
    // chunks can take minutes, and the server publishes task_status before
    // returning the finalize response, so the SSE event would otherwise
    // announce this tab's own upload as somebody else's new task (vts-3iw).
    state.taskPaging.ownIds.add(uploadId);
    const chunkSize = init.chunk_size || 8388608;
    await sendFileChunks(gate, file, uploadId, null, chunkSize, (offset) => setProgress(offset / file.size));
    // Return the created task: the caller prepends it straight onto the list.
    // Discarding it left `created` null, so the chunked path fell through to
    // loadFirstPage() and the SSE task_status event — which arrives first —
    // flagged the user's own upload as "new tasks (1)" instead of showing the
    // card (vts-3iw). The single-shot path already returned its task.
    const task = await api(`/api/uploads/${uploadId}/finalize`, {
      method: "POST",
      headers: { "X-Forwarded-User": state.authUser },
    });
    setProgress(1);
    return task;
  } catch (err) {
    // Release the claim made at init: with no task to render, nothing else
    // would ever drop it (vts-3iw).
    if (uploadId) state.taskPaging.ownIds.delete(uploadId);
    throw err;
  } finally {
    if (gate === composerGate) releaseUploadUi();
  }
}

async function uploadFilesChunked(gate, files, fields) {
  const btn = document.getElementById("submit-btn");
  const icon = btn && btn.querySelector(".submit-icon");
  const ring = btn && btn.querySelector(".submit-progress");
  const fill = ring && ring.querySelector(".submit-progress-fill");
  const circumference = 56.55;
  // Aggregate progress: sum of bytes sent across the whole set over the sum
  // of all file sizes, so the ring advances monotonically across files
  // instead of restarting at 0 each time a file finishes (vts-vm0).
  const grandTotal = files.reduce((sum, f) => sum + f.size, 0);
  let sentBefore = 0; // bytes confirmed sent for files completed so far
  const setProgress = (r) => { if (fill && gate === composerGate) fill.style.strokeDashoffset = circumference * (1 - r); };
  // The toast's two bars. `done` is how many files are fully sent; the top bar
  // still advances by BYTES, so it keeps moving through a single large file
  // instead of freezing between whole-file steps.
  const setToast = (index, fileOffset, fileSize) => {
    uploadToast.setFiles(index, grandTotal ? (sentBefore + fileOffset) / grandTotal : 1);
    uploadToast.setChunks(fileSize ? fileOffset / fileSize : 1);
  };
  // Declared out here so the catch below can release the ownIds claim.
  let uploadId = null;

  if (btn) btn.disabled = true;
  if (icon) icon.classList.add("hidden");
  if (ring) ring.classList.remove("hidden");
  uploadToast.start(files.length);
  setProgress(0); // determinate from the start

  try {
    const init = await api("/api/uploads/init", {
      method: "POST",
      body: JSON.stringify({
        files: files.map((f) => ({
          filename: f.name,
          total_size: f.size,
          last_modified: f.lastModified || null,
        })),
        order: fields.order,
        language: fields.language || null,
        audio_only: fields.audio_only,
        transcript: fields.transcript,
        diarize: fields.diarize,
        speaker_no_manual_stop: fields.speaker_no_manual_stop,
        prompts: fields.prompts,
        delivery: fields.delivery,
        display_name: fields.display_name || null,
        tags: fields.tags || [],
      }),
      headers: {
        "Content-Type": "application/json",
        "X-Forwarded-User": state.authUser,
      },
    });
    stopIfSwitched(gate);
    uploadId = init.upload_id;
    // Same "claim before the SSE event can arrive" reasoning as the
    // single-file chunked path above (vts-3iw / vts-vm0).
    state.taskPaging.ownIds.add(uploadId);
    const chunkSize = init.chunk_size || 8388608;

    for (let index = 0; index < files.length; index += 1) {
      const file = files[index];
      uploadToast.setCurrentFile(file.name);
      setToast(index, 0, file.size);
      await sendFileChunks(gate, file, uploadId, index, chunkSize, (offset) => {
        setProgress(grandTotal ? (sentBefore + offset) / grandTotal : 1);
        setToast(index, offset, file.size);
      });
      sentBefore += file.size;
      // Whole file done: reflect it in the "N of M" counter right away.
      uploadToast.setFiles(index + 1, grandTotal ? sentBefore / grandTotal : 1);
    }

    // Return the created task: the caller prepends it straight onto the list,
    // same as the single-file chunked path (vts-3iw).
    const task = await api(`/api/uploads/${uploadId}/finalize`, {
      method: "POST",
      headers: { "X-Forwarded-User": state.authUser },
    });
    setProgress(1);
    return task;
  } catch (err) {
    // Release the claim made at init: with no task to render, nothing else
    // would ever drop it (vts-3iw).
    if (uploadId) state.taskPaging.ownIds.delete(uploadId);
    throw err;
  } finally {
    if (gate === composerGate) releaseUploadUi();
  }
}

