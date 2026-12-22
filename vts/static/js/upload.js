// upload.js — chunked and single-shot uploads with progress.
// Classic script: shares the global scope with the files index.html loads before it.

function uploadFileWithProgress(fd, fileName) {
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
    if (btn) btn.disabled = false;
    if (icon) icon.classList.remove("hidden");
    if (ring) ring.classList.add("hidden");
    if (fill) fill.style.strokeDashoffset = circumference;
    uploadToast.stop();
  });
}

async function uploadFileChunked(file, fields) {
  const btn = document.getElementById("submit-btn");
  const icon = btn && btn.querySelector(".submit-icon");
  const ring = btn && btn.querySelector(".submit-progress");
  const fill = ring && ring.querySelector(".submit-progress-fill");
  const circumference = 56.55;
  const setProgress = (r) => {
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
    uploadId = init.upload_id;
    // The finalize endpoint creates the task with task_id = upload_id, so we
    // know our own task's id before it exists. Claim it now: uploading the
    // chunks can take minutes, and the server publishes task_status before
    // returning the finalize response, so the SSE event would otherwise
    // announce this tab's own upload as somebody else's new task (vts-3iw).
    state.taskPaging.ownIds.add(uploadId);
    const chunkSize = init.chunk_size || 8388608;
    let offset = 0;
    while (offset < file.size) {
      const slice = file.slice(offset, Math.min(offset + chunkSize, file.size));
      const buf = await slice.arrayBuffer();
      let resp;
      try {
        resp = await api(`/api/uploads/${uploadId}?offset=${offset}`, {
          method: "PATCH",
          body: buf,
          headers: {
            "Content-Type": "application/offset+octet-stream",
            "X-Forwarded-User": state.authUser,
          },
        });
      } catch (err) {
        // On offset conflict or transient error, re-sync from the server.
        const off = await api(`/api/uploads/${uploadId}/offset`, {
          headers: { "X-Forwarded-User": state.authUser },
        });
        offset = off.received;
        setProgress(offset / file.size);
        continue;
      }
      offset = resp.received;
      setProgress(offset / file.size);
    }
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
    if (btn) btn.disabled = false;
    if (icon) icon.classList.remove("hidden");
    if (ring) ring.classList.add("hidden");
    // finally, not the success path: a failed or aborted upload must not leave
    // the toast pinned to the corner forever.
    uploadToast.stop();
  }
}

async function uploadFilesChunked(files, fields) {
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
  const setProgress = (r) => { if (fill) fill.style.strokeDashoffset = circumference * (1 - r); };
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
    uploadId = init.upload_id;
    // Same "claim before the SSE event can arrive" reasoning as the
    // single-file chunked path above (vts-3iw / vts-vm0).
    state.taskPaging.ownIds.add(uploadId);
    const chunkSize = init.chunk_size || 8388608;

    for (let index = 0; index < files.length; index += 1) {
      const file = files[index];
      let offset = 0;
      uploadToast.setCurrentFile(file.name);
      setToast(index, 0, file.size);
      while (offset < file.size) {
        const slice = file.slice(offset, Math.min(offset + chunkSize, file.size));
        const buf = await slice.arrayBuffer();
        let resp;
        try {
          resp = await api(`/api/uploads/${uploadId}?offset=${offset}&index=${index}`, {
            method: "PATCH",
            body: buf,
            headers: {
              "Content-Type": "application/offset+octet-stream",
              "X-Forwarded-User": state.authUser,
            },
          });
        } catch (err) {
          // On offset conflict or transient error, re-sync from the server.
          const off = await api(`/api/uploads/${uploadId}/offset?index=${index}`, {
            headers: { "X-Forwarded-User": state.authUser },
          });
          offset = off.received;
          setProgress(grandTotal ? (sentBefore + offset) / grandTotal : 1);
          setToast(index, offset, file.size);
          continue;
        }
        offset = resp.received;
        setProgress(grandTotal ? (sentBefore + offset) / grandTotal : 1);
        setToast(index, offset, file.size);
      }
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
    if (btn) btn.disabled = false;
    if (icon) icon.classList.remove("hidden");
    if (ring) ring.classList.add("hidden");
    // finally, not the success path: a failed or aborted upload must not leave
    // the toast pinned to the corner forever.
    uploadToast.stop();
  }
}

