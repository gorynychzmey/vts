// Fixtures for the recording page's media and transcript scenarios
// (record-transcript, record-deeplink, record-rebuild-numbering,
// record-transcript-only): a silent WAV to seek in, a recording row, and the
// task_id lookup that finds nothing (so the page falls back to the recording
// id, as for a recording whose task is gone).

// Silent 8 kHz mono 8-bit PCM: small, and every browser plays it.
export function silentWav(seconds) {
  const rate = 8000, n = rate * seconds;
  const buf = Buffer.alloc(44 + n, 0x80);
  buf.write("RIFF", 0); buf.writeUInt32LE(36 + n, 4); buf.write("WAVE", 8);
  buf.write("fmt ", 12); buf.writeUInt32LE(16, 16); buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(1, 22); buf.writeUInt32LE(rate, 24); buf.writeUInt32LE(rate, 28);
  buf.writeUInt16LE(1, 32); buf.writeUInt16LE(8, 34);
  buf.write("data", 36); buf.writeUInt32LE(n, 40);
  return buf;
}

export function recording(id, overrides = {}) {
  return {
    id, source_task_id: null, title: "Recording", title_is_custom: false,
    source_url: "http://x/recording.wav", duration_sec: 90, language: "en", tags: [],
    has_transcript: true, state: "complete", has_redacted: false, has_summary: false,
    has_media: true, prompt_results: [],
    created_at: "2026-12-12T10:00:00Z", listed_at: "2026-12-12T10:05:00Z", updated_at: "2026-12-12T10:05:00Z",
    ...overrides,
  };
}

// The API every recording page reads, for the recordings given.
export function recordApi(recordings, entriesById = {}) {
  const api = { "/api/status-config": { status_flags: {} }, "/api/tags": [] };
  for (const rec of recordings) {
    api[`/api/recordings/${rec.id}`] = rec;
    if (entriesById[rec.id]) api[`/api/recordings/${rec.id}/entries`] = { blocks: entriesById[rec.id] };
  }
  return api;
}

// onRequest part: the task_id lookup finds no task, so /r/<recording id>
// falls through to /api/recordings/<id>.
export function answerLookup(res, path) {
  if (path !== "/api/recordings") return false;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify({ items: [], total: 0 }));
  return true;
}
