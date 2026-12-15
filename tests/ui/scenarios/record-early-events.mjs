// Events that arrive while the recording page is still loading (vts-14qn).
//
// The page opens its event stream before it reads the recording, the task
// and the speakers; the handlers that follow the task are added only once
// the page is drawn. A task that finishes in between must not leave the page
// showing it running until a reload:
//
//  1. The task is read as running; while the speakers read is held, the
//     task completes and task_status "completed" arrives. Once the page is
//     drawn, it reads again: the progress strip goes, and the task's state
//     is the completed one.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup, twoSpeakers } from "../record-media-fixture.mjs";

export const name = "record-early-events";

const REC_ID = "0f0f0f0f-aaaa-4222-8333-000000000001";
const TASK_ID = "0f0f0f0f-aaaa-4222-8333-0000000000a1";

function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const rec = recording(REC_ID, { source_task_id: TASK_ID, state: "processing" });
  const api = recordApi([rec], {
    [REC_ID]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "hello" }] }],
  });
  const task = {
    id: TASK_ID, status: "running", options: { prompts: [] }, capabilities: {},
    steps: [{ name: "download", status: "running" }],
  };
  // The first speakers read waits until the scenario lets it go.
  let heldSpeakers = null;
  let holdNext = true;
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    onRequest: (req, res, { path }) => {
      if (req.method !== "GET") return false;
      if (path === `/api/tasks/${TASK_ID}`) {
        json(res, task);
        return true;
      }
      if (path === `/api/recordings/${REC_ID}/speakers` && holdNext) {
        holdNext = false;
        heldSpeakers = res;
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  try {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`);
    if (!(await waitUntil(() => heldSpeakers !== null, 8000))) fail("the page never read the speakers");
    if (!(await waitUntil(() => stub.eventConnections() >= 1, 5000))) fail("the page opened no event stream");
    // The stream is open, the page not drawn yet: the task finishes now.
    task.status = "completed";
    task.steps = [{ name: "download", status: "completed" }];
    if (!stub.push("task_status", { task_id: TASK_ID, data: { status: "completed" } })) fail("no stream to push into");
    await page.waitForTimeout(300);
    if (heldSpeakers) json(heldSpeakers, twoSpeakers());

    const drawn = await page.waitForFunction(() => document.querySelectorAll("#record-panel-transcript .cue").length === 1,
      null, { timeout: 5000 }).then(() => true, () => false);
    if (!drawn) fail("the page was never drawn");
    const caughtUp = await page.waitForFunction(() => document.getElementById("record-progress").hidden,
      null, { timeout: 4000 }).then(() => true, () => false);
    if (!caughtUp) fail("the task finished while the page loaded, yet the page still shows it running");
    const status = await page.evaluate(() => document.querySelector("#record-meta .record-status")?.className ?? null);
    if (!/\bstatus-completed\b/.test(String(status))) fail(`the header's status chip: expected completed, got ${JSON.stringify(status)}`);
    if (errors.length) fail(errors.join("; "));
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
