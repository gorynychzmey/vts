// The Summary tab of a recording whose summary the user's own row of the
// vendor prompt made (vts-6ybt). The new-task form ticks that row, so this is
// the ordinary recording: its result is an entry of prompt_results with
// {source: "user", id: <uuid>}, and the server answers has_summary with
// summary_ref naming that entry (tests/test_recording_summary.py holds the
// server to it). In 1.15.0 such a summary was finished and shown nowhere.
//
//  1. While the run works there is exactly one Summary tab, saying the summary
//     is on its way; when its step is done, and the run still goes on, the text
//     is there without a reload; after the run and a reload it still is.
//  2. The prompt list that cannot be read does not make a second tab of it.
//  3. A recording with a result under each ref shows the current one as
//     Summary and keeps the other one, readable and shareable, under a name of
//     its own.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-summary-own-prompt";

const REC_ID = "0c0c0c0c-3333-4000-8000-000000000001";
const TASK_ID = "0c0c0c0c-3333-4000-8000-0000000000a1";
const VENDOR_ID = "0c0c0c0c-3333-4000-8000-0000000000f1";
const VENDOR_REF = { source: "user", id: VENDOR_ID };
const TEXT = "# Summary\n\nThe budget is approved.";
const OLDER = "# Summary\n\nAn older summary.";
const BLOCKS = [{ label: "Alice", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }];

const entry = (ref) => ({ ...ref, name: "Summary", path: `${ref.source}__${ref.id}.md`, status: "completed" });

async function start(recFields, { status = "completed", promptsFail = false } = {}) {
  const rec = recording(REC_ID, { source_task_id: TASK_ID, ...recFields });
  const api = recordApi([rec], { [REC_ID]: BLOCKS });
  const task = {
    id: TASK_ID, status, recording_id: REC_ID, options: { transcript: true, prompts: [VENDOR_REF] },
    steps: [], capabilities: {}, progress: {}, stats: {}, created_at: "2026-12-22T10:00:00Z",
  };
  const texts = { summary: null, older: null };
  Object.assign(api, {
    "/api/prompts": [{ ...VENDOR_REF, name: "Summary", is_system: true, editable: true }],
    [`/api/tasks/${TASK_ID}`]: task,
    [`/api/tasks/${TASK_ID}/log`]: "log",
    [`/api/recordings/${REC_ID}/runs`]: [task],
    [`/api/recordings/${REC_ID}/text/raw`]: "raw",
    [`/api/recordings/${REC_ID}/subtitles`]: "WEBVTT",
  });
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(5) },
    onRequest(req, res, { path }) {
      const answer = (text) => {
        res.statusCode = text === null ? 404 : 200;
        res.setHeader("Content-Type", text === null ? "application/json" : "text/markdown");
        res.end(text === null ? JSON.stringify({ detail: "Summary is not ready" }) : text);
        return true;
      };
      if (path === "/api/prompts" && promptsFail) {
        res.statusCode = 500;
        res.end("{}");
        return true;
      }
      if (path === `/api/recordings/${REC_ID}/text/summary`) return answer(texts.summary);
      if (path === `/api/recordings/${REC_ID}/results/user/${VENDOR_ID}`) return answer(texts.summary);
      if (path === `/api/recordings/${REC_ID}/results/system/summary`) return answer(texts.older);
      return req.method === "GET" && answerLookup(res, path);
    },
  });
  return { stub, rec, task, texts, url: `${stub.baseUrl}/r/${REC_ID}` };
}

const RESULT_TABS = (page) => page.$$eval("#record-tabs .tab-btn", (buttons) => buttons
  .filter((b) => b.dataset.tab === "summary" || b.dataset.tab.startsWith("prompt_"))
  .map((b) => b.textContent));

export async function run() {
  const failures = [];
  const browser = await launch();
  const allowStatus = (p) => p.includes("/text/summary") || p === "/api/prompts";
  const check = async (label, page, want) => {
    await page.waitForFunction((n) => [...document.querySelectorAll("#record-tabs .tab-btn")]
      .filter((b) => b.dataset.tab === "summary" || b.dataset.tab.startsWith("prompt_")).length === n,
    want.length, { timeout: 4000 }).catch(() => {});
    const got = await RESULT_TABS(page);
    if (JSON.stringify(got) !== JSON.stringify(want)) failures.push(`${label}: result tabs ${JSON.stringify(got)}, wanted ${JSON.stringify(want)}`);
  };
  const read = async (label, page, tabName, want) => {
    await page.getByRole("tab", { name: tabName, exact: true }).click({ timeout: 3000 })
      .catch(() => failures.push(`${label}: no tab "${tabName}"`));
    await page.waitForFunction((w) => [...document.querySelectorAll("#record-panels > .record-panel")]
      .some((p) => !p.hidden && p.innerText.includes(w)), want, { timeout: 4000 })
      .catch(() => failures.push(`${label}: "${tabName}" does not show ${JSON.stringify(want)}`));
  };
  try {
    { // 1. The run writes it.
      const { stub, rec, task, texts, url } = await start({ state: "processing" }, { status: "running" });
      const { page, errors } = await openRecordPage(browser, url, { allowStatus });
      await check("running", page, ["Summary"]);
      await read("running", page, "Summary", "being prepared");
      await waitUntil(() => stub.eventConnections() > 0, 5000);
      texts.summary = TEXT;
      Object.assign(rec, { prompt_results: [entry(VENDOR_REF)], has_summary: true, summary_ref: VENDOR_REF });
      stub.push("step", { task_id: TASK_ID, data: { step: `finalize:user:${VENDOR_ID}`, status: "completed" } });
      await read("written, still running", page, "Summary", "The budget is approved.");
      await check("written, still running", page, ["Summary"]);
      task.status = "completed";
      rec.state = "complete";
      stub.push("task_status", { task_id: TASK_ID, data: { status: "completed", recording_id: REC_ID } });
      await page.waitForFunction(() => document.getElementById("record-progress").hidden, null, { timeout: 4000 })
        .catch(() => failures.push("completed: the page still follows the run"));
      await check("completed", page, ["Summary"]);
      await page.reload({ waitUntil: "load" });
      await check("reloaded", page, ["Summary"]);
      await read("reloaded", page, "Summary", "The budget is approved.");
      if (errors.length) failures.push("1: " + JSON.stringify(errors));
      await page.close();
      stub.close();
    }
    { // 2. The page knows it by summary_ref, not by the prompt list.
      const { stub, texts, url } = await start(
        { prompt_results: [entry(VENDOR_REF)], has_summary: true, summary_ref: VENDOR_REF }, { promptsFail: true });
      texts.summary = TEXT;
      const { page } = await openRecordPage(browser, url, { allowStatus });
      await check("no prompt list", page, ["Summary"]);
      await read("no prompt list", page, "Summary", "The budget is approved.");
      await page.close();
      stub.close();
    }
    { // 3. A result under each ref: neither is lost.
      const { stub, texts, url } = await start({
        prompt_results: [entry({ source: "system", id: "summary" }), entry(VENDOR_REF)],
        has_summary: true, summary_ref: VENDOR_REF,
      });
      Object.assign(texts, { summary: TEXT, older: OLDER });
      const { page, errors } = await openRecordPage(browser, url, { allowStatus });
      await check("both refs", page, ["Summary", "Another summary"]);
      await read("both refs", page, "Summary", "The budget is approved.");
      await read("both refs", page, "Another summary", "An older summary.");
      await page.getByRole("button", { name: "Share" }).first().click();
      await page.locator("#share-dialog").waitFor({ state: "visible", timeout: 4000 });
      const offered = await page.$$eval("#share-options .share-option", (els) => els.map((el) => el.textContent.trim()));
      for (const want of ["Summary", "Another summary"]) {
        if (offered.filter((o) => o === want).length !== 1) failures.push(`both refs: Share offers ${JSON.stringify(offered)}`);
      }
      if (errors.length) failures.push("3: " + JSON.stringify(errors));
      await page.close();
      stub.close();
    }
  } finally {
    await browser.close();
  }
  return failures;
}
