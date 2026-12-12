// "Resolve voices (N)" on the recording page (vts-0ze3, spec "Decided with
// Victor" item 2): a task waiting for voice labels shows the action with the
// number of voices nobody has named (noise aside), and a click opens the
// app's own voice resolution dialog for that task. A task that is not waiting
// shows no such action.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, answerLookup, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-voice-action";

const REC_ID = "0f0f0f0f-4444-4222-8333-000000000001";
const TASK_ID = "0f0f0f0f-4444-4222-8333-0000000000a1";

function json(res, body) {
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const task = {
    id: TASK_ID, status: "awaiting_input", awaiting_step: "match_speakers",
    options: { prompts: [] }, capabilities: {}, steps: [],
  };
  // Two unnamed voices, one named, one noise: two to resolve.
  const speakers = {
    diarized: true,
    speakers: [
      { label: "SPEAKER_00", display_label: "Speaker 1", name: null, share: 0.4, is_noise: false, order: 0 },
      { label: "SPEAKER_01", display_label: "Speaker 2", name: "Anna", share: 0.3, is_noise: false, order: 1 },
      { label: "SPEAKER_02", display_label: "Speaker 3", name: null, share: 0.2, is_noise: false, order: 2 },
      { label: "SPEAKER_03", display_label: "Speaker 4", name: null, share: 0.1, is_noise: true, order: 3 },
    ],
  };
  const api = recordApi(
    [recording(REC_ID, { source_task_id: TASK_ID, state: "processing", has_media: false })],
    { [REC_ID]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, text: "hello" }] }] },
    { [REC_ID]: speakers },
  );
  api["/api/status-config"] = { status_flags: statusFlags() };
  api["/api/speakers"] = [];
  api[`/api/tasks/${TASK_ID}/speaker-matches`] = {
    SPEAKER_00: { outcome: "miss", candidates: [], share: 0.4 },
    SPEAKER_02: { outcome: "miss", candidates: [], share: 0.2 },
  };
  const stub = await startRecordServer({
    api,
    onRequest: (req, res, { path }) => {
      if (req.method === "GET" && path === `/api/tasks/${TASK_ID}`) { json(res, task); return true; }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  try {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`);
    await page.waitForFunction(() => !document.getElementById("record-resolve-voices").hidden, null, { timeout: 5000 })
      .catch(() => {});
    const label = await page.evaluate(() => {
      const btn = document.getElementById("record-resolve-voices");
      return btn.hidden ? null : btn.textContent.trim();
    });
    if (label !== "Resolve voices (2)") fail(`voice action: ${JSON.stringify(label)}, expected "Resolve voices (2)"`);

    if (label !== null) {
      await page.click("#record-resolve-voices", { timeout: 2000 });
      await page.waitForFunction(() => document.getElementById("voice-resolution-dialog")?.open, null, { timeout: 3000 })
        .catch(() => {});
      const dialog = await page.evaluate(() => ({
        open: Boolean(document.getElementById("voice-resolution-dialog")?.open),
      }));
      if (!dialog.open) fail("a click on the voice action did not open the voice resolution dialog");
      if (!stub.requests.some((u) => u.split("?")[0] === `/api/tasks/${TASK_ID}/speaker-matches`)) {
        fail("the dialog did not read this task's speaker matches");
      }
      await page.keyboard.press("Escape");
    }

    // The task goes on: the action goes with the waiting.
    if (!(await waitUntil(() => stub.eventConnections() >= 1, 5000))) fail("the page opened no event stream");
    task.status = "running";
    task.awaiting_step = null;
    stub.push("task_status", { task_id: TASK_ID, data: { status: "running" } });
    const hidden = await page.waitForFunction(() => document.getElementById("record-resolve-voices").hidden, null,
      { timeout: 3000 }).then(() => true, () => false);
    if (!hidden) fail("the voice action stays after the task stopped waiting");
    if (errors.length) fail(errors.join("; "));
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
