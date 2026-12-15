// "About processing" on the recording page (vts-6ybt, spec decision 16): the
// history of the recording's runs, newest first and expanded, the earlier ones
// collapsed; each with its parameters, steps and timings; then the log once.
// It replaces the page's Log tab and the task About dialog, so it also holds
// the assertions of the scenarios deleted with the dialog and the card:
// about-dialog-live-steps, about-dialog-redesign, task-about-dialog,
// multi-file-about, log-timestamps-local, task-worktime-excludes-pause and the
// file-count block of upload-toast-progress.
//
//  a. Two details.record-run in the order /runs answers; only the newest is
//     open. Each summary names the date, a status chip and the work time.
//  b. The newest run's parameter table: language "RU", yes/no icons with an
//     accessible label, the user prompt's NAME (from /api/prompts: a running
//     run has no prompt_results yet), and the values in one column. The
//     finished run shows its results with per-prompt timings.
//  c. The steps in pipeline order (the API sorts them by name), each with its
//     outcome and the finished ones with their duration.
//     Work time (moved here from the removed task card): the sum of the step
//     durations plus the running step's elapsed time, so the hour the run sat
//     paused between steps is not in it; it keeps counting while the run runs.
//  d. A step event re-reads the runs: transcribe_segments turns completed
//     (class and outcome text) and the next step shows as running, without a
//     page reload; the facts stay, as the same nodes (a reader's selection
//     survives); the reader's open/closed choice per run survives the
//     re-render; a task_status event changes the chip and the status row.
//  e. The multi-file run lists its files in concat order with the order rule
//     and reports "3 files"; the single-file run shows neither.
//  f. The log is shown once, for the newest run, with its stamps in local
//     time (Europe/Berlin: crossing midnight moves the date; a timestamp
//     inside a message stays).
//  g. A recording whose /runs is [] has no processing tab.
//  h. #task-about-dialog is gone from the page.
//  j. A paused run whose interrupted step is still "running" shows the
//     server's work time and does not count on (only a running run counts).
//  i. Phone 375 px: neither the page nor the panel scrolls sideways, with a
//     long source URL and a long log line.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-about-processing";

const REC_ID = "0e0e0e0e-8888-4000-8000-000000000001";
const BARE_ID = "0e0e0e0e-8888-4000-8000-000000000002";
const PAUSED_ID = "0e0e0e0e-8888-4000-8000-000000000003";
const PAUSED_RUN = "0e0e0e0e-8888-4000-8000-0000000000a3";
const NEW_RUN = "0e0e0e0e-8888-4000-8000-0000000000a2";
const OLD_RUN = "0e0e0e0e-8888-4000-8000-0000000000a1";
const LONG_URL = "https://example.com/" + "a-very-long-path-segment-".repeat(12) + "end";

const isoAgo = (seconds) => new Date(Date.now() - seconds * 1000).toISOString();
const step = (name, status, started_at = null, finished_at = null) => ({ name, status, started_at, finished_at });

// "MM:SS" or "H:MM:SS" back to seconds.
function seconds(label) {
  const parts = String(label || "").trim().split(":").map(Number);
  if (!parts.length || parts.some((n) => !Number.isFinite(n))) return null;
  return parts.reduce((acc, n) => acc * 60 + n, 0);
}

// Berlin is UTC+2 in August: 13:37 -> 15:37, 22:30 -> 00:30 the next day.
const LOG =
  "2026-08-18 13:37:02,579 INFO step started\n" +
  "2026-08-18 22:30:00,000 INFO late step\n" +
  "2026-08-18 13:40:00,000 INFO copied file 2026-01-01 00:00:00,000 to outputs\n" +
  "2026-08-18 13:41:00,000 INFO " + "x".repeat(400) + "\n";

function newRun() {
  // download took 30 s an hour ago; the run then sat paused for an hour;
  // extract_audio and detect_language ran since, and transcribe_segments
  // started 5 s ago. Work time ≈ 30 + 5 + 10 + 5 = 50 s, the span ≈ 3635 s.
  return {
    id: NEW_RUN, status: "running", queue: null, queue_position: null,
    source_url: "file://a.mp3", source_title: "Board meeting",
    created_at: isoAgo(3640), updated_at: isoAgo(5),
    options: {
      language: "ru", audio_only: false, transcript: true, diarize: false,
      prompts: [{ source: "user", id: "u1" }],
      source_files: [
        { name: "a.mp3", offset_sec: 0, duration_sec: 10 },
        { name: "b.mp3", offset_sec: 10, duration_sec: 12 },
        { name: "c.mp3", offset_sec: 22, duration_sec: 8 },
      ],
      source_files_order: "filename",
    },
    // As the API sends them: sorted by name, not by the pipeline.
    steps: [
      step("detect_language", "completed", isoAgo(20), isoAgo(10)),
      step("download", "completed", isoAgo(3630), isoAgo(3600)),
      step("extract_audio", "completed", isoAgo(30), isoAgo(25)),
      step("transcribe_segments", "running", isoAgo(5)),
    ],
    capabilities: {},
    progress: { transcribe: { current: 1, total: 4 } },
    stats: { media_seconds: 30, media_bytes: 4000 },
  };
}

const OLD = {
  id: OLD_RUN, status: "completed", queue: null, queue_position: null,
  source_url: LONG_URL, source_title: "Board meeting",
  created_at: "2026-08-01T10:00:00Z", updated_at: "2026-08-01T10:03:30Z",
  options: {
    language: "en", audio_only: true, transcript: true, diarize: true,
    prompts: [{ source: "user", id: "u1" }],
    prompt_results: [{ source: "user", id: "u1", name: "My memo", path: "/x.md", status: "completed" }],
    source_files: [{ name: "solo.m4a", offset_sec: 0, duration_sec: 300 }],
  },
  steps: [
    step("download", "completed", "2026-08-01T10:00:00Z", "2026-08-01T10:00:30Z"),
    step("finalize:user:u1", "completed", "2026-08-01T10:02:00Z", "2026-08-01T10:03:30Z"),
  ],
  capabilities: {},
  progress: {},
  stats: { processing_seconds: 210, transcript_chars: 1000, redacted_chars: 800, summary_chars: 300,
           media_seconds: 300, media_bytes: 1048576 },
};

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);

  let current = newRun();
  const runs = () => [current, OLD];
  const api = recordApi(
    [
      recording(REC_ID, { source_task_id: NEW_RUN, state: "processing", has_transcript: false }),
      recording(BARE_ID),
      recording(PAUSED_ID, { source_task_id: PAUSED_RUN, state: "processing" }),
    ],
    {
      [BARE_ID]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }],
      [PAUSED_ID]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }],
    },
  );
  api["/api/prompts"] = [{ source: "user", id: "u1", name: "My memo", editable: true }];
  api[`/api/tasks/${NEW_RUN}/log`] = LOG;
  api[`/api/tasks/${OLD_RUN}/log`] = "the old run's log";
  api[`/api/recordings/${BARE_ID}/runs`] = [];
  // A run paused (or canceled, or re-queued) while a step ran: the server
  // leaves that step "running" with no finish. It is not working, so its
  // figure is the server's and it does not count on.
  const paused = {
    id: PAUSED_RUN, status: "paused", queue: null, queue_position: null,
    source_url: "http://x/paused", source_title: "Paused", created_at: isoAgo(7300), updated_at: isoAgo(3600),
    options: { transcript: true, prompts: [] },
    steps: [
      step("download", "completed", isoAgo(7300), isoAgo(7270)),
      step("extract_audio", "running", isoAgo(7200)),
    ],
    capabilities: {}, progress: {}, stats: { processing_seconds: 42 },
  };
  api[`/api/recordings/${PAUSED_ID}/runs`] = [paused];
  api[`/api/tasks/${PAUSED_RUN}`] = paused;
  api[`/api/tasks/${PAUSED_RUN}/log`] = "2026-08-18 13:37:02,579 INFO paused";

  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(30), [`/api/recordings/${BARE_ID}/media`]: silentWav(30), [`/api/recordings/${PAUSED_ID}/media`]: silentWav(30) },
    onRequest(req, res, { path }) {
      const answer = (body) => {
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify(body));
        return true;
      };
      if (req.method === "GET" && path === `/api/recordings/${REC_ID}/runs`) return answer(runs());
      if (req.method === "GET" && path === `/api/tasks/${NEW_RUN}`) return answer(current);
      return req.method === "GET" && answerLookup(res, path);
    },
  });
  const browser = await launch();
  const missing = (p, s) => s === 404 && /\/text\/(summary|redacted)$|\/entries$/.test(p);

  async function openTab(page) {
    const tab = await page.waitForSelector("#record-tab-processing", { timeout: 8000 }).then(() => true, () => false);
    if (!tab) return false;
    await page.click("#record-tab-processing");
    return page.waitForFunction(
      () => document.querySelectorAll("#record-panel-processing details.record-run").length === 2
        && (document.querySelector("#record-panel-processing .record-log")?.textContent || "").includes("INFO"),
      null, { timeout: 5000 },
    ).then(() => true, () => false);
  }

  const readRuns = (page) => page.evaluate(() =>
    [...document.querySelectorAll("#record-panel-processing details.record-run")].map((d) => ({
      id: d.dataset.taskId,
      open: d.open,
      summary: (d.querySelector("summary")?.textContent || "").replace(/\s+/g, " ").trim(),
      chip: d.querySelector("summary .task-status")?.className || "",
      time: (d.querySelector("summary .record-run-time")?.textContent || "").trim(),
      steps: [...d.querySelectorAll(".about-step-row")].map((r) => ({
        name: (r.querySelector(".about-step-name")?.textContent || "").trim(),
        state: (r.querySelector(".about-step-state")?.textContent || "").trim(),
        time: (r.querySelector(".about-step-time")?.textContent || "").trim(),
        cls: r.className,
      })),
    })));

  try {
    // ---- the page, desktop, Berlin ----
    {
      const context = await browser.newContext({ viewport: { width: 1100, height: 900 }, timezoneId: "Europe/Berlin" });
      const { page, errors } = await openRecordPage(context, `${stub.baseUrl}/r/${REC_ID}`, { allowStatus: missing });
      if (!(await openTab(page))) {
        fail("the processing tab never showed two runs and the log");
        await context.close();
        return failures;
      }

      // h
      if (await page.evaluate(() => !!document.getElementById("task-about-dialog"))) fail("h: #task-about-dialog still exists");

      // a
      let list = await readRuns(page);
      if (JSON.stringify(list.map((r) => [r.id, r.open])) !== JSON.stringify([[NEW_RUN, true], [OLD_RUN, false]])) {
        fail(`a: expected the newest run open and the older closed, got ${JSON.stringify(list.map((r) => [r.id, r.open]))}`);
      }
      if (!/status-running/.test(list[0].chip) || !/running/.test(list[0].summary)) fail(`a: newest run's chip: ${JSON.stringify(list[0])}`);
      if (!/status-completed/.test(list[1].chip) || !/completed/.test(list[1].summary)) fail(`a: older run's chip: ${JSON.stringify(list[1])}`);
      if (!list[1].summary.startsWith("Run of ")) fail(`a: summary heading: ${JSON.stringify(list[1].summary)}`);
      if (list[1].time !== "03:30") fail(`a: the finished run's work time: expected 03:30, got ${JSON.stringify(list[1].time)}`);

      // c: work time excludes the pause, and counts on
      const work = seconds(list[0].time);
      if (work === null) fail(`c: the running run shows no work time: ${JSON.stringify(list[0].time)}`);
      else if (work >= 300) fail(`c: the work time counts the hour paused between steps: ${list[0].time} (${work}s), expected ~50s`);
      else if (work < 45) fail(`c: the work time dropped finished steps: ${list[0].time} (${work}s), expected ~50s`);
      const ticked = await page.waitForFunction(
        (before) => {
          const label = document.querySelector("#record-panel-processing details.record-run .record-run-time")?.textContent || "";
          const p = label.trim().split(":").map(Number);
          return p.reduce((a, n) => a * 60 + n, 0) > before;
        },
        work ?? 0, { timeout: 3000 },
      ).then(() => true, () => false);
      if (!ticked) fail("c: the running run's work time does not count on");

      // c: steps
      const names = list[0].steps.map((s) => s.name);
      const want = ["1. Media download", "2. Audio extraction", "3. Language detection", "4. Segment transcription"];
      if (JSON.stringify(names) !== JSON.stringify(want)) fail(`c: steps not in pipeline order: ${JSON.stringify(names)}`);
      const times = list[0].steps.map((s) => s.time);
      if (JSON.stringify(times.slice(0, 3)) !== JSON.stringify(["00:30", "00:05", "00:10"])) fail(`c: step durations: ${JSON.stringify(times)}`);
      if (!/status-running/.test(list[0].steps[3]?.cls || "")) fail(`c: transcribe_segments should be running: ${JSON.stringify(list[0].steps[3])}`);

      // b
      const facts = await page.evaluate(() => {
        const d = document.querySelector("#record-panel-processing details.record-run");
        const q = (s) => d.querySelector(s);
        const bool = (s) => ({ cls: q(s)?.className || "", svg: !!q(s)?.querySelector("svg"), aria: q(s)?.getAttribute("aria-label") || "" });
        return {
          language: (q(".about-language")?.textContent || "").trim(),
          prompts: (q(".about-prompts")?.textContent || "").trim(),
          audio: bool(".about-audio-only"),
          transcript: bool(".about-transcript"),
          resultsShown: !!q(".about-results-section") && getComputedStyle(q(".about-results-section")).display !== "none",
          xs: [...d.querySelectorAll(".about-facts .about-row:not(.hidden) .about-value")].map((v) => Math.round(v.getBoundingClientRect().left)),
          worktime: (q(".about-total-time")?.textContent || "").trim(),
          worktimeShown: !q(".about-row-worktime")?.classList.contains("hidden"),
        };
      });
      if (facts.language !== "RU") fail(`b: language: ${JSON.stringify(facts.language)}`);
      if (facts.prompts !== "My memo") fail(`b: prompt names: ${JSON.stringify(facts.prompts)}`);
      if (!/is-no/.test(facts.audio.cls) || !facts.audio.svg || facts.audio.aria !== "no") fail(`b: audio-only icon: ${JSON.stringify(facts.audio)}`);
      if (!/is-yes/.test(facts.transcript.cls) || !facts.transcript.svg || facts.transcript.aria !== "yes") fail(`b: transcript icon: ${JSON.stringify(facts.transcript)}`);
      if (facts.resultsShown) fail("b: the results section shows for a running run");
      if (facts.xs.length < 5 || !facts.xs.every((x) => x === facts.xs[0])) fail(`b: values are not in one column: ${JSON.stringify(facts.xs)}`);
      if (!facts.worktimeShown || seconds(facts.worktime) === null || seconds(facts.worktime) >= 300) {
        fail(`b: the running run's processing-time row: ${JSON.stringify(facts)}`);
      }

      // e (and the finished run's results), once the older run is opened
      await page.click(`#record-panel-processing details.record-run[data-task-id="${OLD_RUN}"] > summary`);
      const files = await page.evaluate(([n, o]) => {
        const pick = (id) => document.querySelector(`#record-panel-processing details.record-run[data-task-id="${id}"]`);
        const one = (d) => {
          const el = d.querySelector(".about-source-files");
          return {
            text: el?.textContent || "",
            hidden: !el || el.classList.contains("hidden") || getComputedStyle(el).display === "none",
            media: (d.querySelector(".about-media")?.textContent || "").trim(),
          };
        };
        const old = pick(o);
        return {
          multi: one(pick(n)),
          single: one(old),
          timings: [...old.querySelectorAll(".about-prompt-timings tr")].map((tr) => [...tr.children].map((td) => td.textContent)),
          oldResults: getComputedStyle(old.querySelector(".about-results-section")).display !== "none",
        };
      }, [NEW_RUN, OLD_RUN]);
      if (files.multi.hidden || files.multi.text !== "Source files (ordered by file name): 1. a.mp3; 2. b.mp3; 3. c.mp3") {
        fail(`e: the multi-file run's source-files line: ${JSON.stringify(files.multi)}`);
      }
      if (!/^3 files\b/.test(files.multi.media)) fail(`e: the multi-file run does not report 3 files: ${JSON.stringify(files.multi.media)}`);
      if (!files.single.hidden) fail(`e: the single-file run shows a file list: ${JSON.stringify(files.single)}`);
      if (/file/i.test(files.single.media)) fail(`e: the single-file run reports a file count: ${JSON.stringify(files.single.media)}`);
      if (!files.oldResults) fail("b: the finished run hides its results");
      if (JSON.stringify(files.timings) !== JSON.stringify([["My memo", "01:30"]])) fail(`b: per-prompt timings: ${JSON.stringify(files.timings)}`);

      // f
      const log = await page.evaluate(() => ({
        blocks: document.querySelectorAll("#record-panel-processing .record-log").length,
        text: document.querySelector("#record-panel-processing .record-log")?.textContent || "",
        outside: !!document.querySelector("#record-panel-processing details .record-log"),
      }));
      if (log.blocks !== 1 || log.outside) fail(`f: the log should show once, after the runs: ${JSON.stringify({ blocks: log.blocks, outside: log.outside })}`);
      if (stub.requests.some((u) => u.startsWith(`/api/tasks/${OLD_RUN}/log`))) fail("f: the older run's log was read");
      if (!log.text.includes("2026-08-18 15:37:02,579")) fail(`f: first line not in local time: ${JSON.stringify(log.text.slice(0, 60))}`);
      if (!log.text.includes("2026-08-19 00:30:00,000")) fail("f: a 22:30 UTC line must read 00:30 the next day in Berlin");
      if (!log.text.includes("2026-01-01 00:00:00,000 to outputs")) fail("f: a timestamp inside a message was rewritten");

      // d: the reader closes the newest run, keeps the older open; a step event
      await page.click(`#record-panel-processing details.record-run[data-task-id="${NEW_RUN}"] > summary`);
      const stepState = (re) => page.evaluate(([id, src]) => {
        const rows = [...document.querySelectorAll(`#record-panel-processing details.record-run[data-task-id="${id}"] .about-step-row`)];
        const row = rows.find((r) => new RegExp(src).test(r.querySelector(".about-step-name")?.textContent || ""));
        return row ? { state: (row.querySelector(".about-step-state")?.textContent || "").trim(), cls: row.className } : null;
      }, [NEW_RUN, re.source]);
      const transcribeBefore = await stepState(/Segment transcription/);
      // The cells the reader may have selected: a re-read updates them in
      // place rather than building the block again (vts-4k1e).
      await page.evaluate((id) => {
        const d = document.querySelector(`#record-panel-processing details.record-run[data-task-id="${id}"]`);
        window.__idCell = d.querySelector(".about-id");
        window.__firstStep = d.querySelector(".about-step-row");
      }, NEW_RUN);
      current = newRun();
      current.steps[3] = step("transcribe_segments", "completed", isoAgo(5), isoAgo(0));
      current.steps.push(step("diarize", "running", isoAgo(0)));
      stub.push("step", { task_id: NEW_RUN, data: { name: "transcribe_segments", status: "completed" } });
      const pushed = stub.push("step", { task_id: NEW_RUN, data: { name: "diarize", status: "running" } });
      if (!pushed) fail("d: no event stream to push into");
      const followed = await page.waitForFunction((id) => {
        const rows = [...document.querySelectorAll(`#record-panel-processing details.record-run[data-task-id="${id}"] .about-step-row`)];
        return rows.some((r) => /Segment transcription/.test(r.textContent) && r.classList.contains("status-completed"));
      }, NEW_RUN, { timeout: 4000 }).then(() => true, () => false);
      if (!followed) fail("d: transcribe_segments did not turn completed after the step event");
      const transcribeAfter = await stepState(/Segment transcription/);
      if (!transcribeBefore || !transcribeAfter || transcribeBefore.state === transcribeAfter.state || transcribeAfter.state !== "completed") {
        fail(`d: the step's outcome text did not follow: ${JSON.stringify([transcribeBefore, transcribeAfter])}`);
      }
      const next = await stepState(/Speaker detection/);
      if (!next || !/status-running/.test(next.cls) || next.state !== "running") fail(`d: the next step does not show as running: ${JSON.stringify(next)}`);
      const kept = await page.evaluate((id) => {
        const d = document.querySelector(`#record-panel-processing details.record-run[data-task-id="${id}"]`);
        return {
          facts: d.querySelectorAll(".about-facts .about-row:not(.hidden)").length,
          idCell: window.__idCell?.isConnected === true && d.contains(window.__idCell),
          firstStep: window.__firstStep?.isConnected === true,
        };
      }, NEW_RUN);
      if (kept.facts < 5) fail(`d: the facts table was wiped by the live update: ${JSON.stringify(kept)}`);
      if (!kept.idCell) fail("d: the re-read built the run's facts again (a reader's selection would be lost)");
      if (!kept.firstStep) fail("d: the re-read built unchanged step rows again");
      list = await readRuns(page);
      if (JSON.stringify(list.map((r) => r.open)) !== JSON.stringify([false, true])) {
        fail(`d: the reader's open/closed choice did not survive the re-read: ${JSON.stringify(list.map((r) => r.open))}`);
      }

      // d: the run's status follows a task_status event, in the chip and the table
      current = { ...current, status: "completed", steps: current.steps.map((st) => (st.status === "running" ? { ...st, status: "completed", finished_at: isoAgo(0) } : st)) };
      stub.push("task_status", { task_id: NEW_RUN, data: { status: "completed" } });
      const statusFollowed = await page.waitForFunction((id) => {
        const d = document.querySelector(`#record-panel-processing details.record-run[data-task-id="${id}"]`);
        const chip = d?.querySelector("summary .task-status");
        return chip && chip.classList.contains("status-completed") && chip.textContent.trim() === "completed"
          && d.querySelector(".about-status")?.textContent.trim() === "completed";
      }, NEW_RUN, { timeout: 4000 }).then(() => true, () => false);
      if (!statusFollowed) {
        const seen = await page.evaluate((id) => {
          const d = document.querySelector(`#record-panel-processing details.record-run[data-task-id="${id}"]`);
          return { chip: d?.querySelector("summary .task-status")?.textContent, row: d?.querySelector(".about-status")?.textContent };
        }, NEW_RUN);
        fail(`d: the status did not follow a task_status event: ${JSON.stringify(seen)}`);
      }
      const reloads = stub.requests.filter((u) => u === `/r/${REC_ID}`).length;
      if (reloads !== 1) fail(`d: the page was loaded ${reloads} times`);
      if (errors.length) fail(`page: ${errors.join("; ")}`);
      await context.close();
    }

    // ---- g: no runs, no tab ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${BARE_ID}`, { allowStatus: missing });
      await page.waitForFunction(() => document.querySelector("#record-tabs .tab-btn[aria-selected='true']"), null, { timeout: 8000 })
        .catch((e) => fail(`g: the strip never came up: ${e.message}`));
      if (!stub.requests.some((u) => u.startsWith(`/api/recordings/${BARE_ID}/runs`))) fail("g: the page never asked for the runs");
      const tabs = await page.evaluate(() => [...document.querySelectorAll("#record-tabs .tab-btn")].map((b) => b.dataset.tab));
      if (tabs.includes("processing") || tabs.includes("log")) fail(`g: a recording without runs has ${JSON.stringify(tabs)}`);
      if (errors.length) fail(`g: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- j: a paused run with a step left "running" ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${PAUSED_ID}`, { allowStatus: missing });
      const tab = await page.waitForSelector("#record-tab-processing", { timeout: 8000 }).then(() => true, () => false);
      if (!tab) fail("j: the paused run's recording has no processing tab");
      else {
        await page.click("#record-tab-processing");
        await page.waitForSelector("#record-panel-processing details.record-run", { timeout: 4000 }).catch((e) => fail(`j: no run: ${e.message}`));
        const read = () => page.evaluate(() => ({
          summary: (document.querySelector("#record-panel-processing .record-run-time")?.textContent || "").trim(),
          row: (document.querySelector("#record-panel-processing .about-total-time")?.textContent || "").trim(),
        }));
        const first = await read();
        if (first.summary !== "00:42" || first.row !== "00:42") fail(`j: a paused run should show the server's 00:42, got ${JSON.stringify(first)}`);
        await page.waitForTimeout(1500);
        const later = await read();
        if (JSON.stringify(later) !== JSON.stringify(first)) fail(`j: a paused run's work time counts on: ${JSON.stringify([first, later])}`);
      }
      if (errors.length) fail(`j: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- i: phone ----
    {
      const context = await browser.newContext({ viewport: { width: 375, height: 800 } });
      const { page, errors } = await openRecordPage(context, `${stub.baseUrl}/r/${REC_ID}`, { allowStatus: missing, viewport: { width: 375, height: 800 } });
      if (!(await openTab(page))) {
        fail("i: the processing tab never came up at 375 px");
      } else {
        for (const id of [NEW_RUN, OLD_RUN]) {
          await page.evaluate((tid) => {
            document.querySelector(`#record-panel-processing details.record-run[data-task-id="${tid}"]`).open = true;
          }, id);
        }
        const geo = await page.evaluate(() => {
          const panel = document.getElementById("record-panel-processing");
          return { doc: document.documentElement.scrollWidth, panel: panel.scrollWidth, panelClient: panel.clientWidth };
        });
        if (geo.doc > 375) fail(`i: the page scrolls sideways at 375 px: scrollWidth ${geo.doc}`);
        if (geo.panel > geo.panelClient + 1) fail(`i: the panel scrolls sideways at 375 px: ${JSON.stringify(geo)}`);
      }
      if (errors.length) fail(`i: ${errors.join("; ")}`);
      await context.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
