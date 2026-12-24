// The task goes away under an open recording page (vts-0ze3).
//
//  1. task_status "deleted" (a user's Delete: the recording goes too): the
//     page drops the task's parts — no About processing tab, no progress strip — reads
//     the recording once, finds it gone, says "This recording was deleted."
//     and hides Share and ⋮; the transcript stays readable, no page error,
//     no "not found". Events for that task are ignored from then on, and a
//     reconnect reads nothing.
//  2. task_status "canceled" (ported from player-behaviour): the media goes,
//     the transcript stays, a click on a sentence plays nothing.
//  3. A delete as the server does it: the task is set "canceled", then the
//     task and its recording are gone. The re-read finds nothing, and the
//     page turns into the same deleted recording (no About processing tab, the notice,
//     no actions) rather than "not found".
//  4. A re-read in flight when task_status "canceled" arrives answers from
//     before the cancel (running, has media). That answer is stale: the
//     media stays off (never asked for again), and the strip goes at once,
//     before any re-read lands.
//  5. task_status "deleted" for a task whose recording lives on (cleanup):
//     the page stays a recording without a task — no notice, Share and ⋮
//     stay (Archive and Delete too: they are the recording's); events of the task are ignored, but a reconnect still re-reads
//     the recording and shows what changed while the stream was down.
//     Deleted later, without a run whose event would say so
//     (recording_deleted, vts-dzin), it says that it was deleted.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-task-deleted";

const DEL_ID = "0f0f0f0f-5555-4222-8333-000000000001";
const DEL_TASK = "0f0f0f0f-5555-4222-8333-0000000000a1";
const CAN_ID = "0f0f0f0f-5555-4222-8333-000000000002";
const CAN_TASK = "0f0f0f0f-5555-4222-8333-0000000000a2";
const GONE_ID = "0f0f0f0f-5555-4222-8333-000000000003";
const GONE_TASK = "0f0f0f0f-5555-4222-8333-0000000000a3";
const HOLD_ID = "0f0f0f0f-5555-4222-8333-000000000004";
const HOLD_TASK = "0f0f0f0f-5555-4222-8333-0000000000a4";
const SURV_ID = "0f0f0f0f-5555-4222-8333-000000000005";
const SURV_TASK = "0f0f0f0f-5555-4222-8333-0000000000a5";

function blocks() {
  return [0, 1, 2, 3].map((b) => ({
    label: `Speaker ${(b % 2) + 1}`,
    speaker: `SPEAKER_0${b % 2}`,
    sentences: [{ start: b * 2, end: b * 2 + 2, text: `sentence ${b}` }],
  }));
}

function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const delRec = recording(DEL_ID, { source_task_id: DEL_TASK, state: "processing" });
  const canRec = recording(CAN_ID, { source_task_id: CAN_TASK, state: "processing" });
  const goneRec = recording(GONE_ID, { source_task_id: GONE_TASK, state: "processing" });
  const holdRec = recording(HOLD_ID, { source_task_id: HOLD_TASK, state: "processing" });
  const survRec = recording(SURV_ID, { source_task_id: SURV_TASK, state: "processing" });
  const tasks = {
    [DEL_TASK]: {
      id: DEL_TASK, status: "running", options: { prompts: [] }, steps: [],
      capabilities: {},
    },
    [CAN_TASK]: { id: CAN_TASK, status: "running", options: { prompts: [] }, steps: [], capabilities: {} },
    [GONE_TASK]: { id: GONE_TASK, status: "running", options: { prompts: [] }, steps: [], capabilities: {} },
    [HOLD_TASK]: { id: HOLD_TASK, status: "running", options: { prompts: [] }, steps: [], capabilities: {} },
    [SURV_TASK]: { id: SURV_TASK, status: "running", options: { prompts: [] }, steps: [], capabilities: {} },
  };
  // Part 5: the task is deleted, the recording stays; its transcript changes
  // while the stream is down.
  let survTaskGone = false;
  let survEntries = blocks();
  let survGone = false;
  // Part 4: the next read of HOLD_TASK is held open until the scenario
  // answers it with what the task was when the read arrived.
  let holdNext = false;
  let held = null; // {res, body}
  let goneGone = false;
  let delGone = false;
  const api = recordApi([delRec, canRec, goneRec, holdRec, survRec],
    { [DEL_ID]: blocks(), [CAN_ID]: blocks(), [GONE_ID]: blocks(), [HOLD_ID]: blocks() });
  api["/api/status-config"] = { status_flags: statusFlags() };
  api[`/api/tasks/${DEL_TASK}/log`] = "log line";
  const stub = await startRecordServer({
    api,
    media: {
      [`/api/recordings/${DEL_ID}/media`]: silentWav(20),
      [`/api/recordings/${CAN_ID}/media`]: silentWav(20),
      [`/api/recordings/${GONE_ID}/media`]: silentWav(20),
      [`/api/recordings/${HOLD_ID}/media`]: silentWav(20),
      [`/api/recordings/${SURV_ID}/media`]: silentWav(20),
    },
    onRequest: (req, res, { path }) => {
      if (req.method !== "GET") return false;
      // Each recording's one run, until its task is gone.
      const runsPath = /^\/api\/recordings\/([^/]+)\/runs$/.exec(path);
      const runOf = { [DEL_ID]: DEL_TASK, [CAN_ID]: CAN_TASK, [GONE_ID]: GONE_TASK, [HOLD_ID]: HOLD_TASK, [SURV_ID]: SURV_TASK };
      if (runsPath && runOf[runsPath[1]] && !(delGone && runsPath[1] === DEL_ID) && !(goneGone && runsPath[1] === GONE_ID)) {
        const id = runOf[runsPath[1]];
        json(res, id === SURV_TASK && survTaskGone ? [] : [tasks[id]]);
        return true;
      }
      if (survGone && path.startsWith(`/api/recordings/${SURV_ID}`)) {
        json(res, { detail: "Recording not found" }, 404);
        return true;
      }
      const taskPath = /^\/api\/tasks\/([^/]+)$/.exec(path);
      if (taskPath && tasks[taskPath[1]]) {
        const id = taskPath[1];
        if (id === SURV_TASK && survTaskGone) {
          json(res, { detail: "Not Found" }, 404);
          return true;
        }
        if (id === HOLD_TASK && holdNext) {
          holdNext = false;
          held = { res, body: JSON.parse(JSON.stringify(tasks[id])) };
          return true;
        }
        if ((id === DEL_TASK && delGone) || (id === GONE_TASK && goneGone)) json(res, { detail: "Not Found" }, 404);
        else json(res, tasks[id]);
        return true;
      }
      if (path === `/api/recordings/${SURV_ID}/entries`) {
        json(res, { blocks: survEntries });
        return true;
      }
      if ((delGone && path.startsWith(`/api/recordings/${DEL_ID}`))
        || (goneGone && path.startsWith(`/api/recordings/${GONE_ID}`))) {
        // The API's own answer for a recording that is gone; a bare 404
        // (a proxy's) would not mark it deleted (vts-if8e).
        json(res, { detail: "Recording not found" }, 404);
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const pathOf = (u) => u.split("?")[0];
  const browser = await launch();
  // The deleted notice and the actions slot, as the reader sees them.
  const deletedState = (page) => page.evaluate(() => ({
    notice: document.querySelector("#record-deleted:not([hidden])")?.textContent.trim() ?? null,
    actions: (() => {
      const el = document.getElementById("record-actions");
      return Boolean(el) && getComputedStyle(el).display !== "none" && el.getClientRects().length > 0;
    })(),
  }));
  const menuEntries = (page) => page.evaluate(() => Array.from(document.querySelectorAll("#record-actions .record-menu [data-action]"))
    .filter((el) => !el.hidden).map((el) => el.dataset.action));
  try {
    // ---- 1. deleted ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${DEL_ID}`, {
        allowStatus: (p, s) => s === 404 && delGone && p.includes(DEL_ID),
      });
      await page.waitForFunction(() => document.querySelectorAll("#record-panel-transcript .cue").length === 4
        && !document.getElementById("record-progress").hidden, null, { timeout: 5000 }).catch(() => {});
      const before = await page.evaluate(() => ({
        log: !!document.getElementById("record-tab-processing"),
        strip: !document.getElementById("record-progress").hidden,
      }));
      if (!before.log || !before.strip) fail(`a running task's page should have an About processing tab and a strip: ${JSON.stringify(before)}`);
      const entriesBefore = await menuEntries(page);
      if (!entriesBefore.includes("delete")) fail(`⋮ before the delete: ${JSON.stringify(entriesBefore)}`);
      await page.click("#record-tab-processing", { timeout: 2000 });
      if (!(await waitUntil(() => stub.eventConnections() >= 1, 5000))) fail("the page opened no event stream");

      delGone = true;
      const requestsBefore = stub.requests.length;
      stub.push("task_status", { task_id: DEL_TASK, data: { status: "deleted" } });
      await page.waitForFunction(() => !document.getElementById("record-tab-processing"), null, { timeout: 3000 }).catch(() => {});
      const noticeShown = await page.waitForFunction(() => !document.getElementById("record-deleted").hidden, null, { timeout: 3000 })
        .then(() => true, () => false);
      if (!noticeShown) fail("after deleted (recording gone): no deleted notice");
      const after = await page.evaluate(() => ({
        log: !!document.getElementById("record-tab-processing"),
        strip: !document.getElementById("record-progress").hidden,
        cues: document.querySelectorAll("#record-panel-transcript .cue").length,
        transcriptShown: !document.getElementById("record-panel-transcript").hidden,
        notFound: !document.getElementById("record-not-found").hidden,
      }));
      const expected = { log: false, strip: false, cues: 4, transcriptShown: true, notFound: false };
      if (JSON.stringify(after) !== JSON.stringify(expected)) fail(`after deleted: ${JSON.stringify(after)}, expected ${JSON.stringify(expected)}`);
      const gone = { ...(await deletedState(page)), media: await page.evaluate(() => document.querySelectorAll("audio, video").length) };
      const expectedGone = { notice: "This recording was deleted.", actions: false, media: 0 };
      if (JSON.stringify(gone) !== JSON.stringify(expectedGone)) fail(`after deleted (recording gone): ${JSON.stringify(gone)}, expected ${JSON.stringify(expectedGone)}`);
      // One re-read (the recording, its runs and its speakers), which found it gone.
      await page.waitForTimeout(500);
      const reads = stub.requests.slice(requestsBefore).map(pathOf).filter((p) => p.startsWith("/api/") && p !== "/api/events").sort();
      const expectedReads = [`/api/recordings/${DEL_ID}`, `/api/recordings/${DEL_ID}/runs`, `/api/recordings/${DEL_ID}/speakers`];
      if (JSON.stringify(reads) !== JSON.stringify(expectedReads)) fail(`the delete's re-read: ${JSON.stringify(reads)}, expected ${JSON.stringify(expectedReads)}`);
      const readsCount = stub.requests.length;
      // Later events for the deleted task are ignored.
      stub.push("transcript_updated", { task_id: DEL_TASK });
      stub.push("step", { task_id: DEL_TASK, data: { name: "diarize", status: "running" } });
      await page.waitForTimeout(600);
      const readsAfter = stub.requests.slice(readsCount).map(pathOf).filter((p) => p.startsWith("/api/") && p !== "/api/events");
      if (readsAfter.length) fail(`events for the deleted task still read: ${JSON.stringify(readsAfter)}`);
      // A reconnect reads nothing for a recording found gone; the page stays.
      const connections = stub.eventConnections();
      stub.dropEvents();
      if (!(await waitUntil(() => stub.eventConnections() > connections, 6000))) fail("the page did not reconnect");
      await page.waitForTimeout(700);
      const readsResync = stub.requests.slice(readsCount).map(pathOf).filter((p) => p.startsWith("/api/") && p !== "/api/events");
      if (readsResync.length) fail(`a reconnect re-read a recording found gone: ${JSON.stringify(readsResync)}`);
      const resynced = await page.evaluate(() => ({
        cues: document.querySelectorAll("#record-panel-transcript .cue").length,
        notFound: !document.getElementById("record-not-found").hidden,
        log: !!document.getElementById("record-tab-processing"),
        notice: !document.getElementById("record-deleted").hidden,
      }));
      if (JSON.stringify(resynced) !== JSON.stringify({ cues: 4, notFound: false, log: false, notice: true })) {
        fail(`after a reconnect with the recording gone: ${JSON.stringify(resynced)}`);
      }
      if (errors.length) fail(`deleted: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 2. canceled ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${CAN_ID}`);
      await page.waitForFunction(() => {
        const m = document.querySelector("#record-media-slot audio");
        return m && m.readyState >= 1 && document.querySelectorAll("#record-panel-transcript .cue").length === 4;
      }, null, { timeout: 5000 }).catch(() => {});
      if (!(await waitUntil(() => stub.eventConnections() >= 2, 5000))) fail("the second page opened no event stream");
      await page.evaluate(() => { window.__removedMedia = document.querySelector("#record-media-slot audio"); });
      // A canceled task's media file stays on disk, so the recording still
      // says has_media: the page must not bring the media back on its re-read.
      tasks[CAN_TASK].status = "canceled";
      const canReads = () => stub.requests.filter((u) => u.split("?")[0] === `/api/tasks/${CAN_TASK}`).length;
      const canReadsBefore = canReads();
      stub.push("task_status", { task_id: CAN_TASK, data: { status: "canceled" } });
      await page.waitForFunction(() => !document.querySelector("#record-media-slot audio"), null, { timeout: 3000 })
        .catch(() => {});
      const state = await page.evaluate(() => ({
        media: document.querySelectorAll("audio, video").length,
        note: document.querySelector("#record-media-unavailable:not([hidden])")?.textContent.trim() ?? null,
        cues: document.querySelectorAll("#record-panel-transcript .cue").length,
      }));
      const expected = { media: 0, note: "This media is no longer available.", cues: 4 };
      if (JSON.stringify(state) !== JSON.stringify(expected)) fail(`canceled: ${JSON.stringify(state)}, expected ${JSON.stringify(expected)}`);
      // The re-read the event asked for has landed, and changed nothing.
      if (!(await waitUntil(() => canReads() > canReadsBefore, 3000))) fail("canceled: the event did not re-read the task");
      await page.waitForTimeout(300);
      const reread = await page.evaluate(() => ({
        media: document.querySelectorAll("audio, video").length,
        lists: document.querySelectorAll("#record-panel-transcript .transcript").length,
      }));
      if (reread.media !== 0 || reread.lists !== 1) fail(`canceled: the re-read brought the media back ${JSON.stringify(reread)}`);
      await page.locator("#record-panel-transcript .cue").nth(2).click({ timeout: 2000 });
      const played = await page.waitForFunction(() => window.__removedMedia && !window.__removedMedia.paused,
        null, { timeout: 1000 }).then(() => true, () => false);
      if (played) fail("canceled: clicking a sentence started the removed media");
      if (errors.length) fail(`canceled: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 3. a delete as the server does it ----
    {
      const connections = stub.eventConnections();
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${GONE_ID}`, {
        allowStatus: (p, s) => s === 404 && goneGone && p.includes(GONE_ID),
      });
      await page.waitForFunction(() => document.querySelectorAll("#record-panel-transcript .cue").length === 4
        && !!document.getElementById("record-tab-processing")
        && document.querySelector("#record-media-slot audio")?.readyState >= 1, null, { timeout: 5000 }).catch(() => {});
      if (!(await waitUntil(() => stub.eventConnections() > connections, 5000))) fail("the third page opened no event stream");
      const mediaReads = () => stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${GONE_ID}/media`).length;
      goneGone = true;
      const mediaBefore = mediaReads();
      stub.push("task_status", { task_id: GONE_TASK, data: { status: "canceled" } });
      await page.waitForFunction(() => !document.getElementById("record-tab-processing"), null, { timeout: 3000 }).catch(() => {});
      await page.waitForTimeout(300);
      const state = await page.evaluate(() => ({
        log: !!document.getElementById("record-tab-processing"),
        strip: !document.getElementById("record-progress").hidden,
        cues: document.querySelectorAll("#record-panel-transcript .cue").length,
        notFound: !document.getElementById("record-not-found").hidden,
        media: document.querySelectorAll("audio, video").length,
        lists: document.querySelectorAll("#record-panel-transcript .transcript").length,
      }));
      const expected = { log: false, strip: false, cues: 4, notFound: false, media: 0, lists: 1 };
      if (JSON.stringify(state) !== JSON.stringify(expected)) fail(`deleted by the server: ${JSON.stringify(state)}, expected ${JSON.stringify(expected)}`);
      const goneState = await deletedState(page);
      if (JSON.stringify(goneState) !== JSON.stringify({ notice: "This recording was deleted.", actions: false })) {
        fail(`deleted by the server: ${JSON.stringify(goneState)}, expected the deleted notice and no actions`);
      }
      if (mediaReads() !== mediaBefore) fail(`deleted by the server: the gone media was asked for again (${mediaBefore} -> ${mediaReads()})`);
      // Gone is gone: later events for that task read nothing.
      const after = stub.requests.length;
      stub.push("step", { task_id: GONE_TASK, data: { name: "diarize", status: "running" } });
      stub.push("transcript_updated", { task_id: GONE_TASK });
      await page.waitForTimeout(700);
      const later = stub.requests.slice(after).map((u) => u.split("?")[0]).filter((p) => p.startsWith("/api/") && p !== "/api/events");
      if (later.length) fail(`deleted by the server: later events still read ${JSON.stringify(later)}`);
      if (errors.length) fail(`deleted by the server: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 4. a re-read in flight across the cancel ----
    {
      const connections = stub.eventConnections();
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${HOLD_ID}`);
      await page.waitForFunction(() => document.querySelectorAll("#record-panel-transcript .cue").length === 4
        && !document.getElementById("record-progress").hidden
        && document.querySelector("#record-media-slot audio")?.readyState >= 1, null, { timeout: 5000 }).catch(() => {});
      if (!(await waitUntil(() => stub.eventConnections() > connections, 5000))) fail("the fourth page opened no event stream");
      const mediaReads = () => stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${HOLD_ID}/media`).length;
      // A step starts a re-read; its task read is held.
      holdNext = true;
      stub.push("step", { task_id: HOLD_TASK, data: { name: "diarize", status: "running" } });
      if (!(await waitUntil(() => held !== null, 3000))) fail("the step started no re-read");
      // The task is canceled while that read is in flight.
      tasks[HOLD_TASK].status = "canceled";
      const mediaBefore = mediaReads();
      stub.push("task_status", { task_id: HOLD_TASK, data: { status: "canceled" } });
      await page.waitForFunction(() => !document.querySelector("#record-media-slot audio"), null, { timeout: 3000 })
        .catch(() => {});
      const during = await page.evaluate(() => ({
        media: document.querySelectorAll("audio, video").length,
        strip: !document.getElementById("record-progress").hidden,
      }));
      if (JSON.stringify(during) !== JSON.stringify({ media: 0, strip: false })) {
        fail(`canceled with a re-read in flight, before it lands: ${JSON.stringify(during)}, expected media 0 and no strip`);
      }
      // The held read answers from before the cancel.
      if (held) {
        held.res.setHeader("Content-Type", "application/json");
        held.res.end(JSON.stringify(held.body));
      }
      await page.waitForTimeout(150);
      const stale = await page.evaluate(() => ({
        media: document.querySelectorAll("audio, video").length,
        strip: !document.getElementById("record-progress").hidden,
        cues: document.querySelectorAll("#record-panel-transcript .cue").length,
      }));
      if (JSON.stringify(stale) !== JSON.stringify({ media: 0, strip: false, cues: 4 })) {
        fail(`the stale re-read was taken: ${JSON.stringify(stale)}, expected media 0, no strip, 4 cues`);
      }
      // The fresh re-read lands; the media was never asked for again.
      await page.waitForTimeout(700);
      if (mediaReads() !== mediaBefore) fail(`the stale re-read re-mounted the media (${mediaBefore} -> ${mediaReads()} /media requests)`);
      if (errors.length) fail(`held re-read: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 5. deleted task, surviving recording, reconnect ----
    {
      const connections = stub.eventConnections();
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${SURV_ID}`, {
        allowStatus: (p, st) => st === 404 && ((survTaskGone && p === `/api/tasks/${SURV_TASK}`) || (survGone && p.includes(SURV_ID))),
      });
      await page.waitForFunction(() => document.querySelectorAll("#record-panel-transcript .cue").length === 4
        && !!document.getElementById("record-tab-processing"), null, { timeout: 5000 }).catch(() => {});
      if (!(await waitUntil(() => stub.eventConnections() > connections, 5000))) fail("the fifth page opened no event stream");
      const survReads = () => stub.requests.filter((u) => pathOf(u) === `/api/recordings/${SURV_ID}`).length;
      const survReadsBefore = survReads();
      survTaskGone = true;
      stub.push("task_status", { task_id: SURV_TASK, data: { status: "deleted" } });
      await page.waitForFunction(() => !document.getElementById("record-tab-processing"), null, { timeout: 3000 }).catch(() => {});
      // The delete's re-read finds the recording: the detached page as before.
      if (!(await waitUntil(() => survReads() > survReadsBefore, 3000))) fail("the delete of a surviving recording's task did not re-read it");
      await page.waitForTimeout(300);
      const detached = await deletedState(page);
      if (JSON.stringify(detached) !== JSON.stringify({ notice: null, actions: true })) {
        fail(`a surviving recording after its task's delete: ${JSON.stringify(detached)}, expected no notice and the actions`);
      }
      // Archive and Delete are the recording's (vts-6ybt) and stay; what
      // acts on a run goes with it.
      const detachedAll = await menuEntries(page);
      const detachedEntries = detachedAll.filter((a) => ["restart", "apply", "cancel", "edit_voices"].includes(a));
      if (detachedEntries.length) fail(`a surviving recording: ⋮ still offers task actions ${JSON.stringify(detachedEntries)}`);
      if (!detachedAll.includes("archive") || !detachedAll.includes("delete")) {
        fail(`a surviving recording: ⋮ should still offer Archive and Delete, offers ${JSON.stringify(detachedAll)}`);
      }
      // While the stream is down the transcript changes.
      const before = stub.eventConnections();
      stub.dropEvents();
      survEntries = [...blocks(), { label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 9, text: "caught up" }] }];
      if (!(await waitUntil(() => stub.eventConnections() > before, 6000))) fail("the fifth page did not reconnect");
      const caught = await page.waitForFunction(() => Array.from(document.querySelectorAll("#record-panel-transcript .cue"))
        .some((c) => c.textContent === "caught up"), null, { timeout: 3000 }).then(() => true, () => false);
      if (!caught) fail("after the task was deleted, a reconnect did not re-read the recording");
      const state = await page.evaluate(() => ({
        cues: document.querySelectorAll("#record-panel-transcript .cue").length,
        log: !!document.getElementById("record-tab-processing"),
        notFound: !document.getElementById("record-not-found").hidden,
      }));
      if (JSON.stringify(state) !== JSON.stringify({ cues: 5, log: false, notFound: false })) {
        fail(`after the reconnect: ${JSON.stringify(state)}, expected 5 cues, no About processing tab, not "not found"`);
      }
      // Another recording's delete is not this page's. Its own comes only once
      // that has been seen to: reads asked for together are merged into one.
      const otherReads = survReads();
      stub.push("recording_deleted", { task_id: "", data: { recording_id: DEL_ID } });
      if (await waitUntil(() => survReads() > otherReads, 1000)) fail("another recording's delete made the page read its own again");
      survGone = true;
      stub.push("recording_deleted", { task_id: "", data: { recording_id: SURV_ID } });
      const told = await page.waitForFunction(() => !document.getElementById("record-deleted").hidden, null, { timeout: 5000 })
        .then(() => true, () => false);
      if (!told) fail("a recording without runs was deleted elsewhere, and its page does not say so");
      if (told && survReads() !== otherReads + 1) fail(`the delete was read for ${survReads() - otherReads} times, expected 1`);
      if (errors.length) fail(`surviving recording: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    held?.res.end();
    await browser.close();
    stub.close();
  }
  return failures;
}
