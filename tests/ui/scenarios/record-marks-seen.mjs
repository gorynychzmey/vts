// The owner opening a recording's page marks it seen (vts-6ybt): it stops
// being New in the Library.
//
//  a. A complete, unseen recording: one POST /api/recordings/<id>/seen.
//  b. A recording still processing: no POST while it runs. When its run
//     completes while the page is open (a task_status event and the re-read),
//     the owner has watched it finish: one POST then, and still one after a
//     later event re-reads the page again.
//  c. An admin reading it as another user (?as_user=…): no POST.
//  d. A recording already seen: no POST.
//  e. A recording whose newest run failed (state "incomplete"): no POST — a
//     failed run is still in Processing, waiting for Retry. When the retry
//     completes while the page is open: one POST then.
//  f. The server refuses the mark (answers seen_at null, as for a run the
//     page had not yet seen fail): the next re-read tries again.
// Each "no POST" is read after a later event the page answered, not after a
// sleep.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, answerLookup, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-marks-seen";

const base = "0c0c0c0c-5555-4222-8333-0000000000";
const DONE = `${base}01`;
const RUNNING = `${base}02`;
const OTHER = `${base}03`;
const SEEN = `${base}04`;
const RUNNING_T = `${base}a2`;
const FAILED = `${base}05`;
const FAILED_T = `${base}a5`;
const REFUSED = `${base}06`;

function blocks() {
  return [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }];
}

function json(res, body) {
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);

  const recs = {
    [DONE]: recording(DONE, { seen_at: null, has_media: false }),
    [RUNNING]: recording(RUNNING, { seen_at: null, has_media: false, state: "processing", source_task_id: RUNNING_T }),
    [OTHER]: recording(OTHER, { seen_at: null, has_media: false }),
    [SEEN]: recording(SEEN, { seen_at: "2026-12-13T09:00:00Z", has_media: false }),
    [FAILED]: recording(FAILED, { seen_at: null, has_media: false, state: "incomplete", source_task_id: FAILED_T }),
    [REFUSED]: recording(REFUSED, { seen_at: null, has_media: false }),
  };
  let runningTask = { id: RUNNING_T, status: "running", options: {}, steps: [], capabilities: {} };
  let failedTask = { id: FAILED_T, status: "failed", error_message: "boom", options: {}, steps: [], capabilities: {} };
  let refuseSeen = true;
  const api = recordApi(Object.values(recs), Object.fromEntries(Object.keys(recs).map((id) => [id, blocks()])));
  api["/api/status-config"] = { status_flags: statusFlags() };
  const seenPosts = (id) => stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${id}/seen`).length;
  const stub = await startRecordServer({
    api,
    onRequest(req, res, { path }) {
      if (req.method === "POST" && path === `/api/recordings/${REFUSED}/seen` && refuseSeen) {
        json(res, { seen_at: null });
        return true;
      }
      if (req.method === "POST" && path.endsWith("/seen")) {
        // Answered as the server does; the stub's record stays unseen, so a
        // page that posted again on every re-read would show it.
        json(res, { seen_at: "2026-12-15T10:00:00Z" });
        return true;
      }
      if (req.method !== "GET") return false;
      if (path === `/api/recordings/${RUNNING}`) { json(res, recs[RUNNING]); return true; }
      if (path === `/api/recordings/${RUNNING}/runs`) { json(res, [runningTask]); return true; }
      if (path === `/api/tasks/${RUNNING_T}`) { json(res, runningTask); return true; }
      if (path === `/api/recordings/${FAILED}`) { json(res, recs[FAILED]); return true; }
      if (path === `/api/recordings/${FAILED}/runs`) { json(res, [failedTask]); return true; }
      if (path === `/api/tasks/${FAILED_T}`) { json(res, failedTask); return true; }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();

  async function open(id, label, query = "") {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${id}${query}`);
    const ok = await page.waitForFunction(
      () => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"),
      null, { timeout: 8000 },
    ).then(() => true, () => false);
    if (!ok) fail(`${label}: the page never came up`);
    if (!(await waitUntil(() => stub.eventConnections() > 0, 5000))) fail(`${label}: no event stream`);
    return { page, errors, ok };
  }

  // A later signal the page answered: a resync re-reads the recording.
  async function settle(page, id) {
    const reads = () => stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${id}`).length;
    const before = reads();
    stub.dropEvents();
    return waitUntil(() => reads() > before, 6000);
  }

  try {
    // a
    {
      const { page, errors, ok } = await open(DONE, "unseen");
      if (ok) {
        await waitUntil(() => seenPosts(DONE) >= 1, 3000);
        if (!(await settle(page, DONE))) fail("unseen: the page did not re-read after a reconnect");
        if (seenPosts(DONE) !== 1) fail(`unseen: expected exactly one POST /seen, got ${seenPosts(DONE)}`);
      }
      if (errors.length) fail(`unseen: ${errors.join("; ")}`);
      await page.close();
    }

    // b
    {
      const { page, errors, ok } = await open(RUNNING, "processing");
      if (ok) {
        if (!(await settle(page, RUNNING))) fail("processing: the page did not re-read after a reconnect");
        if (seenPosts(RUNNING) !== 0) fail(`processing: a recording still processing was marked seen (${seenPosts(RUNNING)} POST)`);
        // The run completes while the owner watches.
        runningTask = { ...runningTask, status: "completed" };
        recs[RUNNING] = { ...recs[RUNNING], state: "complete" };
        await waitUntil(() => stub.eventConnections() > 0 && stub.push("task_status", { task_id: RUNNING_T, data: { status: "completed" } }), 5000);
        const posted = await waitUntil(() => seenPosts(RUNNING) >= 1, 4000);
        if (!posted) fail("processing: watching the run complete did not mark the recording seen");
        // Another event re-reads the page: still one POST.
        const reads = () => stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${RUNNING}`).length;
        const before = reads();
        stub.push("task_status", { task_id: RUNNING_T, data: { status: "completed" } });
        if (!(await waitUntil(() => reads() > before, 4000))) fail("processing: the second event did not re-read the page");
        if (seenPosts(RUNNING) !== 1) fail(`processing: expected exactly one POST /seen, got ${seenPosts(RUNNING)}`);
      }
      if (errors.length) fail(`processing: ${errors.join("; ")}`);
      await page.close();
    }

    // c
    {
      const { page, errors, ok } = await open(OTHER, "as_user", "?as_user=someone");
      if (ok) {
        if (!(await settle(page, OTHER))) fail("as_user: the page did not re-read after a reconnect");
        if (seenPosts(OTHER) !== 0) fail(`as_user: an admin acting as the owner marked it seen (${seenPosts(OTHER)} POST)`);
      }
      if (errors.length) fail(`as_user: ${errors.join("; ")}`);
      await page.close();
    }

    // d
    {
      const { page, errors, ok } = await open(SEEN, "seen");
      if (ok) {
        if (!(await settle(page, SEEN))) fail("seen: the page did not re-read after a reconnect");
        if (seenPosts(SEEN) !== 0) fail(`seen: an already seen recording was posted again (${seenPosts(SEEN)} POST)`);
      }
      if (errors.length) fail(`seen: ${errors.join("; ")}`);
      await page.close();
    }

    // e
    {
      const { page, errors, ok } = await open(FAILED, "failed");
      if (ok) {
        if (!(await settle(page, FAILED))) fail("failed: the page did not re-read after a reconnect");
        if (seenPosts(FAILED) !== 0) fail(`failed: a recording whose newest run failed was marked seen (${seenPosts(FAILED)} POST)`);
        // Retry, and the run completes while the owner watches.
        failedTask = { ...failedTask, status: "completed", error_message: null };
        recs[FAILED] = { ...recs[FAILED], state: "complete" };
        await waitUntil(() => stub.eventConnections() > 0 && stub.push("task_status", { task_id: FAILED_T, data: { status: "completed" } }), 5000);
        const posted = await waitUntil(() => seenPosts(FAILED) >= 1, 4000);
        if (!posted) fail("failed: watching the retried run complete did not mark the recording seen");
        else if (seenPosts(FAILED) !== 1) fail(`failed: expected exactly one POST /seen, got ${seenPosts(FAILED)}`);
      }
      if (errors.length) fail(`failed: ${errors.join("; ")}`);
      await page.close();
    }

    // f
    {
      const { page, errors, ok } = await open(REFUSED, "refused");
      if (ok) {
        const first = await waitUntil(() => seenPosts(REFUSED) >= 1, 3000);
        if (!first) fail("refused: setup: the page never posted /seen");
        refuseSeen = false;
        if (!(await settle(page, REFUSED))) fail("refused: the page did not re-read after a reconnect");
        const again = await waitUntil(() => seenPosts(REFUSED) >= 2, 3000);
        if (!again) fail(`refused: a mark the server refused was not tried again on the next re-read (${seenPosts(REFUSED)} POST)`);
      }
      if (errors.length) fail(`refused: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
