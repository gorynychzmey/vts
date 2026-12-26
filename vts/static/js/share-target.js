// share-target.js — share target and notification clicks from the service worker.
// ES module: bootstrap.js imports it. It uses the classic scripts' globals
// addStagedFiles and syncSourceType.

// ---------- Share target: pending file handoff from service worker ----------

export async function applyPendingSharedFileIfAny() {
  const params = new URLSearchParams(window.location.search);
  if (params.get("share_pending") !== "file") return;
  // Drop the marker immediately so a reload doesn't retry.
  const clean = window.location.pathname + window.location.hash;
  window.history.replaceState({}, "", clean);
  try {
    const resp = await fetch("/_share_inbox");
    if (!resp.ok) return;
    const filenameHeader = resp.headers.get("X-Share-Filename") || "";
    const filename = filenameHeader ? decodeURIComponent(filenameHeader) : "shared";
    const blob = await resp.blob();
    const file = new File([blob], filename, { type: blob.type || "application/octet-stream" });
    const fileInput = document.getElementById("file-input");
    const fileRadio = document.getElementById("source-type-file");
    if (fileRadio && !fileRadio.checked) {
      fileRadio.checked = true;
      syncSourceType();
    }
    // Go through addStagedFiles, not fileInput.files. Since multi-file upload
    // landed, `stagedFiles` is the source of truth and the visible list is
    // built from it — writing the hidden input straight put the file where
    // nothing reads it, so the form switched to File mode with an empty list,
    // which is exactly how the Android share looked: accepted, then nothing.
    addStagedFiles([file]);
    if (fileInput) fileInput.focus();
  } catch (err) {
    console.warn("shared file handoff failed", err);
  }
}

// ---------- Notification click from SW ----------

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.addEventListener("message", (event) => {
    const msg = event.data || {};
    if (msg.type === "notification_click" && msg.task_id) {
      const row = document.querySelector(`[data-task-id="${msg.task_id}"]`);
      if (row) {
        row.scrollIntoView({ behavior: "smooth", block: "center" });
        row.classList.add("flash");
        setTimeout(() => row.classList.remove("flash"), 2000);
      }
    }
  });
}

function extractUrlFromSharePayload() {
  // Android share sheets (especially YouTube) often deliver the URL inside
  // `text` rather than `url`. Scan all forwarded fields and pick the first
  // http(s) URL we find.
  const params = new URLSearchParams(window.location.search);
  const candidates = [
    params.get("share_url"),
    params.get("share_text"),
    params.get("share_title"),
  ].filter((v) => typeof v === "string" && v.length > 0);
  for (const candidate of candidates) {
    const match = candidate.match(/https?:\/\/\S+/);
    if (match) return match[0];
  }
  return null;
}

export function applySharedUrlIfAny() {
  const shared = extractUrlFromSharePayload();
  if (!shared) return;
  const urlInput = document.getElementById("url");
  const urlRadio = document.getElementById("source-type-url");
  if (urlRadio && !urlRadio.checked) {
    urlRadio.checked = true;
    syncSourceType();
  }
  if (urlInput) {
    urlInput.value = shared;
    urlInput.focus();
  }
  // Clean the query string so reloads don't keep re-applying it.
  const clean = window.location.pathname + window.location.hash;
  window.history.replaceState({}, "", clean);
}
