import { startStubServer, launch, openPage } from "../harness.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

export const name = "status-predicates";

// Mirrors vts.services.task_status.status_flags() exactly (status-flags.mjs).
// The frontend must derive every control from THESE flags, never from its own
// status literals (vts-c2n). On the Processing list (vts-6ybt) a row offers
// one action: Pause exactly when can_pause; a resuming action (Resume, Retry,
// or "Resolve voices" for a run waiting on them) exactly when can_resume.
// Archive moved to the recording page (record-actions.mjs).
const FLAGS = STATUS_FLAGS;

// One task per status, so each button's enablement is checked against the flag.
const IDS = {
  queued:    "11111111-1111-1111-1111-111111111111",
  running:   "22222222-2222-2222-2222-222222222222",
  waiting:   "33333333-3333-3333-3333-333333333333",
  paused:    "44444444-4444-4444-4444-444444444444",
  completed: "55555555-5555-5555-5555-555555555555",
  failed:    "66666666-6666-6666-6666-666666666666",
  awaiting_input: "77777777-7777-7777-7777-777777777777",
};

function task(id, status, extra = {}) {
  return {
    id, source_url: "http://x/" + id, source_title: status, status,
    queue: null, queue_position: null, transcript_path: null, summary_path: null,
    options: { transcript: true, prompts: [{ source: "system", id: "summary" }] }, steps: [],
    capabilities: { can_restart_summary: false, can_restart_final_summary: false },
    created_at: "2026-07-14T10:00:00Z", updated_at: "2026-07-14T10:00:00Z",
    progress: { transcribe: { current: 0, total: 0 }, summary: { current: 0, total: 0 } },
    stats: {}, ...extra,
  };
}

const done = (name) => ({ name, status: "completed", started_at: "2026-07-14T10:00:00Z", finished_at: "2026-07-14T10:01:00Z" });
const EXTRA = {
  awaiting_input: { awaiting_step: "match_speakers" },
  // Partly processed: its real progress is above zero, which is what a
  // "queued 0%" rendering of `waiting` would hide (vts-qzl).
  waiting: { queue: "gpu", steps: ["download", "extract_audio", "trim_initial_silence", "segment_audio"].map(done) },
};

export async function run() {
  const failures = [];
  const { server, baseUrl } = await startStubServer({
    "/api/status-config": { status_flags: FLAGS },
    "/api/tasks": Object.entries(IDS).map(([status, id]) => task(id, status, EXTRA[status] || {})),
  });
  const browser = await launch();
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    await page.waitForSelector(`[data-task-id="${IDS.running}"]`, { timeout: 5000 });

    const action = async (id) => page.evaluate((i) => {
      const el = document.querySelector(`[data-task-id="${i}"] .list-row-action`);
      if (!el) return { present: false };
      return { present: true, kind: el.hidden || el.disabled ? "" : el.dataset.kind || "" };
    }, id);

    // The row's one action must track the flags for EVERY status. This is
    // what catches a status literal drifting from the Python.
    const RESUMING = ["resume", "retry", "voices"];
    for (const [status, id] of Object.entries(IDS)) {
      const a = await action(id);
      if (!a.present) { failures.push(`${status}: .list-row-action missing`); continue; }
      const flags = FLAGS[status];
      const pause = a.kind === "pause";
      const resuming = RESUMING.includes(a.kind);
      if (pause !== flags.can_pause) {
        failures.push(`${status}: action is ${JSON.stringify(a.kind)} but can_pause=${flags.can_pause}`);
      }
      if (resuming !== flags.can_resume) {
        failures.push(`${status}: action is ${JSON.stringify(a.kind)} but can_resume=${flags.can_resume}`);
      }
    }

    // vts-qzl: a waiting task shows real progress + its lane, never "queued 0%".
    const waitingProgress = await page.evaluate((i) => {
      const el = document.querySelector(`[data-task-id="${i}"] .list-row-progress`);
      return el && !el.hidden ? el.textContent.trim() : null;
    }, IDS.waiting);
    if (waitingProgress === null) {
      failures.push("waiting task: the row shows no progress");
    } else if (/^0%$/.test(waitingProgress)) {
      failures.push(`waiting task shows "${waitingProgress}" (queued 0% regression)`);
    }

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
