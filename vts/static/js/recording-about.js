// recording-about.js — About dialog of a recording.
// Classic script: shares the global scope with the files index.html loads before it.

// ---------- About a recording ----------
//
// The task dialog answers "how did this run go" — pipeline steps, timings,
// restart history. A recording has none of that and should not pretend to. This
// answers "what is this recording": its own metadata, what survives on disk,
// and how much text there is.

const recordingAboutDialog = document.getElementById("recording-about-dialog");
const recordingAboutTitle = document.getElementById("recording-about-title");
const recordingAboutGrid = document.getElementById("recording-about-grid");

document.getElementById("recording-about-close-btn")
  ?.addEventListener("click", () => recordingAboutDialog?.close());

function aboutRow(label, value) {
  const row = document.createElement("div");
  row.className = "about-row";
  const l = document.createElement("span");
  l.className = "about-label";
  l.textContent = label;
  const v = document.createElement("span");
  v.className = "about-value mono";
  v.textContent = value;
  row.append(l, v);
  return row;
}

async function openRecordingAboutDialog(recording) {
  if (!recordingAboutDialog || !recordingAboutGrid) return;
  recordingAboutGrid.textContent = "";
  if (recordingAboutTitle) {
    recordingAboutTitle.textContent =
      displayNameFor(recording.title, recording.source_url) || t("library.no_title");
  }

  const dash = "—";
  const rows = [
    [t("about.id"), String(recording.id || "")],
    [t("about.created"), recording.created_at
      ? new Date(recording.created_at).toLocaleString() : dash],
    [t("about.media"), typeof recording.duration_sec === "number" && recording.duration_sec > 0
      ? formatDuration(recording.duration_sec) : dash],
    [t("about.language"), recording.language ? String(recording.language).toUpperCase() : dash],
    [t("about.source_url"), recording.source_url || dash],
    // What actually survives — the question a library raises and the task
    // dialog never answered.
    [t("tab.transcript"), recording.has_transcript ? "✓" : dash],
    [t("tab.redacted"), recording.has_redacted ? "✓" : dash],
    [t("tab.summary"), recording.has_summary ? "✓" : dash],
    [t("library.has_media"), recording.has_media ? "✓" : dash],
  ];
  for (const [label, value] of rows) {
    recordingAboutGrid.append(aboutRow(label, value));
  }

  // Sizes come from the artifacts themselves: the task dialog's character
  // counts live in task stats, which a recording does not have.
  const sizes = [
    ["raw", t("tab.transcript")],
    ["redacted", t("tab.redacted")],
    ["summary", t("tab.summary")],
  ];
  for (const [variant, label] of sizes) {
    try {
      const payload = await api(
        `/api/recordings/${encodeURIComponent(recording.id)}/transcript?variant=${variant}`
      );
      const chars = String(payload?.content || "").length;
      if (chars) {
        recordingAboutGrid.append(
          aboutRow(`${label}, ${t("about.chars")}`, formatMetricChars(chars))
        );
      }
    } catch {
      // Absent artifact: the row above already says it is not there.
    }
  }

  if (!recordingAboutDialog.open) recordingAboutDialog.showModal();
}

