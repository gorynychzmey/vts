// Deleting one run of a recording that lives on must not touch its media
// (vts-6ybt). The page follows the run its results came from; that run is
// deleted — by Cancel processing on this page, or from another tab / MCP — and
// the recording stays (it has text, so it is listed as incomplete). The server
// announces the run's delete as task_status DELETE_EVENT_STATUS. The page must
// keep the very same <audio> element, never removed even for a moment: a
// `canceled` status would mean "the media is gone" and tear the player down.
//
//  a. Cancel processing on the page: the event arrives before the DELETE
//     response (the server publishes after its commit, then answers).
//  b. The same delete from elsewhere: only the event arrives.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-run-delete-keeps-media";

// What announce_deleted publishes (vts/api/_helpers/recordings.py); the
// server side is pinned by tests/test_delete_run_vs_recording.py.
const DELETE_EVENT_STATUS = "deleted";

const base = "0d0d0d0d-5555-4222-8333-0000000000";
const CASES = [
  { label: "own cancel", rec: `${base}01`, task: `${base}a1`, click: true },
  { label: "elsewhere", rec: `${base}02`, task: `${base}a2`, click: false },
];

function blocks() {
  return [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }];
}

function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const recs = Object.fromEntries(CASES.map((c) => [c.rec, recording(c.rec, { source_task_id: c.task, state: "incomplete" })]));
  const tasks = Object.fromEntries(CASES.map((c) => [c.task, {
    id: c.task, status: "failed", error_message: "boom", options: { prompts: [] }, steps: [], capabilities: {},
  }]));
  const gone = new Set();
  const goneRun = (c) => {
    gone.add(c.task);
    recs[c.rec] = { ...recs[c.rec], source_task_id: null };
  };
  let stub;
  const api = recordApi(Object.values(recs), Object.fromEntries(CASES.map((c) => [c.rec, blocks()])));
  api["/api/status-config"] = { status_flags: statusFlags() };
  stub = await startRecordServer({
    api,
    media: Object.fromEntries(CASES.map((c) => [`/api/recordings/${c.rec}/media`, silentWav(20)])),
    async onRequest(req, res, { path }) {
      if (req.method === "DELETE" && path === "/api/tasks") {
        const c = CASES[0];
        goneRun(c);
        stub.push("task_status", { task_id: c.task, data: { status: DELETE_EVENT_STATUS } });
        await new Promise((r) => setTimeout(r, 300));
        json(res, { results: { [c.task]: "deleted" } });
        return true;
      }
      if (req.method !== "GET") return false;
      const rec = /^\/api\/recordings\/([^/]+)$/.exec(path);
      if (rec && recs[rec[1]]) { json(res, recs[rec[1]]); return true; }
      const runs = /^\/api\/recordings\/([^/]+)\/runs$/.exec(path);
      if (runs && recs[runs[1]]) {
        const c = CASES.find((x) => x.rec === runs[1]);
        json(res, gone.has(c.task) ? [] : [tasks[c.task]]);
        return true;
      }
      const task = /^\/api\/tasks\/([^/]+)$/.exec(path);
      if (task && tasks[task[1]]) {
        if (gone.has(task[1])) json(res, { detail: "Not Found" }, 404);
        else json(res, tasks[task[1]]);
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  try {
    for (const c of CASES) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${c.rec}`, {
        allowStatus: (p, st) => st === 404 && p === `/api/tasks/${c.task}` && gone.has(c.task),
      });
      page.on("dialog", (d) => void d.accept());
      const ready = await page.waitForFunction(
        () => document.querySelector("#record-media-slot audio")?.readyState >= 1, null, { timeout: 8000 },
      ).then(() => true, () => false);
      if (!ready) { fail(`${c.label}: setup: the player never loaded`); await page.close(); continue; }
      if (!(await waitUntil(() => stub.eventConnections() > 0, 5000))) fail(`${c.label}: no event stream`);
      // Every <audio> ever removed from the page, and the one shown now.
      await page.evaluate(() => {
        window.__player = document.querySelector("#record-media-slot audio");
        window.__removed = 0;
        new MutationObserver((list) => {
          for (const m of list) {
            for (const n of m.removedNodes) {
              if (n.nodeName === "AUDIO" || n.querySelector?.("audio")) window.__removed += 1;
            }
          }
        }).observe(document.body, { childList: true, subtree: true });
      });
      const taskReads = () => stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${c.rec}`).length;
      const before = taskReads();
      if (c.click) {
        await page.click("#record-actions .record-menu-btn");
        await page.click("#record-actions .btn-menu.open [data-action=\"cancel\"]");
      } else {
        goneRun(c);
        stub.push("task_status", { task_id: c.task, data: { status: DELETE_EVENT_STATUS } });
      }
      if (!(await waitUntil(() => taskReads() > before, 4000))) fail(`${c.label}: the page did not re-read the recording after the delete`);
      await page.waitForTimeout(500); // the re-read's render lands within this
      const after = await page.evaluate(() => ({
        same: document.querySelector("#record-media-slot audio") === window.__player,
        removed: window.__removed,
        tab: !!document.getElementById("record-tab-processing"),
      }));
      if (!after.same) fail(`${c.label}: the player is not the same <audio> element after the run's delete`);
      if (after.removed) fail(`${c.label}: an <audio> was removed ${after.removed} time(s) during the delete`);
      if (after.tab) fail(`${c.label}: the deleted run's About processing tab is still shown`);
      if (errors.length) fail(`${c.label}: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
