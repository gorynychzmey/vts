// The recording page's retry after a failed re-read, and its early-event
// listeners (vts-6ybt, Stage 2 cleanup).
//
//  1. The early-event listeners record.js adds before the page is drawn are
//     removed once it is: one "step" handler is left (the page's own), for a
//     recording with a run and for one without — a task-less page kept
//     noting every task's events for its whole life.
//  2. A failed re-read is retried, but not while the tab is hidden: nothing
//     is read while it stays hidden, and becoming visible reads at once.
//  3. A 403 is not retried: a refused read will be refused again. An event
//     still re-reads.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-reread-retry";

const REC_ID = "0f0f0f0f-bbbb-4222-8333-000000000001";
const BARE_ID = "0f0f0f0f-bbbb-4222-8333-000000000002";
const TASK_ID = "0f0f0f0f-bbbb-4222-8333-0000000000a1";

function blocks() {
  return [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }];
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const rec = recording(REC_ID, { source_task_id: TASK_ID, title: "Before", state: "processing" });
  const bare = recording(BARE_ID, { title: "No run", has_media: false });
  const api = recordApi([rec, bare], { [REC_ID]: blocks(), [BARE_ID]: blocks() });
  api[`/api/tasks/${TASK_ID}`] = { id: TASK_ID, status: "running", options: { prompts: [] }, steps: [], capabilities: {} };
  // How the recording read is answered: "ok", "fail500", "forbidden".
  let mode = "ok";
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    onRequest: (req, res, { path }) => {
      if (req.method === "GET" && path === `/api/recordings/${REC_ID}`) {
        res.setHeader("Content-Type", "application/json");
        if (mode === "fail500") {
          res.statusCode = 500;
          res.end(JSON.stringify({ detail: "boom" }));
          return true;
        }
        if (mode === "forbidden") {
          res.statusCode = 403;
          res.end(JSON.stringify({ detail: "Forbidden" }));
          return true;
        }
        res.end(JSON.stringify(rec));
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const pathOf = (u) => u.split("?")[0];
  const reads = () => stub.requests.filter((u) => pathOf(u) === `/api/recordings/${REC_ID}`).length;
  const stepHandlers = (page) => page.evaluate(() => serverEventHandlers.filter((e) => e.type === "step").length);
  const setHidden = (page, hidden) => page.evaluate((h) => {
    Object.defineProperty(document, "hidden", { configurable: true, get: () => h });
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => (h ? "hidden" : "visible") });
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
  const browser = await launch();
  try {
    // ---- 1. early listeners, task-less ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${BARE_ID}`);
      const up = await page.waitForFunction(() => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"),
        null, { timeout: 8000 }).then(() => true, () => false);
      if (!up) fail("task-less: the page never came up");
      const n = up ? await stepHandlers(page) : null;
      if (n !== 1) fail(`task-less: ${n} "step" handlers after mount, expected 1 (the early listeners must go)`);
      if (errors.length) fail(`task-less: ${errors.join("; ")}`);
      await page.close();
    }

    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`, {
      allowStatus: (p, s) => (s === 500 || s === 403) && p === `/api/recordings/${REC_ID}`,
    });
    const up = await page.waitForFunction(() => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"),
      null, { timeout: 8000 }).then(() => true, () => false);
    if (!up) fail("the page never came up");
    if (!(await waitUntil(() => stub.eventConnections() >= 1, 5000))) fail("the page opened no event stream");
    // ---- 1. early listeners, with a run ----
    const n = await stepHandlers(page);
    if (n !== 1) fail(`with a run: ${n} "step" handlers after mount, expected 1`);

    // ---- 2. hidden ----
    await setHidden(page, true);
    mode = "fail500";
    let before = reads();
    stub.push("step", { task_id: TASK_ID, data: { name: "transcribe", status: "running" } });
    if (!(await waitUntil(() => reads() > before, 3000))) fail("hidden: the event did not re-read the recording");
    const afterFail = reads();
    // Retries come after 1 s and 3 s when visible.
    await page.waitForTimeout(3500);
    if (reads() !== afterFail) fail(`hidden: ${reads() - afterFail} retries while the tab was hidden, expected none`);
    mode = "ok";
    rec.title = "After";
    await setHidden(page, false);
    const caught = await page.waitForFunction(() => document.getElementById("record-title").textContent === "After",
      null, { timeout: 1500 }).then(() => true, () => false);
    if (!caught) fail("hidden: becoming visible did not read again at once");

    // ---- 3. 403 ----
    mode = "forbidden";
    before = reads();
    stub.push("step", { task_id: TASK_ID, data: { name: "transcribe", status: "running" } });
    if (!(await waitUntil(() => reads() > before, 3000))) fail("403: the event did not re-read the recording");
    const afterRefused = reads();
    await page.waitForTimeout(3500);
    if (reads() !== afterRefused) fail(`403: ${reads() - afterRefused} retries after a refused read, expected none`);
    mode = "ok";
    rec.title = "Later";
    stub.push("step", { task_id: TASK_ID, data: { name: "transcribe", status: "running" } });
    const later = await page.waitForFunction(() => document.getElementById("record-title").textContent === "Later",
      null, { timeout: 3000 }).then(() => true, () => false);
    if (!later) fail("403: an event after the refused read did not re-read");
    if (errors.length) fail(errors.join("; "));
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
