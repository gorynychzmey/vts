// A re-read that fails is not a deleted recording (vts-if8e).
//
// Only the API itself can say a recording is gone: a JSON 404 whose detail is
// "Recording not found". While the server restarts, a proxy in front of it
// may answer 404 with its own page, or 200 with an HTML page; neither may turn
// the page into "This recording was deleted." for good.
//
//  1. A re-read answered by a proxy's 404 (HTML): no deleted notice, Share and
//     ⋮ stay, and the page reads again by itself — once the server is back,
//     the recording's new name shows without any further event.
//  2. The same for a 200 answer that is not a recording (an HTML page).
//  3. The API's own 404 ("Recording not found") does mark it deleted.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-reread-not-gone";

const REC_ID = "0f0f0f0f-9999-4222-8333-000000000001";
const TASK_ID = "0f0f0f0f-9999-4222-8333-0000000000a1";

function blocks() {
  return [0, 1].map((b) => ({
    label: "Speaker 1", speaker: "SPEAKER_00",
    sentences: [{ start: b * 2, end: b * 2 + 2, text: `sentence ${b}` }],
  }));
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const rec = recording(REC_ID, { source_task_id: TASK_ID, title: "Before", state: "processing" });
  const api = recordApi([rec], { [REC_ID]: blocks() });
  api[`/api/tasks/${TASK_ID}`] = { id: TASK_ID, status: "running", options: { prompts: [] }, steps: [], capabilities: {} };
  // How the recording read is answered now: "ok", "proxy404", "html200", "gone".
  let mode = "ok";
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    onRequest: (req, res, { path }) => {
      if (req.method === "GET" && path === `/api/recordings/${REC_ID}`) {
        if (mode === "proxy404") {
          res.statusCode = 404;
          res.setHeader("Content-Type", "text/html");
          res.end("<html><body>404 page not found</body></html>");
          return true;
        }
        if (mode === "html200") {
          res.setHeader("Content-Type", "text/html");
          res.end("<!doctype html><title>Starting…</title>");
          return true;
        }
        if (mode === "gone") {
          res.statusCode = 404;
          res.setHeader("Content-Type", "application/json");
          res.end(JSON.stringify({ detail: "Recording not found" }));
          return true;
        }
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify(rec));
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const pathOf = (u) => u.split("?")[0];
  const recordingReads = () => stub.requests.filter((u) => pathOf(u) === `/api/recordings/${REC_ID}`).length;
  const state = (page) => page.evaluate(() => ({
    notice: !document.getElementById("record-deleted").hidden,
    actions: !document.getElementById("record-actions").hidden,
    title: document.getElementById("record-title").textContent,
    cues: document.querySelectorAll("#record-panel-transcript .cue").length,
  }));
  const browser = await launch();
  try {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`, {
      allowStatus: (p, s) => s === 404 && p === `/api/recordings/${REC_ID}`,
    });
    const up = await page.waitForFunction(() => document.querySelectorAll("#record-panel-transcript .cue").length === 2,
      null, { timeout: 8000 }).then(() => true, () => false);
    if (!up) fail("the page never came up with its transcript");
    if (!(await waitUntil(() => stub.eventConnections() >= 1, 5000))) fail("the page opened no event stream");

    let n = 1;
    for (const transient of ["proxy404", "html200"]) {
      mode = transient;
      const reads = recordingReads();
      stub.push("step", { task_id: TASK_ID, data: { name: "transcribe", status: "running" } });
      if (!(await waitUntil(() => recordingReads() > reads, 3000))) fail(`${transient}: the event did not re-read the recording`);
      await page.waitForTimeout(400);
      const during = await state(page);
      const want = { notice: false, actions: true, title: rec.title, cues: 2 };
      if (JSON.stringify(during) !== JSON.stringify(want)) {
        fail(`${transient}: after the failed re-read expected ${JSON.stringify(want)}, got ${JSON.stringify(during)}`);
      }
      // The server is back, and the recording was renamed meanwhile; no event
      // says so: the page must read again on its own.
      mode = "ok";
      rec.title = `After ${n++}`;
      const caught = await page.waitForFunction((t) => document.getElementById("record-title").textContent === t,
        rec.title, { timeout: 8000 }).then(() => true, () => false);
      if (!caught) fail(`${transient}: the page did not read again after the failed re-read (title ${JSON.stringify((await state(page)).title)})`);
    }

    // ---- 3. the API's own 404 ----
    mode = "gone";
    stub.push("step", { task_id: TASK_ID, data: { name: "transcribe", status: "running" } });
    const goneShown = await page.waitForFunction(() => !document.getElementById("record-deleted").hidden,
      null, { timeout: 4000 }).then(() => true, () => false);
    if (!goneShown) fail("the API's 404 \"Recording not found\" did not mark the recording deleted");
    const gone = await state(page);
    if (gone.actions || gone.cues !== 2) fail(`deleted: expected no actions and the transcript kept, got ${JSON.stringify(gone)}`);
    if (errors.length) fail(errors.join("; "));
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
