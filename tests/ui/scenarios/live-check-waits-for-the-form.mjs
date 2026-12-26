// The browser part of the live check (scripts/live_check_ui.mjs) against a
// stub whose /api answers late.
//
// The new-task form shows its "Create task" button at once; the prompts, the
// preset and the tags load after it, and the tag list loading wipes what was
// typed into the tag field. A walk that fills the form as soon as the button
// is there sends a task with no prompts and no marker tag: the Summary part
// of the walk was then skipped and the run ended green, leaving the marker
// that cleanup relies on missing too.
//
// The step that follows the task says how long it stood in the queue. Behind
// another recording the worker takes a task and sets it to "waiting": that is
// queue too, not work (vts-2pp9).
//
// The real script runs here, as a child process, exactly as live_check.py
// starts it: the order on stdin, one JSON event per line on stdout.
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { startRecordServer } from "../record-stub.mjs";
import { recordApi, silentWav, statusFlags } from "../record-media-fixture.mjs";

export const name = "live-check-waits-for-the-form";

const SCRIPT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "scripts", "live_check_ui.mjs");
const REC_ID = "0b0b0b0b-1111-4000-8000-000000000001";
const TASK_ID = "0b0b0b0b-1111-4000-8000-0000000000a1";
const VENDOR_REF = { source: "user", id: "0b0b0b0b-1111-4000-8000-0000000000f1" };
const MARKER = "vts-live-check-test0001";
const LINK = "https://www.youtube.com/watch?v=liveCheckA1";
const TRANSCRIPT = "Alice: Let us start with the budget.\nBob: The budget is approved.";
const SUMMARY = "# Summary\n\nThe budget is approved.";
const BLOCKS = [
  { label: "Alice", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "Let us start with the budget." }] },
  { label: "Bob", speaker: "SPEAKER_01", sentences: [{ start: 2, end: 4, text: "The budget is approved." }] },
];

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// latencyMs: every /api answer except the event stream is held that long.
// ticked: does the product tick the vendor prompt by default.
// dropTags: the server forgets the tags of a new task.
// timeline: [[status, ms], ...] a new task goes through before it is completed.
async function startServer({ latencyMs, ticked = true, dropTags = false, timeline = [] }) {
  const live = { posts: [], task: null };
  const resultOf = (prompts) => (prompts.length
    ? [{ ...VENDOR_REF, name: "Summary", path: "results/user.md", status: "completed" }] : []);
  const recFor = (prompts) => ({
    id: REC_ID, source_task_id: TASK_ID, title: "Quarterly planning call", title_is_custom: false,
    source_url: LINK, duration_sec: 90, language: "en", tags: [], has_transcript: true, state: "complete",
    has_redacted: false, has_summary: prompts.length > 0, summary_ref: prompts.length ? VENDOR_REF : null,
    has_media: true, media_kind: "audio", prompt_results: resultOf(prompts),
    created_at: "2026-12-22T10:00:00Z", listed_at: "2026-12-22T10:05:00Z", updated_at: "2026-12-22T10:05:00Z",
    recorded_at: "2026-12-22T10:00:00Z", seen_at: null,
  });
  const api = recordApi([recFor([])], { [REC_ID]: BLOCKS });
  Object.assign(api, {
    "/api/prompts": [{ ...VENDOR_REF, name: "Summary", is_system: ticked, editable: true }],
    "/api/presets": [], "/api/me/default_preset": {}, "/api/delivery-adapters": { adapters: [] },
    "/api/delivery-credentials": [], "/api/delivery-targets": [], "/api/speakers": [],
    "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
    "/api/tasks": [],
  });
  const send = (res, body, status = 200, type = "application/json") => {
    res.statusCode = status;
    res.setHeader("Content-Type", type);
    res.end(type === "application/json" ? JSON.stringify(body) : body);
    return true;
  };
  const taskFrom = (prompts, tags) => ({
    id: TASK_ID, source_url: LINK, source_title: "Quarterly planning call", status: "completed",
    queue: null, queue_position: null, options: { transcript: true, prompts }, steps: [],
    capabilities: {}, progress: {}, stats: {}, tags: dropTags ? [] : tags.map((n) => ({ id: n, name: n })),
    created_at: "2026-12-22T10:00:00Z", updated_at: "2026-12-22T10:00:00Z", recording_id: REC_ID,
  });
  // What a create answers: the task is only queued. The page may draw its row
  // after the event below, and then learns the end by reading the task.
  const created = () => ({ ...live.task, status: "queued", queue_position: 1 });
  // The server takes the task through to the end at once, or along the
  // timeline, and says so.
  const say = (data) => stub.push("task_status", { task_id: TASK_ID, data: { ...data, recording_id: REC_ID } });
  const finish = async () => {
    for (const [status, ms] of timeline) {
      const lane = status === "waiting" ? { queue: "gpu", queue_position: 2 } : { queue: null, queue_position: null };
      Object.assign(live.task, { status, ...lane });
      setTimeout(() => say({ status, queue: lane.queue }), 100);
      await sleep(ms);
    }
    live.task.status = "completed";
    setTimeout(() => say({ status: "completed" }), 100);
  };
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    async onRequest(req, res, { path: where }) {
      if (where.startsWith("/api/") && where !== "/api/events" && latencyMs) await sleep(latencyMs);
      if (where === "/api/tasks" && req.method === "POST") {
        let data = "";
        req.on("data", (c) => { data += c; });
        await new Promise((resolve) => req.on("end", resolve));
        const body = JSON.parse(data || "{}");
        live.posts.push(body);
        live.task = taskFrom(body.prompts || [], body.tags || []);
        finish();
        return send(res, created());
      }
      if (where === "/api/tasks/upload" && req.method === "POST") {
        let data = "";
        req.on("data", (c) => { data += c; });
        await new Promise((resolve) => req.on("end", resolve));
        const field = (key) => JSON.parse((new RegExp(`name="${key}"\\r\\n\\r\\n([^\\r]*)`).exec(data) || [0, "[]"])[1]);
        const body = { prompts: field("prompts"), tags: field("tags") };
        live.posts.push(body);
        live.task = taskFrom(body.prompts, body.tags);
        finish();
        return send(res, created());
      }
      if (where === "/api/tasks/count") return send(res, { total: 0 });
      if (where === `/api/tasks/${TASK_ID}`) return live.task ? send(res, live.task) : send(res, { detail: "no" }, 404);
      if (where === `/api/recordings/by-task/${TASK_ID}`) return live.task ? send(res, recFor(live.task.options.prompts)) : send(res, { detail: "no" }, 404);
      if (where === "/api/recordings" && req.method === "GET") {
        const items = live.task ? [recFor(live.task.options.prompts)] : [];
        return send(res, { items, total: items.length });
      }
      if (where === `/api/recordings/${REC_ID}` && live.task) return send(res, recFor(live.task.options.prompts));
      if (where === `/api/recordings/${REC_ID}/text/raw`) return send(res, TRANSCRIPT, 200, "text/plain");
      if (where.startsWith(`/api/recordings/${REC_ID}/results/`) || where === `/api/recordings/${REC_ID}/text/summary`) {
        return send(res, SUMMARY, 200, "text/plain");
      }
      return false;
    },
  });
  return { stub, live, base: stub.baseUrl.replace("localhost", "127.0.0.1") };
}

// Runs the script as live_check.py does and returns what it said.
function walk(base, { file = null, timeoutMs = 60_000 } = {}) {
  const order = {
    base, token: "test-token", marker: MARKER, label: file ? "UI file" : "UI link",
    link: file ? null : LINK, file, timeoutMs, outputDir: null,
  };
  return new Promise((resolve) => {
    const child = spawn("node", [SCRIPT], { stdio: ["pipe", "pipe", "pipe"] });
    let out = "";
    let err = "";
    child.stdout.on("data", (c) => { out += c; });
    child.stderr.on("data", (c) => { err += c; });
    const began = Date.now();
    child.on("close", () => {
      const events = out.split("\n").filter(Boolean).map((line) => JSON.parse(line));
      resolve({ events, err, seconds: (Date.now() - began) / 1000 });
    });
    child.stdin.end(JSON.stringify(order));
  });
}

const failed = (events) => events.find((e) => e.type === "failed");
const stepNames = (events) => events.filter((e) => e.type === "ok").map((e) => e.name);
const summed = (events) => stepNames(events).includes("open the Summary tab") && stepNames(events).includes("Summary: Copy");
const describe = (events) => JSON.stringify(failed(events) || stepNames(events).slice(-3));

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const fixture = fs.mkdtempSync(path.join(os.tmpdir(), "live-check-file-"));
  const wav = path.join(fixture, "talk.wav");
  fs.writeFileSync(wav, silentWav(2));

  const cases = [
    ["link, 100 ms late", { latencyMs: 100 }, {}],
    ["link, 250 ms late", { latencyMs: 250 }, {}],
    ["file, 100 ms late", { latencyMs: 100 }, { file: wav }],
    ...[1, 2, 3].map((n) => [`link, no delay (${n})`, { latencyMs: 0 }, {}]),
  ];
  for (const [label, options, how] of cases) {
    const { stub, live, base } = await startServer(options);
    try {
      const { events, err } = await walk(base, how);
      if (failed(events) || !events.some((e) => e.type === "end")) fail(`${label}: the walk did not end well: ${describe(events)} ${err.slice(0, 200)}`);
      if (!summed(events)) fail(`${label}: the Summary part of the walk was skipped: ${stepNames(events).join(" | ")}`);
      const sent = live.posts[0] || {};
      if (JSON.stringify(sent.prompts) !== JSON.stringify([VENDOR_REF])) fail(`${label}: the task went out with the prompts ${JSON.stringify(sent.prompts)}`);
      if (!(sent.tags || []).includes(MARKER)) fail(`${label}: the task went out with the tags ${JSON.stringify(sent.tags)}`);
    } finally {
      stub.close();
    }
  }

  // The product ticks nothing by default: a defect to report, not a wait.
  {
    const { stub, live, base } = await startServer({ latencyMs: 100, ticked: false });
    try {
      const { events, seconds } = await walk(base);
      const one = failed(events);
      if (!one || one.kind !== "broken" || !/ticked|default/i.test(one.expected + one.seen)) {
        fail(`nothing ticked by default: wanted a Broken that says so, got ${describe(events)}`);
      }
      if (seconds > 20) fail(`nothing ticked by default: it took ${seconds}s to say so`);
      if (live.posts.length) fail("nothing ticked by default: a task was created anyway");
    } finally {
      stub.close();
    }
  }

  // A task that comes back without the marker: reported with its id for
  // cleanup, and a defect.
  {
    const { stub, base } = await startServer({ latencyMs: 100, dropTags: true });
    try {
      const { events } = await walk(base);
      const one = failed(events);
      if (!one || one.kind !== "broken" || !one.expected.includes("tag")) fail(`the marker is missing: wanted a Broken about the tag, got ${describe(events)}`);
      const made = events.filter((e) => e.type === "created");
      if (made.length !== 1 || made[0].task_id !== TASK_ID) fail(`the marker is missing: the task id was not reported for cleanup: ${JSON.stringify(made)}`);
    } finally {
      stub.close();
    }
  }

  // Behind another recording for 7 s, then 3 s of work. The script looks every
  // 3 s, so what it counts is off by up to that.
  {
    const { stub, base } = await startServer({ latencyMs: 0, timeline: [["waiting", 7000], ["running", 3000]] });
    try {
      const { events } = await walk(base);
      const followed = events.find((e) => e.type === "ok" && e.name.startsWith("follow it in Processing"));
      const seconds = Number(/^(\d+)s of it in the queue$/.exec(followed?.detail || "")?.[1] ?? NaN);
      if (!(seconds >= 6 && seconds <= 10)) fail(`7 s behind another recording: the step says ${JSON.stringify(followed?.detail)} ${describe(events)}`);
    } finally {
      stub.close();
    }
  }

  // Time is up while it stands there, and while it works after having stood.
  for (const [label, timeline, says] of [
    ["still waiting", [["waiting", 60_000]], /^still in the queue behind another recording \(gpu, position 2\); [1-9]\d*s of it in the queue$/],
    ["running by then", [["waiting", 4000], ["running", 60_000]], /^running: .*; [1-9]\d*s of it in the queue$/s],
  ]) {
    const { stub, base } = await startServer({ latencyMs: 0, timeline });
    try {
      const { events } = await walk(base, { timeoutMs: 9000 });
      const one = failed(events);
      if (!one || one.kind !== "late" || !says.test(one.seen)) fail(`time is up, ${label}: wanted late with ${says}, got ${describe(events)}`);
    } finally {
      stub.close();
    }
  }

  fs.rmSync(fixture, { recursive: true, force: true });
  return failures;
}
