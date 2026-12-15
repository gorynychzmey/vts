// Self-check for the second-view plumbing (vts-0ze3): the recording page is a
// second view of a task's progress and listens to the same event stream, but
// has no task card. Three things it relies on, checked on the task list where
// a card exists to compare against:
//
//  1. A view registered with registerRuntimeView() receives the same progress
//     patch the card does, and stops receiving it once unregistered.
//  2. A handler added with onServerEvent() keeps receiving events after the
//     stream drops and reconnects (connectEvents() makes a new EventSource
//     each time), and onEventsResync() handlers run on that reconnect.
//  3. On /r/{id} the task list does not boot: recordPageId() returns the id
//     and no task list request is made.
//
// Driven through a real EventSource on a held-open stream (record-stub.mjs).
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

export const name = "runtime-view-registry";

const TASK_ID = "5e5e5e5e-0000-4000-8000-000000000005";
const RECORDING_ID = "0f0f0f0f-1111-4222-8333-444444444444";

// The server's flags (status-flags.mjs): a partial map reads every
// missing flag as false, which takes rows off the Processing list.
const FLAGS = STATUS_FLAGS;

// A task in the middle of transcription: the card's step bar follows
// transcribe_progress as a percentage of segments.
const RUNNING_TASK = {
  id: TASK_ID, source_url: "http://x/v", source_title: "Weekly sync",
  status: "running", awaiting_step: null, queue: null, queue_position: null,
  transcript_path: null, summary_path: null,
  options: { transcript: true, diarize: false, prompts: [] },
  steps: [
    { name: "download", status: "completed", started_at: "2026-12-12T10:00:00Z", finished_at: "2026-12-12T10:00:10Z" },
    { name: "extract_audio", status: "completed", started_at: "2026-12-12T10:00:10Z", finished_at: "2026-12-12T10:00:20Z" },
    { name: "segment_audio", status: "completed", started_at: "2026-12-12T10:00:20Z", finished_at: "2026-12-12T10:00:30Z" },
    { name: "transcribe_segments", status: "running", started_at: "2026-12-12T10:00:30Z", finished_at: null },
  ],
  capabilities: { can_restart_summary: false, can_restart_final_summary: false },
  created_at: "2026-12-12T10:00:00Z", updated_at: "2026-12-12T10:00:30Z",
  progress: {}, stats: {},
};

async function openStreaming(browser, url) {
  const page = await browser.newPage({ viewport: { width: 1100, height: 700 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  page.on("console", (m) => {
    if (m.type() !== "error" || m.text().includes("EventSource")) return;
    // Reported with its URL by the response listener below.
    if (m.text().startsWith("Failed to load resource")) return;
    errors.push("console.error: " + m.text());
  });
  page.on("response", (r) => {
    const p = new URL(r.url()).pathname;
    // The recording page asks by task id first; a recording id 404s there.
    if (r.status() === 404 && p.startsWith("/api/recordings/by-task/")) return;
    if (r.status() >= 400) errors.push(`HTTP ${r.status()}: ${p}`);
  });
  // Not networkidle: the held-open event stream keeps the network busy.
  await page.goto(url, { waitUntil: "load" });
  return { page, errors };
}

// The Processing row (vts-6ybt) shows no per-step bar, so what the row
// follows is read from its runtime: segments done of segments.
const cardStepText = (page) =>
  page.evaluate((id) => {
    const rt = document.querySelector(`[data-task-id="${id}"]`)?._runtime;
    return rt ? `${rt.transcribe.current}/${rt.transcribe.total}` : null;
  }, TASK_ID);

const viewState = (page) =>
  page.evaluate(() => ({
    current: window.__view.runtime.transcribe.current,
    total: window.__view.runtime.transcribe.total,
    renders: window.__view.renders,
  }));

export async function run() {
  const failures = [];
  const stub = await startRecordServer({
    api: {
      "/api/status-config": { status_flags: FLAGS },
      "/api/tasks": [RUNNING_TASK],
      // The rest of what the task list loads at boot, answered empty: the
      // stub 404s anything unknown, and the list is not under test here.
      "/api/tasks/count": { count: 1 },
      "/api/tasks/queue-positions": {},
      "/api/tags": [],
      "/api/presets": [],
      "/api/me/default_preset": {},
      "/api/delivery-adapters": [],
      "/api/delivery-credentials": [],
      "/api/delivery-targets": [],
      "/api/progress-weights": {},
      "/api/uploads/config": {},
      // What the recording page asks for on /r/<id>: not found by task id
      // (/api/recordings/by-task/<id> is an unknown GET: 404), found by its
      // own id (a detached recording, so no task to read).
      [`/api/recordings/${RECORDING_ID}`]: {
        id: RECORDING_ID, source_task_id: null, title: "Weekly sync", tags: [], state: "complete",
        created_at: "2026-12-12T10:00:00Z", updated_at: "2026-12-12T10:00:00Z",
      },
      // Its transcript, which the page reads whether or not there is one yet.
      [`/api/recordings/${RECORDING_ID}/entries`]: { blocks: [] },
      // And its speakers, which decide the page's layout.
      [`/api/recordings/${RECORDING_ID}/speakers`]: { diarized: false, speakers: [] },
      [`/api/recordings/${RECORDING_ID}/runs`]: [],
    },
  });
  const browser = await launch();
  try {
    // ---- 1. runtime views ----
    const { page, errors } = await openStreaming(browser, stub.baseUrl);
    await page.waitForSelector(`[data-task-id="${TASK_ID}"]`, { timeout: 8000 });
    if (!(await waitUntil(() => stub.eventConnections() === 1, 5000))) {
      failures.push(`event stream not opened (connections: ${stub.eventConnections()})`);
      return failures;
    }
    await page.evaluate((id) => {
      const view = {
        runtime: { transcribe: { current: 0, total: 0 } },
        renders: 0,
        render() { view.renders += 1; },
      };
      window.__view = view;
      window.__unregister = registerRuntimeView(id, view);
    }, TASK_ID);

    stub.push("transcribe_progress", { task_id: TASK_ID, data: { segment_index: 3, total: 12 } });
    await page
      .waitForFunction(() => window.__view.renders >= 1, null, { timeout: 3000 })
      .catch(() => {});
    const afterFirst = await viewState(page);
    if (JSON.stringify(afterFirst) !== JSON.stringify({ current: 3, total: 12, renders: 1 })) {
      failures.push(`registered view after 3/12: expected {current:3,total:12,renders:1}, got ${JSON.stringify(afterFirst)}`);
    }
    const cardFirst = await cardStepText(page);
    if (cardFirst !== "3/12") failures.push(`row runtime after 3/12: expected "3/12", got ${JSON.stringify(cardFirst)}`);

    // Unregistered: the card still follows, the view no longer does.
    await page.evaluate(() => window.__unregister());
    stub.push("transcribe_progress", { task_id: TASK_ID, data: { segment_index: 6, total: 12 } });
    await page
      .waitForFunction((id) => {
        const rt = document.querySelector(`[data-task-id="${id}"]`)?._runtime;
        return rt && rt.transcribe.current === 6;
      }, TASK_ID, { timeout: 3000 })
      .catch(() => {});
    const cardSecond = await cardStepText(page);
    if (cardSecond !== "6/12") failures.push(`row runtime after 6/12: expected "6/12", got ${JSON.stringify(cardSecond)}`);
    const afterUnregister = await viewState(page);
    if (JSON.stringify(afterUnregister) !== JSON.stringify({ current: 3, total: 12, renders: 1 })) {
      failures.push(`unregistered view changed: expected {current:3,total:12,renders:1}, got ${JSON.stringify(afterUnregister)}`);
    }

    // ---- 2. event registry across a reconnect ----
    await page.evaluate(() => {
      window.__got = [];
      window.__resyncs = 0;
      onServerEvent("view_probe", (payload) => window.__got.push(payload));
      onEventsResync(() => { window.__resyncs += 1; });
    });
    // Added after the stream opened: it must reach the current stream too.
    stub.push("view_probe", { n: 1 });
    await page.waitForFunction(() => window.__got.length >= 1, null, { timeout: 3000 }).catch(() => {});

    stub.dropEvents();
    // live-updates.js reconnects 2 s after the stream errors.
    if (!(await waitUntil(() => stub.eventConnections() === 2, 6000))) {
      failures.push(`no reconnect after the stream dropped (connections: ${stub.eventConnections()})`);
    } else {
      stub.push("view_probe", { n: 2 });
      await page.waitForFunction(() => window.__got.length >= 2, null, { timeout: 3000 }).catch(() => {});
    }
    const got = await page.evaluate(() => window.__got);
    if (JSON.stringify(got) !== JSON.stringify([{ n: 1 }, { n: 2 }])) {
      failures.push(`onServerEvent handler: expected [{n:1},{n:2}] (before and after reconnect), got ${JSON.stringify(got)}`);
    }
    const resyncs = await page.evaluate(() => window.__resyncs);
    if (resyncs !== 1) failures.push(`onEventsResync handler: expected 1 call after one reconnect, got ${resyncs}`);
    if (errors.length) failures.push(`console errors on /: ${errors.join("; ")}`);
    await page.close();

    // ---- 3. a record URL does not boot the task list ----
    stub.requests.length = 0;
    const rec = await openStreaming(browser, `${stub.baseUrl}/r/${RECORDING_ID}`);
    await rec.page.waitForTimeout(500);
    const id = await rec.page.evaluate(() => recordPageId());
    if (id !== RECORDING_ID) failures.push(`recordPageId() on /r/<id>: expected ${RECORDING_ID}, got ${JSON.stringify(id)}`);
    const listCalls = stub.requests.filter((u) => u.split("?")[0] === "/api/tasks");
    if (listCalls.length) failures.push(`/r/<id> booted the task list: ${JSON.stringify(listCalls)}`);
    const onRoot = await rec.page.evaluate(() => {
      history.replaceState(null, "", "/");
      return recordPageId();
    });
    if (onRoot !== "") failures.push(`recordPageId() on /: expected "", got ${JSON.stringify(onRoot)}`);
    if (rec.errors.length) failures.push(`console errors on /r/<id>: ${rec.errors.join("; ")}`);
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
