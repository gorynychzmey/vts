// The recording page of a task waiting between steps, and a transcript read
// that fails (vts-0ze3).
//
//  1. A waiting task has no step running: the strip words it as the task
//     card does ("Step - of 8: waiting"), not a bare "Processing".
//  2. The transcript read answers 500: the transcript panel says so in one
//     line (the API error as a sentence). A reconnect re-reads: a 404 (a
//     transcript not assembled yet) is not a failure and clears the line;
//     a read that succeeds shows the cues with no line.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-waiting-and-load-error";

const REC_ID = "0f0f0f0f-7777-4222-8333-000000000001";
const TASK_ID = "0f0f0f0f-7777-4222-8333-0000000000a1";

function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const rec = recording(REC_ID, { source_task_id: TASK_ID, state: "processing", has_media: false });
  const task = {
    id: TASK_ID, status: "waiting", options: { prompts: [] }, capabilities: {},
    steps: ["download", "extract_audio"].map((name) => ({ name, status: "completed" })),
  };
  const api = recordApi([rec]);
  api["/api/status-config"] = { status_flags: statusFlags() };
  // What the transcript read answers next: a status, or blocks.
  let entries = 500;
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    onRequest: (req, res, { path }) => {
      if (req.method !== "GET") return false;
      if (path === `/api/tasks/${TASK_ID}`) { json(res, task); return true; }
      if (path === `/api/recordings/${REC_ID}/entries`) {
        if (typeof entries === "number") json(res, { detail: "boom" }, entries);
        else json(res, { blocks: entries });
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const pathOf = (u) => u.split("?")[0];
  const entryReads = () => stub.requests.filter((u) => pathOf(u) === `/api/recordings/${REC_ID}/entries`).length;
  const panelState = (page) => page.evaluate(() => ({
    error: document.querySelector("#record-panel-transcript .record-transcript-error:not([hidden])")?.textContent ?? null,
    cues: document.querySelectorAll("#record-panel-transcript .cue").length,
  }));
  // A reconnect, and the transcript read it causes.
  async function reconnect() {
    const reads = entryReads();
    const connections = stub.eventConnections();
    stub.dropEvents();
    if (!(await waitUntil(() => stub.eventConnections() > connections, 6000))) fail("the page did not reconnect");
    if (!(await waitUntil(() => entryReads() > reads, 3000))) fail("the reconnect did not re-read the transcript");
  }

  const browser = await launch();
  try {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`, {
      allowStatus: (p, s) => p === `/api/recordings/${REC_ID}/entries` && (s === 500 || s === 404)
        || s === 404 && /\/text\/(redacted|summary)$/.test(p),
    });

    // ---- 1. the strip of a task between steps ----
    const strip = await page.waitForFunction(() => {
      const el = document.getElementById("record-progress");
      return !el.hidden && el.querySelector(".record-progress-step").textContent;
    }, null, { timeout: 5000 }).then((h) => h.jsonValue(), () => null);
    if (strip !== "Step - of 8: waiting") fail(`waiting strip: expected "Step - of 8: waiting", got ${JSON.stringify(strip)}`);

    // ---- 2. the transcript read fails, then recovers ----
    if (!(await waitUntil(() => stub.eventConnections() >= 1, 5000))) fail("the page opened no event stream");
    await page.waitForFunction(() => !document.querySelector("#record-panel-transcript .record-transcript-error").hidden,
      null, { timeout: 3000 }).catch(() => fail("a failed transcript read showed nothing"));
    const failed = await panelState(page);
    const expectedFailed = { error: "Server error (500). Please try again later.", cues: 0 };
    if (JSON.stringify(failed) !== JSON.stringify(expectedFailed)) fail(`after a 500: ${JSON.stringify(failed)}, expected ${JSON.stringify(expectedFailed)}`);

    entries = 404;
    await reconnect();
    await page.waitForTimeout(300);
    const notYet = await panelState(page);
    if (JSON.stringify(notYet) !== JSON.stringify({ error: null, cues: 0 })) fail(`after a 404: ${JSON.stringify(notYet)}, expected no line and no cues`);

    entries = 500;
    await reconnect();
    await page.waitForFunction(() => !document.querySelector("#record-panel-transcript .record-transcript-error").hidden,
      null, { timeout: 3000 }).catch(() => fail("a second failed read showed nothing"));
    entries = [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "hello" }] }];
    await reconnect();
    await page.waitForFunction(() => document.querySelectorAll("#record-panel-transcript .cue").length === 1,
      null, { timeout: 3000 }).catch(() => fail("the transcript never showed after the read recovered"));
    const recovered = await panelState(page);
    if (JSON.stringify(recovered) !== JSON.stringify({ error: null, cues: 1 })) fail(`after a good read: ${JSON.stringify(recovered)}, expected no line and 1 cue`);
    if (errors.length) fail(errors.join("; "));
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
