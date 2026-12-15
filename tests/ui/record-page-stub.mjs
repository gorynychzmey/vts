// One finished recording on its page (/r/{id}), for scenarios that drive the
// page's chrome — the ⋮ menu, Share, the tabs, a dialog opened from them —
// rather than the transcript itself. The recording has a completed task that
// may restart its summary (its one run), a summary, subtitles and playable media, so every
// menu entry and result tab is offered.
//
// The task list's cards used to carry all of this; since the Processing list
// shows two-line rows (vts-6ybt) the recording page is where it lives.
import { startRecordServer } from "./record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "./record-media-fixture.mjs";

export const RECORDING_ID = "0f0f0f0f-6666-4000-8000-000000000001";
export const TASK_ID = "0f0f0f0f-6666-4000-8000-0000000000a1";

function blocks() {
  return [0, 1, 2].map((b) => ({
    label: `Speaker ${(b % 2) + 1}`,
    speaker: `SPEAKER_0${b % 2}`,
    sentences: [{ start: b * 2, end: b * 2 + 2, text: `sentence ${b}` }],
  }));
}

// recordingOverrides: fields of the recording (title, prompt_results, …).
// api: extra GET routes, merged last.
// onRequest: called before the defaults, as in startRecordServer.
export async function startFinishedRecording({ recordingOverrides = {}, api: extra = {}, onRequest } = {}) {
  const rec = recording(RECORDING_ID, {
    source_task_id: TASK_ID, title: "Board meeting", has_summary: true,
    ...recordingOverrides,
  });
  const api = recordApi([rec], { [RECORDING_ID]: blocks() });
  Object.assign(api, {
    "/api/presets": [],
    "/api/me/default_preset": {},
    "/api/delivery-adapters": { adapters: [] },
    "/api/delivery-credentials": [],
    "/api/delivery-targets": [],
    "/api/speakers": [],
    [`/api/tasks/${TASK_ID}`]: {
      id: TASK_ID, status: "completed", options: { transcript: true }, steps: [],
      capabilities: { can_restart_summary: true, can_restart_final_summary: true, can_resolve_speakers: true },
    },
    [`/api/tasks/${TASK_ID}/log`]: "log",
    // Its one run, for the About processing tab.
    [`/api/recordings/${RECORDING_ID}/runs`]: [{
      id: TASK_ID, status: "completed", options: { transcript: true }, steps: [],
      created_at: "2026-12-12T10:00:00Z", stats: {},
    }],
    [`/api/recordings/${RECORDING_ID}/text/raw`]: "the raw transcript",
    [`/api/recordings/${RECORDING_ID}/text/summary`]: "the summary",
    [`/api/recordings/${RECORDING_ID}/subtitles`]: "WEBVTT",
    ...extra,
  });
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${RECORDING_ID}/media`]: silentWav(10) },
    async onRequest(req, res, ctx) {
      if (onRequest && (await onRequest(req, res, ctx))) return true;
      return req.method === "GET" && answerLookup(res, ctx.path);
    },
  });
  return { stub, rec, url: `${stub.baseUrl}/r/${RECORDING_ID}` };
}

// Open the page and wait until its transcript is up. Collects page errors.
// `init(initArg)` runs before the page's own scripts.
export async function openFinished(browser, url, { viewport = { width: 1100, height: 800 }, init, initArg, context } = {}) {
  const ctx = context || await browser.newContext({ viewport });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  if (init) await page.addInitScript(init, initArg);
  await page.goto(url, { waitUntil: "load" });
  const ready = await page.waitForFunction(
    () => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"),
    null, { timeout: 8000 },
  ).then(() => true, () => false);
  return { page, errors, ready };
}

// Open the ⋮ menu; true once its panel is open.
export async function openRecordMenu(page) {
  const clicked = await page.click("#record-actions .record-menu-btn", { timeout: 2000 }).then(() => true, () => false);
  if (!clicked) return false;
  return page.waitForFunction(() => document.querySelector("#record-actions .btn-menu.open"), null, { timeout: 2000 })
    .then(() => true, () => false);
}
