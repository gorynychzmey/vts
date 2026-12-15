// Fixtures for the recording page's media and transcript scenarios
// (record-transcript, record-deeplink, record-rebuild-numbering,
// record-transcript-only, record-speakers, …): a silent WAV to seek in, a
// recording row, its speakers, and the task_id lookup that finds nothing (so
// the page falls back to the recording id, as for a recording whose task is
// gone).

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
    // The served file's kind (RecordingOut.media_kind): a WAV is audio.
    has_media: true, media_kind: "audio", prompt_results: [],
    created_at: "2026-12-12T10:00:00Z", listed_at: "2026-12-12T10:05:00Z", updated_at: "2026-12-12T10:05:00Z",
    ...overrides,
  };
}

// The speakers column's answer for a diarized recording with two voices,
// matching the "Speaker 1" / "Speaker 2" block labels the scenarios use.
export function twoSpeakers() {
  return {
    diarized: true,
    speakers: [
      { label: "SPEAKER_00", display_label: "Speaker 1", name: null, share: 0.5, is_noise: false, order: 0 },
      { label: "SPEAKER_01", display_label: "Speaker 2", name: null, share: 0.5, is_noise: false, order: 1 },
    ],
  };
}

// Four voices, one of them noise, and a marginal one first. Colours follow
// the raw label (block.speaker), and the label texts agree with the list.
export const LONG_NAME = "Alexandra-Konstantina Wolkenkratzer-Oberhausen-Schwarzenberg";
// Ordered and numbered as /speakers answers (vts-0ze3): the stored
// transcript's voices first, then SPEAKER_00, a marginal voice that spoke
// first but was folded away before the transcript was numbered.
export function fourSpeakers() {
  return {
    diarized: true,
    speakers: [
      { label: "SPEAKER_01", display_label: "Speaker 1", name: LONG_NAME, share: 0.5, is_noise: false, order: 0 },
      { label: "SPEAKER_02", display_label: "Speaker 2", name: null, share: 0.37, is_noise: false, order: 1 },
      { label: "SPEAKER_03", display_label: "Speaker 3", name: null, share: 0.1, is_noise: true, order: 2 },
      { label: "SPEAKER_00", display_label: "Speaker 4", name: null, share: 0.03, is_noise: false, order: 3 },
    ],
  };
}

// Blocks for fourSpeakers(): labelled as the transcript numbers them (the same
// numbering as the list), each carrying its raw label. 30 blocks x 2 sentences,
// one sentence every 2 s.
export function fourSpeakerBlocks() {
  const turns = [
    [LONG_NAME, "SPEAKER_01"],
    ["Speaker 2", "SPEAKER_02"],
    ["Speaker 3", "SPEAKER_03"],
  ];
  const out = [];
  for (let b = 0; b < 30; b++) {
    const [label, speaker] = turns[b % 3];
    const sentences = [];
    for (let s = 0; s < 2; s++) {
      const n = b * 2 + s;
      sentences.push({ start: n * 2, end: n * 2 + 2, text: `sentence ${n}` });
    }
    out.push({ label, speaker, sentences });
  }
  return out;
}

// The API every recording page reads, for the recordings given. A recording
// without an entry in `speakersById` gets twoSpeakers(). The status flags are
// the server's: with none, no status is finished, and an archived task would
// read as one whose media is still to come.
export function recordApi(recordings, entriesById = {}, speakersById = {}) {
  const api = { "/api/status-config": { status_flags: statusFlags() }, "/api/tags": [] };
  for (const rec of recordings) {
    api[`/api/recordings/${rec.id}`] = rec;
    if (entriesById[rec.id]) api[`/api/recordings/${rec.id}/entries`] = { blocks: entriesById[rec.id] };
    api[`/api/recordings/${rec.id}/speakers`] = speakersById[rec.id] || twoSpeakers();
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

// The colour a token resolves to, as the browser computes it.
export async function tokenColour(page, token) {
  return page.evaluate((tok) => {
    const probe = document.createElement("div");
    probe.style.backgroundColor = `var(${tok})`;
    document.body.appendChild(probe);
    const value = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return value;
  }, token);
}

// The status flags /api/status-config serves (vts/services/task_status.py),
// for scenarios whose page follows a task's status.
export function statusFlags() {
  const row = (flags) => ({
    is_active: false, is_pending: false, is_finished: false, shows_progress: false,
    can_pause: false, can_resume: false, can_archive: false, needs_input: false, ...flags,
  });
  return {
    queued: row({ is_pending: true, can_pause: true }),
    running: row({ is_active: true, shows_progress: true, can_pause: true }),
    waiting: row({ is_active: true, is_pending: true, shows_progress: true, can_pause: true }),
    paused: row({ can_resume: true }),
    completed: row({ is_finished: true, shows_progress: true, can_archive: true }),
    archived: row({ is_finished: true }),
    failed: row({ is_finished: true, shows_progress: true, can_resume: true, can_archive: true }),
    canceled: row({ is_finished: true }),
    awaiting_input: row({ can_resume: true, can_archive: true, needs_input: true }),
  };
}
