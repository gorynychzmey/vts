// The recording page of a task that is not finished but not running either
// (vts-pb5l): queued, paused, awaiting input. Its results are still to come,
// as a running task's are, so the page treats it the same way:
//
//  1. The strip has Clean text and Summary (the task's prompts include the
//     vendor summary) besides Transcript and Log.
//  2. The empty transcript panel says when the transcript appears.
//  3. Summary and Clean text answer 404: each says when it appears, not an
//     error.
//  4. No media yet: the page does not say the media is no longer available.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { recording, recordApi, answerLookup, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-unfinished-task";

const STATUSES = ["queued", "paused", "awaiting_input"];
const recId = (i) => `0f0f0f0f-8888-4222-8333-00000000000${i}`;
const taskId = (i) => `0f0f0f0f-8888-4222-8333-0000000000a${i}`;

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const recs = STATUSES.map((_, i) => recording(recId(i), {
    source_task_id: taskId(i), state: "processing", has_transcript: false, has_media: false,
  }));
  const api = recordApi(recs, Object.fromEntries(recs.map((r) => [r.id, []])));
  api["/api/status-config"] = { status_flags: statusFlags() };
  STATUSES.forEach((status, i) => {
    api[`/api/tasks/${taskId(i)}`] = {
      id: taskId(i), status, options: { prompts: [{ source: "system", id: "summary" }] }, capabilities: {},
    };
    api[`/api/tasks/${taskId(i)}/log`] = "queued";
    api[`/api/recordings/${recId(i)}/runs`] = [api[`/api/tasks/${taskId(i)}`]];
  });
  const stub = await startRecordServer({ api, onRequest: (req, res, { path }) => answerLookup(res, path) });
  const browser = await launch();
  const text = (page, sel) => page.evaluate((s) => document.querySelector(s)?.textContent ?? null, sel);
  const waitText = (page, sel, want) => page.waitForFunction(
    ([s, w]) => document.querySelector(s)?.textContent === w, [sel, want], { timeout: 3000 },
  ).then(() => true, () => false);

  try {
    for (const [i, status] of STATUSES.entries()) {
      const missing = new Set([`/api/recordings/${recId(i)}/text/summary`, `/api/recordings/${recId(i)}/text/redacted`]);
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${recId(i)}`, {
        allowStatus: (p, s) => s === 404 && (missing.has(p) || p === `/api/recordings/${recId(i)}/speakers`),
      });
      const ready = await page.waitForFunction(() => document.querySelector("#record-tabs .tab-btn[aria-selected='true']"),
        null, { timeout: 8000 }).then(() => true, () => false);
      if (!ready) {
        fail(`${status}: the tab strip never came up`);
        await page.close();
        continue;
      }
      const strip = await page.evaluate(() => [...document.querySelectorAll("#record-tabs .tab-btn")].map((b) => b.dataset.tab));
      const want = ["transcript", "redacted", "summary", "processing"];
      if (JSON.stringify(strip) !== JSON.stringify(want)) fail(`${status}: expected tabs ${JSON.stringify(want)}, got ${JSON.stringify(strip)}`);
      const note = await page.evaluate(() => {
        const el = document.querySelector(".record-panel[data-tab='transcript'] .record-appears-after");
        return el && !el.hidden ? el.textContent : null;
      });
      if (note !== "The transcript appears once the speech is recognised.") {
        fail(`${status}: expected the transcript's "appears after" line, got ${JSON.stringify(note)}`);
      }
      const unavailable = await page.evaluate(() => !document.getElementById("record-media-unavailable").hidden);
      if (unavailable) fail(`${status}: the page says the media is no longer available, though it is still to come`);
      for (const [tab, line] of [
        ["summary", "The summary appears once the transcript is finished."],
        ["redacted", "The clean text appears as parts of the recording are processed."],
      ]) {
        if (!strip.includes(tab)) continue;
        await page.click(`#record-tabs .tab-btn[data-tab='${tab}']`);
        if (!(await waitText(page, `.record-panel[data-tab='${tab}']`, line))) {
          fail(`${status}: ${tab} 404 should say when it appears, got ${JSON.stringify(await text(page, `.record-panel[data-tab='${tab}']`))}`);
        }
      }
      if (errors.length) fail(`${status}: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
