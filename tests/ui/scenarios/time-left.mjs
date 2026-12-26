// A running run says about how long it still takes, and the bar's shares go by
// the length of the recording (vts-jc0q).
//
//  1. The arithmetic, with exact values: the active step's pace, a part under
//     way, a step over its time, the rounding, and which steps count.
//  2. The Processing list: the figure on a running row, none on a queued,
//     waiting, paused or failed one, one that waits for names, or one whose
//     length is not known; it follows progress events, goes while the run
//     waits for a slot, and comes with the length after the download.
//  3. The bar: the same steps weigh by the recording's length.
//  4. Too few measurements: no figure anywhere, the bar works as before.
//  5. A browser clock hours off the server's changes nothing.
//  6. en, de, ru at 1100 and 375 px: the longest figure is wholly on screen
//     and nothing scrolls sideways.
//  7. The recording page's strip: the figure, and it runs on without events;
//     the page does not wait for the measurements.
//  8. A page that joins late or misses events: a wait it was loaded in, a step
//     long under way, a total it had wrong, a status that overtakes the read
//     after the download, an edit that starts the run from an earlier stage,
//     and a reconnect; a read that fails, answers in another order, or
//     crosses a change of the tags. The phone row keeps its height while the run waits.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { recording, recordApi, answerLookup } from "../record-media-fixture.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

export const name = "time-left";

const HOUR = 3600;
// An hour of recording: transcription 12 min, voices 6, windows 36, a prompt 12.
const WEIGHTS = {
  weights: { download: 5, transcribe_segments: 100, summarize_windows: 50 },
  final_summary_fallback: 500,
  step_seconds_per_audio_second: {
    transcribe_segments: 0.2, diarize: 0.1, summarize_windows: 0.6, summarize_final: 0.2,
  },
  step_seconds: {
    download: 50, extract_audio: 2, trim_initial_silence: 1, segment_audio: 1, detect_language: 4,
    merge_transcript: 0, prepare_llama_model: 30, prepare_summary_chunks: 0, pack_window_notes: 0,
  },
};
const HEAD = ["download", "extract_audio", "trim_initial_silence", "segment_audio", "detect_language"];
const TO_WINDOWS = [...HEAD, "transcribe_segments", "diarize", "merge_transcript", "prepare_llama_model", "prepare_summary_chunks"];
const TO_FINAL = [...TO_WINDOWS, "summarize_windows", "pack_window_notes"];

const id = (n) => `${String(n).padStart(8, "0")}-7777-4000-8000-000000000000`;
const ago = (seconds) => new Date(Date.now() - seconds * 1000).toISOString();

// `done` steps are kept ones: finished, with no start, as in a rerun.
function task(n, status, { done = [], running = null, started = 0, attempt = 1, length = HOUR, updated = started, diarize = false, summary = [0, 0], transcribe = [0, 0], ...extra } = {}) {
  const steps = done.map((step) => ({ name: step, status: "completed", attempt: 0, started_at: null, finished_at: ago(5000), message: null }));
  if (running) steps.push({ name: running, status: "running", attempt, started_at: ago(started), finished_at: null, message: null });
  return {
    id: id(n), recording_id: `rec-${n}`, source_url: `https://example.com/v${n}`, source_title: `Run ${n}`,
    status, awaiting_step: null, unresolved_voices: null, queue: null, queue_position: null,
    transcript_path: null, summary_path: null, media_path: null, error_message: null, failure_code: null,
    options: { transcript: true, diarize, prompts: [{ source: "system", id: "summary" }] },
    steps, tags: [], capabilities: {},
    created_at: `2026-12-14T12:00:${String(59 - n).padStart(2, "0")}.000000+00:00`, updated_at: ago(updated),
    progress: { transcribe: { current: transcribe[0], total: transcribe[1] }, summary: { current: summary[0], total: summary[1] } },
    stats: { recording_seconds: length }, ...extra,
  };
}

async function serve(rows, { weights = WEIGHTS, api = {}, onRequest } = {}) {
  return startRecordServer({
    api: {
      "/api/status-config": { status_flags: STATUS_FLAGS, tasks_page_size: 50 },
      "/api/speakers": [], "/api/delivery-adapters": { adapters: [] }, "/api/delivery-credentials": [],
      "/api/delivery-targets": [], "/api/presets": [], "/api/me/default_preset": {},
      "/api/progress-weights": weights, "/api/tasks/queue-positions": {},
      ...api,
    },
    async onRequest(req, res, ctx) {
      if (onRequest && (await onRequest(req, res, ctx))) return true;
      const json = (body) => { res.setHeader("Content-Type", "application/json"); res.end(JSON.stringify(body)); return true; };
      if (ctx.path === "/api/tasks") return json(ctx.query.includes("before_ts") ? [] : rows);
      if (ctx.path === "/api/tasks/count") return json({ total: rows.length });
      const m = /^\/api\/tasks\/([^/]+)$/.exec(ctx.path);
      const found = m && rows.find((row) => row.id === m[1]);
      return found ? json(found) : false;
    },
  });
}

async function openList(browser, baseUrl, { width = 1100, locale = "en", init } = {}) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  await page.addInitScript((l) => localStorage.setItem("vts_locale", l), locale);
  if (init) await page.addInitScript(init);
  await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#task-list .task", { timeout: 8000 });
  // The timings load last; the row takes them on its next tick.
  await page.waitForFunction(() => serverStepTimings !== null, null, { timeout: 8000 });
  await page.evaluate(() => document.querySelectorAll("#task-list .task").forEach((el) => renderTaskRuntime(el)));
  return { page, errors };
}

// Polls an async condition; false when it did not come true in time.
async function until(condition, timeout) {
  for (const end = Date.now() + timeout; ;) {
    if (await condition()) return true;
    if (Date.now() > end) return false;
    await new Promise((r) => setTimeout(r, 50));
  }
}

const leftOf = (page, n) => page.evaluate(
  (taskId) => document.querySelector(`#task-list [data-task-id="${taskId}"] .list-row-time-left`)?.textContent ?? null, id(n));
const percentOf = (page, n) => page.evaluate(
  (taskId) => document.querySelector(`#task-list [data-task-id="${taskId}"] .list-row-progress-text`)?.textContent ?? null, id(n));

export async function run() {
  const failures = [];
  const eq = (what, got, want) => {
    if (JSON.stringify(got) !== JSON.stringify(want)) failures.push(`${what}: ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`);
  };
  const browser = await launch();
  const stubs = [];
  const start = async (...args) => { const stub = await serve(...args); stubs.push(stub); return stub; };
  try {
    const windows = { done: TO_WINDOWS, running: "summarize_windows" };
    const rows = [
      // Half of the windows in half of their time: 18 min, and 12 for the summary.
      task(0, "running", { ...windows, started: 1080, updated: 0, summary: [2, 5] }),
      task(1, "queued", { queue_position: 2 }),
      task(2, "waiting", { ...windows, queue: "gpu", summary: [2, 5] }),
      task(3, "paused", { done: TO_WINDOWS }),
      task(4, "awaiting_input", { done: TO_WINDOWS, awaiting_step: "match_speakers" }),
      task(5, "failed", { done: TO_WINDOWS }),
      task(6, "running", { running: "download", length: null }),
      // A resumed step: three of four windows were there when it started.
      task(7, "running", { ...windows, attempt: 2, started: 5, updated: 0, length: 2 * HOUR, summary: [3, 5] }),
      // The same place in a short and in a long recording.
      task(8, "running", { done: HEAD, running: "transcribe_segments", length: 60, transcribe: [0, 1] }),
      task(9, "running", { done: HEAD, running: "transcribe_segments", length: 10 * HOUR, transcribe: [0, 100] }),
      // The voices are asked for, and are 6 minutes more.
      task(10, "running", { done: HEAD, running: "transcribe_segments", diarize: true, transcribe: [0, 12] }),
      task(11, "running", { done: HEAD, running: "transcribe_segments", transcribe: [0, 12] }),
      // As run 8, of an uploaded file.
      task(12, "running", { done: HEAD, running: "transcribe_segments", length: 60, transcribe: [0, 1], source_url: "file://memo.m4a" }),
    ];
    const stub = await start(rows);
    const { page, errors } = await openList(browser, stub.baseUrl);

    // ---- 1. the arithmetic ----
    const active = (args) => page.evaluate((a) => Math.round(activeStepSecondsLeft(a) * 1000) / 1000, args);
    const step = { usual: 1000, progress: 0, sinceProgress: 0, elapsed: null, part: 1 };
    eq("a step just begun", await active(step), 1000);
    eq("a step without parts, 400 s in", await active({ ...step, sinceProgress: 400, elapsed: 0 }), 600);
    eq("a step over its time keeps a share of the overrun", await active({ ...step, sinceProgress: 2000, elapsed: 0 }), 300);
    eq("half done at the usual pace", await active({ ...step, progress: 0.5, elapsed: 500, part: 0.25 }), 500);
    // 1.5 times the usual pace, half believed: 1000 * (0.5 * 1.5 + 0.5) / 2
    eq("half done, slower", await active({ ...step, progress: 0.5, elapsed: 750, part: 0.25 }), 625);
    eq("a night of waiting counts as twice the time at most", await active({ ...step, progress: 0.5, elapsed: 36000, part: 0.25 }), 750);
    eq("half done, resumed: its own pace is not known", await active({ ...step, progress: 0.5, part: 0.25 }), 500);
    eq("the time runs on within a part", await active({ ...step, progress: 0.5, sinceProgress: 100, part: 0.25 }), 400);
    eq("and no further than its end", await active({ ...step, progress: 0.5, sinceProgress: 1500, part: 0.25 }), 250);
    const rounded = (seconds, shown = null) => page.evaluate(([s, was]) => roundedMinutesLeft(s, was), [seconds, shown]);
    eq("rounding", await Promise.all([20, 59, 90, 540, 1500, 1690, 3500, 4330, 12600].map((s) => rounded(s))), [0, 1, 2, 9, 25, 30, 60, 70, 210]);
    eq("a figure stays while the estimate is near it", [await rounded(1700, 25), await rounded(1300, 25), await rounded(1740, 25), await rounded(1200, 25)], [25, 25, 30, 20]);
    eq("texts", await page.evaluate(() => [0, 1, 25, 60, 80].map(timeLeftText)), [
      "less than a minute left", "about 1 min left", "about 25 min left", "about 1 h left", "about 1 h 20 min left",
    ]);

    // ---- 2. which rows say it ----
    eq("a run in the middle of its windows", await leftOf(page, 0), "about 30 min left");
    for (const [n, what] of [[1, "queued"], [2, "waiting for a slot"], [3, "paused"], [4, "waiting for names"], [5, "failed"], [6, "of unknown length"]]) {
      eq(`a run ${what}`, await leftOf(page, n), "");
    }
    eq("a resumed step", await leftOf(page, 7), "about 40 min left"); // 18 + 24
    eq("with the voices", await leftOf(page, 10), "about 1 h 10 min left"); // 12 + 6 + 36 + 12 + half a minute
    eq("without the voices", await leftOf(page, 11), "about 1 h left"); // 60 and a half

    // ---- 3. the bar ----
    // A minute: 58 s of steps done, of 58 + 12 + 30 + 36 + 12; ten hours: 58 of 36088.
    eq("the bar of a minute's recording", await percentOf(page, 8), "39%");
    // There is nothing to download: 8 of 98.
    eq("the bar of an uploaded minute", await percentOf(page, 12), "8%");
    eq("the bar of ten hours", await percentOf(page, 9), "0%");

    // ---- 2. it follows events ----
    const task0 = { task_id: id(0) };
    const becomes = (what, n, want) => until(async () => (await leftOf(page, n)) === want, 4000)
      .then(async (ok) => { if (!ok) failures.push(`${what}: "${await leftOf(page, n)}", expected "${want}"`); });
    if (!(await until(() => stub.eventConnections() >= 1, 5000))) failures.push("no event stream");
    // 3 of 4 windows after 18 min: 36 min become 27, 6.75 of them left; and 12.
    stub.push("summary_progress", { ...task0, data: { current: 3, total: 5 } });
    await becomes("a window done sooner than usual", 0, "about 20 min left");
    stub.push("task_status", { ...task0, data: { status: "waiting", queue: "gpu", recording_id: "rec-0" } });
    await becomes("waiting for a slot", 0, "");
    stub.push("task_status", { ...task0, data: { status: "running", recording_id: "rec-0" } });
    await becomes("running again", 0, "about 20 min left");
    for (const [step, status] of [["summarize_windows", "completed"], ["pack_window_notes", "completed"], ["summarize_final", "running"]]) {
      stub.push("step", { ...task0, data: { name: step, status } });
    }
    await becomes("only the summary left", 0, "about 10 min left"); // 12
    const later = (minutes) => page.evaluate(([taskId, ms]) => {
      const runtime = findTaskEl(taskId)._runtime;
      return runTimeLeftText(runtime, Date.now() + ms);
    }, [id(0), minutes * 60000]);
    eq("7 min on", await later(7), "about 5 min left");
    eq("2 min over its time", await later(14), "about 2 min left");
    eq("48 min over its time", await later(60), "about 9 min left");

    const waited = await page.evaluate((taskId) => {
      const runtime = findTaskEl(taskId)._runtime;
      const now = Date.now();
      timeLeftMemory.get(runtime.id).shown = null; // what the look ahead above left
      runtime.baseStatus = "waiting";
      runTimeLeftText(runtime, now);
      runtime.baseStatus = "running";
      return runTimeLeftText(runtime, now + 3600000);
    }, id(0));
    eq("an hour's wait for a slot is not taken for progress", waited, "about 10 min left");

    rows[6].stats = { recording_seconds: HOUR };
    rows[6].steps = task(6, "running", { done: ["download"] }).steps;
    stub.push("step", { task_id: id(6), data: { name: "download", status: "completed" } });
    await becomes("the length is known after the download", 6, "about 1 h left");
    if (errors.length) failures.push("list: " + errors.join("; "));
    await page.close();

    // ---- 4. too few measurements ----
    // Of the voices only: that run says nothing, the others do.
    const some = structuredClone(WEIGHTS);
    delete some.step_seconds_per_audio_second.diarize;
    const few = await start(rows, { weights: some });
    const fewList = await openList(browser, few.baseUrl);
    eq("the voices are not measured", [await leftOf(fewList.page, 10), await leftOf(fewList.page, 11)], ["", "about 1 h left"]);
    await fewList.page.close();
    const none = await start(rows, { weights: { weights: WEIGHTS.weights, final_summary_fallback: 500 } });
    const noneList = await openList(browser, none.baseUrl);
    eq("nothing is measured", await Promise.all(rows.map((_, n) => leftOf(noneList.page, n))), rows.map(() => ""));
    if (!/^\d+%$/.test(await percentOf(noneList.page, 11))) failures.push("without measurements the bar shows no percentage");
    if (noneList.errors.length) failures.push("no measurements: " + noneList.errors.join("; "));
    await noneList.page.close();

    // ---- 5. a clock three hours fast ----
    const final = task(0, "running", { done: TO_FINAL, running: "summarize_final", started: 360 });
    const skewed = await start([final]);
    const skewedList = await openList(browser, skewed.baseUrl, {
      init: () => { const now = Date.now; Date.now = () => now() + 3 * 3600 * 1000; },
    });
    eq("with a clock three hours fast", await leftOf(skewedList.page, 0), "about 6 min left");
    await skewedList.page.close();

    // ---- 6. the languages, wide and narrow ----
    // 60 min for an hour of recording, 2.33 of them here, and half a minute.
    const long = task(0, "running", {
      done: HEAD, running: "transcribe_segments", length: 2.33 * HOUR, transcribe: [0, 30],
      source_title: "A recording with a rather long name that does not fit",
      tags: [{ id: "t1", name: "meeting" }, { id: "t2", name: "a rather long tag" }],
    });
    const wide = await start([long]);
    const texts = { en: "about 2 h 20 min left", de: "noch etwa 2 Std. 20 Min.", ru: "осталось ~2 ч 20 мин" };
    for (const [locale, want] of Object.entries(texts)) {
      for (const width of [1100, 375]) {
        const list = await openList(browser, wide.baseUrl, { width, locale });
        eq(`${locale} at ${width}`, await leftOf(list.page, 0), want);
        const box = await list.page.evaluate(() => {
          const row = document.querySelector("#task-list .task");
          const el = row.querySelector(".list-row-time-left");
          const r = el.getBoundingClientRect();
          const outer = row.getBoundingClientRect();
          const state = row.querySelector(".list-row-state").getBoundingClientRect();
          return {
            whole: el.scrollWidth <= el.clientWidth + 1 && r.width > 0 && r.left >= outer.left && r.right <= outer.right,
            state: Math.round(state.width),
            covers: r.left < state.right && state.left < r.right && r.top < state.bottom && state.top < r.bottom,
            sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          };
        });
        eq(`${locale} at ${width}: wholly in the row`, box.whole, true);
        eq(`${locale} at ${width}: over the step`, box.covers, false);
        eq(`${locale} at ${width}: sideways`, box.sideways, 0);
        if (box.state < 150) failures.push(`${locale} at ${width}: the step has only ${box.state} px left`);
        await list.page.close();
      }
    }
    const ru = await openList(browser, wide.baseUrl, { locale: "ru" });
    eq("ru texts", await ru.page.evaluate(() => [0, 1, 2, 25, 60].map(timeLeftText)), [
      "осталось меньше минуты", "осталась ~1 мин", "осталось ~2 мин", "осталось ~25 мин", "осталось ~1 ч",
    ]);
    await ru.page.close();

    // ---- 8. joining late, missing events ----
    const TO_TEXT = [...HEAD, "transcribe_segments", "merge_transcript", "prepare_llama_model", "prepare_summary_chunks"];
    const late = [
      // Three hours in the queue for the GPU, before the page was opened.
      task(0, "waiting", { done: TO_FINAL, running: "summarize_final", started: 3 * HOUR, queue: "gpu" }),
      // Half of the windows, the last one an unknown while ago: a part at most.
      task(1, "running", { ...windows, started: 5 * HOUR, summary: [2, 5] }),
      task(2, "running", { running: "download", length: null }),
      task(3, "running", { done: TO_FINAL, running: "summarize_final" }),
      task(4, "running", { done: HEAD, running: "transcribe_segments" }),
      task(5, "running", { ...windows, started: 1080, updated: 0, summary: [2, 5] }),
      task(6, "running", { done: HEAD, running: "transcribe_segments", started: 180, updated: 0, transcribe: [3, 12] }),
      task(7, "running", { done: HEAD, running: "transcribe_segments", started: 3600, transcribe: [3, 3], updated: 0 }),
      task(8, "queued", { done: TO_FINAL }),
      task(9, "running", { done: HEAD.slice(0, 1), running: "extract_audio", length: null }),
      ...[10, 11].map((n) => task(n, "running", { done: [...TO_WINDOWS, "summarize_windows", "pack_window_notes"], running: "summarize_final", diarize: true, transcribe: [12, 12] })),
      task(12, "running", { done: TO_FINAL, running: "summarize_final", tags: [{ id: "t1", name: "old" }] }),
      task(13, "queued", { done: TO_FINAL }),
    ];
    let held = null; // answers to the read of run `heldRun`, while the test holds them
    let heldRun = 2;
    let refuse = 0; // how many reads of run 13 fail
    let reads = 0;
    const lateStub = await start(late, {
      onRequest: async (req, res, { path }) => {
        if (path === `/api/tasks/${id(13)}`) {
          reads += 1;
          if (refuse-- > 0) { res.statusCode = 500; res.end("{}"); return true; }
        }
        if (path !== `/api/tasks/${id(heldRun)}` || !held) return false;
        const answer = JSON.stringify(late[heldRun]); // as it was when asked
        await new Promise((go) => held.push(go));
        res.setHeader("Content-Type", "application/json");
        res.end(answer);
        return true;
      },
    });
    const { page: phone, errors: lateErrors } = await openList(browser, lateStub.baseUrl, { width: 375 });
    if (!(await until(() => lateStub.eventConnections() >= 1, 5000))) failures.push("late: no event stream");
    const shows = async (what, n, want) => {
      if (!(await until(async () => (await leftOf(phone, n)) === want, 4000))) {
        failures.push(`${what}: "${await leftOf(phone, n)}", expected "${want}"`);
      }
    };
    const status = (n, value, extra = {}) => lateStub.push("task_status", { task_id: id(n), data: { status: value, recording_id: `rec-${n}`, ...extra } });

    // The pace of five hours counts double at most: 27 min of windows less one, and 12.
    eq("a step long under way", await leftOf(phone, 1), "about 30 min left");
    eq("loaded while it waits", await leftOf(phone, 0), "");
    status(0, "running");
    await shows("the wait it was loaded in is no work", 0, "about 10 min left");

    const height = (n) => phone.evaluate((taskId) => Math.round(findTaskEl(taskId).getBoundingClientRect().height), id(n));
    const before = await height(0);
    status(0, "waiting", { queue: "gpu" });
    await shows("waiting again", 0, "");
    eq("the row keeps its height while the run waits", await height(0), before);

    // Read in the middle of the transcription: 3 of 12 segments, in their usual
    // time. 9 min of it, and 48.5 of the rest.
    eq("in the middle of the transcription", [await leftOf(phone, 6), await percentOf(phone, 6)], ["about 55 min left", "6%"]);
    // The cut is not known to the read; the next event says it.
    eq("before the total is known", [await leftOf(phone, 4), await percentOf(phone, 4)], ["about 1 h left", "2%"]);
    lateStub.push("transcribe_progress", { task_id: id(4), data: { segment_index: 6, total: 12 } });
    await shows("the total comes with an event", 4, "about 55 min left"); // 4.5 at a faster pace, 48.5
    // A total that was too small: three of three, then six of twelve.
    eq("a wrong total", await leftOf(phone, 7), "about 50 min left");
    lateStub.push("transcribe_progress", { task_id: id(7), data: { segment_index: 6, total: 12 } });
    await shows("and the right one", 7, "about 1 h left"); // twice the usual pace at most: 9 and 48.5
    eq("a step an edit runs anew, in the same attempt", await phone.evaluate((taskId) => {
      const runtime = findTaskEl(taskId)._runtime;
      const now = Date.now();
      const memory = { key: "summarize_final#1", progress: 0, at: now - 3600000 };
      Object.assign(runtime, { currentStepName: "summarize_final", currentStepStartedAt: now - 60000, updatedAt: null });
      runtime.stepStatusByName.summarize_final = "running";
      runtime.stepAttempts.summarize_final = 1;
      rememberActiveStep(memory, runtime, "summarize_final", 0, now);
      return (now - memory.at) / 1000;
    }, id(7)), 60);

    // The run waits for a slot while the read after the download is under way.
    held = [];
    late[2] = task(2, "queued", { done: ["download"] });
    lateStub.push("step", { task_id: id(2), data: { name: "download", status: "completed" } });
    if (!(await until(() => held.length === 1, 4000))) failures.push("no read after the download");
    status(2, "waiting", { queue: "ffmpeg" });
    status(2, "running");
    lateStub.push("step", { task_id: id(2), data: { name: "extract_audio", status: "running" } });
    await until(() => phone.evaluate((taskId) => findTaskEl(taskId)._runtime.currentStepName === "extract_audio", id(2)), 4000);
    const releases = held;
    held = null;
    releases.forEach((go) => go());
    await shows("the length from a read a status overtook", 2, "about 1 h left");
    eq("and the step stays the event's", await phone.evaluate((taskId) => {
      const runtime = findTaskEl(taskId)._runtime;
      return [runtime.baseStatus, runtime.currentStepName, runtime.stepStatusByName.extract_audio];
    }, id(2)), ["running", "extract_audio", "running"]);

    // An edit elsewhere: the run is queued, and starts from the transcription.
    late[3] = task(3, "running", { done: HEAD });
    status(3, "queued");
    status(3, "running");
    lateStub.push("step", { task_id: id(3), data: { name: "transcribe_segments", status: "running" } });
    await shows("an edit that starts from an earlier stage", 3, "about 1 h left");

    // The same for a run edited in the queue, which nothing announces. A read
    // may be faster than the step's event: it is still the first attempt.
    late[8] = task(8, "running", { done: HEAD, running: "transcribe_segments", transcribe: [0, 12] });
    status(8, "running");
    await shows("an edit in the queue", 8, "about 1 h left");
    lateStub.push("step", { task_id: id(8), data: { name: "transcribe_segments", status: "running" } });
    lateStub.push("transcribe_progress", { task_id: id(8), data: { segment_index: 3, total: 12 } });
    await until(() => phone.evaluate((taskId) => findTaskEl(taskId)._runtime.transcribe.current === 3, id(8)), 4000);
    eq("the attempt a read knew before its event", await phone.evaluate(
      (taskId) => findTaskEl(taskId)._runtime.stepAttempts.transcribe_segments, id(8)), 1);

    // What the steps had reached goes with an edit that runs them anew: with
    // the read of the edited run, or with the step's event when that is first.
    const reached = (n) => phone.evaluate((taskId) => {
      const { transcribe, diarize } = findTaskEl(taskId)._runtime;
      return [transcribe.current, transcribe.total, diarize.peak];
    }, id(n));
    const stepIs = (n, step, want) => until(() => phone.evaluate(
      ([taskId, name, status]) => (findTaskEl(taskId)._runtime.stepStatusByName[name] || "") === status, [id(n), step, want]), 4000);
    for (const n of [10, 11]) lateStub.push("diarize_progress", { task_id: id(n), data: { step: "embeddings", completed: 9, total: 9 } });
    await until(async () => (await reached(11))[2] === 1, 4000);
    eq("before the edits", [await reached(10), await reached(11)], [[12, 12, 1], [12, 12, 1]]);
    await phone.evaluate((taskId) => { findTaskEl(taskId)._runtime.stepAttempts.transcribe_segments = 1; }, id(11));
    for (const n of [10, 11]) late[n] = task(n, "running", { done: HEAD, diarize: true, transcribe: [0, 12] });
    status(10, "queued");
    status(10, "running");
    if (!(await stepIs(10, "diarize", ""))) failures.push("the edited run was not read");
    eq("an edit's read takes back what the steps reached", await reached(10), [0, 12, 0]);
    held = [];
    heldRun = 11;
    status(11, "queued");
    status(11, "running");
    if (!(await until(() => held.length === 1, 4000))) failures.push("no read of the edited run");
    for (const step of ["transcribe_segments", "diarize"]) lateStub.push("step", { task_id: id(11), data: { name: step, status: "running" } });
    if (!(await stepIs(11, "diarize", "running"))) failures.push("the step's event did not come");
    eq("so does the step's event", await reached(11), [0, 0, 0]);
    held.forEach((go) => go());
    held = null;
    if (!(await stepIs(11, "merge_transcript", ""))) failures.push("the overtaken read was not taken");
    eq("and the read it overtook changes nothing", await reached(11), [0, 12, 0]);
    eq("the step is at its first attempt again", await phone.evaluate(
      (taskId) => findTaskEl(taskId)._runtime.stepAttempts.transcribe_segments, id(11)), 1);

    // The read of a started run fails: each step event tries once more.
    late[13] = task(13, "running", { done: HEAD, running: "transcribe_segments" });
    refuse = 2;
    status(13, "running");
    if (!(await until(() => phone.evaluate((taskId) => findTaskEl(taskId)._runtime.readFailed === true, id(13)), 4000))) failures.push("the failed read left no mark");
    const again = () => lateStub.push("step", { task_id: id(13), data: { name: "transcribe_segments", status: "running" } });
    again();
    await until(() => reads === 2, 4000);
    await new Promise((r) => setTimeout(r, 400));
    eq("one event, one more read", reads, 2);
    again();
    await shows("a failed read is made up for", 13, "about 1 h left");
    again();
    await new Promise((r) => setTimeout(r, 400));
    eq("and then no more", reads, 3);

    // The read after the download failed; the next step's end reads again.
    late[9] = task(9, "running", { done: HEAD.slice(0, 2) });
    lateStub.push("step", { task_id: id(9), data: { name: "extract_audio", status: "completed" } });
    await shows("the length after a later step", 9, "about 1 h left");

    // Asleep while the run went on to its summary, and another was edited.
    late[5] = task(5, "running", { done: TO_FINAL, running: "summarize_final" });
    late[4] = task(4, "waiting", { done: TO_TEXT, queue: "gpu", running: "summarize_windows", summary: [1, 5] });
    await phone.evaluate(() => resyncAfterReconnect());
    eq("after a reconnect", [await leftOf(phone, 5), await leftOf(phone, 4)], ["about 10 min left", ""]);
    // 98 s of steps, 720 of transcription and a quarter of 2160, of 3688 s.
    eq("and the bar", await percentOf(phone, 4), await phone.evaluate(() => `${Math.round((50 + 2 + 1 + 1 + 4 + 720 + 30 + 540) / (58 + 720 + 30 + 2160 + 720) * 100)}%`));

    // A read asked before the reconnect's answers after it. Meanwhile the tag
    // manager renamed a tag, which neither answer knows.
    held = [];
    heldRun = 12;
    const slow = phone.evaluate((taskId) => refreshTaskInPlace(taskId), id(12));
    if (!(await until(() => held.length === 1, 4000))) failures.push("no read to hold");
    late[12] = { ...late[12], status: "paused" };
    await phone.evaluate((taskId) => setCardTags(findTaskEl(taskId), [{ id: "t1", name: "new" }]), id(12));
    await phone.evaluate(() => resyncAfterReconnect());
    const now12 = () => phone.evaluate((taskId) => {
      const { baseStatus, tags } = findTaskEl(taskId)._runtime;
      return [baseStatus, tags.map((tag) => tag.name)];
    }, id(12));
    eq("the reconnect's read", await now12(), ["paused", ["new"]]);
    held.forEach((go) => go());
    held = null;
    await slow;
    eq("an older read's answer after it", await now12(), ["paused", ["new"]]);
    if (lateErrors.length) failures.push("late: " + lateErrors.join("; "));
    await phone.close();

    // ---- 7. the recording page ----
    const rec = recording("0f0f0f0f-7777-4222-8333-000000000001", {
      source_task_id: final.id, state: "processing", has_transcript: false, has_media: false,
    });
    const api = recordApi([rec]);
    delete api[`/api/recordings/${rec.id}`];
    let measured = null; // releases the answer with the measurements
    const own = await start([{ ...final, recording_id: rec.id }], {
      api,
      onRequest: async (req, res, { path }) => {
        if (path === "/api/progress-weights") await new Promise((go) => { measured = go; });
        const json = (body) => { res.setHeader("Content-Type", "application/json"); res.end(JSON.stringify(body)); return true; };
        if (req.method !== "GET") return false;
        if (path === `/api/recordings/${rec.id}` || path === `/api/recordings/by-task/${final.id}`) return json(rec);
        return answerLookup(res, path);
      },
    });
    for (const width of [1100, 375]) {
      const { page: record, errors: recordErrors } = await openRecordPage(browser, `${own.baseUrl}/r/${rec.id}`, {
        allowStatus: (p, s) => s === 404,
      });
      await record.setViewportSize({ width, height: 800 });
      const stripText = () => record.evaluate(() => document.querySelector("#record-progress .record-progress-time-left").textContent);
      const drawn = await until(() => record.evaluate(() => !document.querySelector("#record-progress").hidden), 5000);
      eq(`record at ${width}: drawn before the measurements, without a figure`, [drawn, await stripText()], [true, ""]);
      measured();
      if (!(await until(async () => (await stripText()) !== "", 5000))) failures.push(`record at ${width}: no time left`);
      eq(`record at ${width}`, await stripText(), "about 6 min left");
      eq(`record at ${width}: sideways`, await record.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), 0);
      // Two minutes on, and no event came: the page's own tick follows.
      await record.evaluate(() => { const now = Date.now; Date.now = () => now() + 120000; });
      if (!(await until(async () => (await stripText()) === "about 4 min left", 4000))) {
        failures.push(`record at ${width}: two minutes on it says "${await stripText()}"`);
      }
      if (recordErrors.length) failures.push(`record at ${width}: ` + recordErrors.join("; "));
      await record.close();
    }
  } finally {
    await browser.close();
    stubs.forEach((stub) => stub.close());
  }
  return failures;
}
