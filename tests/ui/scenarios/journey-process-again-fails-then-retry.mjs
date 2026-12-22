// USER JOURNEY 5 — process a recording again; the run fails; the previous
// result is still there; Retry gives the new one.
//
// A journey is a scenario that walks the product the way a person does
// (visible labels and clicks only, no calls into the page's functions) from the
// first action to the last. It is changed or removed only when the owner
// decides so; when the product changes under it, the product is wrong or the
// owner is asked, not the journey.
//
// The walk, at 375 px and at 1100 px:
//   open a finished recording, its Summary reads "old" -> menu "Process
//   again…" -> start from Transcription -> Start -> the page follows the new
//   run (the Summary says when it appears, the progress strip shows) -> the
//   server fails the run and restores the previous version -> the page says
//   "Reprocessing failed; the previous version is shown." with a Retry button,
//   and the Summary reads "old" again -> Retry -> the run goes on -> it
//   completes -> the Summary reads "new", the notice is gone.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, silentWav, statusFlags } from "../record-media-fixture.mjs";
import { errorWatcher, json, readJson, taskOf } from "../journey-kit.mjs";

export const name = "journey-process-again-fails-then-retry";

const REC_ID = "0a0a0a0a-5555-4000-8000-000000000001";
const RUN1 = "0a0a0a0a-5555-4000-8000-0000000000a1";
const RUN2 = "0a0a0a0a-5555-4000-8000-0000000000a2";
const TITLE = "Board call";
const OLD = "# Summary\n\nOld summary: the budget is open.";
const NEW = "# Summary\n\nNew summary: the budget is final.";
const STAGES = ["download", "transcription", "diarization", "speaker_matching", "clean_text", "prompts", "delivery"];
const OPTIONS = { language: "", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false, prompts: [{ source: "system", id: "summary" }], delivery: [] };
const BLOCKS = [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "The budget is open." }] }];

async function startServer() {
  // The server's state; the scenario moves it as the server would.
  const s = {
    runs: [taskOf(RUN1, REC_ID, "completed", { options: OPTIONS })],
    rec: recording(REC_ID, {
      source_task_id: RUN1, title: TITLE, has_summary: true, has_media: true, options: OPTIONS, seen_at: "2026-12-22T11:00:00Z",
      listed_at: "2026-12-22T10:05:00Z",
    }),
    summary: OLD, starts: [], resumes: [],
  };
  const api = recordApi([s.rec], { [REC_ID]: BLOCKS });
  Object.assign(api, {
    "/api/tasks": [], "/api/tasks/count": { total: 0 },
    "/api/presets": [], "/api/me/default_preset": {}, "/api/delivery-adapters": { adapters: [], incompatible: {}, variants: [] },
    "/api/delivery-credentials": [], "/api/delivery-targets": [], "/api/speakers": [],
    "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
    [`/api/recordings/${REC_ID}/text/raw`]: "The budget is open.",
  });
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    async onRequest(req, res, { path }) {
      if (req.method === "POST" && path === `/api/recordings/${REC_ID}/reprocess/preview`) {
        await readJson(req);
        return json(res, { first_changed: null, stages: STAGES.map((stage) => ({ stage, selectable: true })), error: null });
      }
      if (req.method === "POST" && path === `/api/recordings/${REC_ID}/reprocess`) {
        s.starts.push(await readJson(req));
        s.runs = [taskOf(RUN2, REC_ID, "queued", { options: { ...OPTIONS, start_stage: "transcription" } }), ...s.runs];
        // The outputs the run recomputes are gone until it has written them.
        s.rec = { ...s.rec, source_task_id: RUN2, has_summary: false, state: "processing" };
        return json(res, { id: RUN2 }, 201);
      }
      if (req.method === "POST" && path === "/api/tasks/resume") {
        s.resumes.push(await readJson(req));
        s.runs = [{ ...s.runs[0], status: "running", error_message: null }, ...s.runs.slice(1)];
        s.rec = { ...s.rec, source_task_id: RUN2, has_summary: false, state: "processing", newest_run: { id: RUN2, status: "running", parked: false } };
        return json(res, { results: { [RUN2]: "queued" } });
      }
      if (req.method !== "GET") return false;
      if (path === `/api/recordings/${REC_ID}`) return json(res, s.rec);
      if (path === `/api/recordings/${REC_ID}/runs`) return json(res, s.runs);
      if (path === `/api/recordings/${REC_ID}/text/summary`) {
        return s.rec.has_summary ? json(res, s.summary) : json(res, { detail: "Not Found" }, 404);
      }
      if (path === "/api/recordings") {
        return json(res, { items: [s.rec], total: 1 });
      }
      const m = /^\/api\/tasks\/([^/]+)(\/log)?$/.exec(path);
      const task = m && s.runs.find((r) => r.id === m[1]);
      if (task) return json(res, m[2] ? "log" : task);
      return false;
    },
  });
  return { stub, s };
}

async function walk(browser, width) {
  const failures = [];
  const fail = (msg) => failures.push(`${width}px: ${msg}`);
  const { stub, s } = await startServer();
  const context = await browser.newContext({ viewport: { width, height: 900 } });
  const { errors, watch } = errorWatcher();
  const push = (status) => stub.push("task_status", { task_id: RUN2, data: { status, recording_id: REC_ID } });
  try {
    const page = await context.newPage();
    watch(page);
    await page.goto(`${stub.baseUrl}/r/${REC_ID}`, { waitUntil: "load" });
    await page.getByRole("tab", { name: "Summary" }).click();
    const summary = page.locator("#record-panel-summary");
    const reads = (want) => page.waitForFunction(([w]) => document.getElementById("record-panel-summary")?.textContent.includes(w), [want], { timeout: 5000 });
    await reads("Old summary").catch(() => fail("the finished recording's Summary does not read 'old'"));
    await waitUntil(() => stub.eventConnections() > 0, 5000);

    // Process again, from Transcription.
    await page.getByRole("button", { name: "More actions" }).first().click();
    await page.getByRole("button", { name: /^Process again/ }).click();
    const dialog = page.locator("#reprocess-dialog");
    await dialog.waitFor({ state: "visible", timeout: 4000 }).catch(() => fail("'Process again…' did not open the dialog"));
    await dialog.getByLabel("Start from").selectOption({ label: "Transcription" });
    await dialog.getByRole("button", { name: "Start", exact: true }).click();
    await waitUntil(() => s.starts.length > 0, 4000);
    if (s.starts.length !== 1 || s.starts[0].start_stage !== "transcription") fail(`the start was sent as ${JSON.stringify(s.starts)}`);
    await page.waitForFunction(() => !document.getElementById("reprocess-dialog").open, null, { timeout: 4000 })
      .catch(() => fail("the dialog stayed open after Start"));

    // The page follows the new run.
    push("queued");
    push("running");
    s.runs = [{ ...s.runs[0], status: "running" }, ...s.runs.slice(1)];
    await page.waitForFunction(() => !document.getElementById("record-progress").hidden, null, { timeout: 5000 })
      .catch(() => fail("the progress strip does not show for the new run"));
    await page.waitForFunction(() => !document.getElementById("record-panel-summary").textContent.includes("Old summary"), null, { timeout: 5000 })
      .catch(() => fail("the old summary stays on screen while the new run works"));

    // The run fails; the server puts the previous version back first.
    s.runs = [{ ...s.runs[0], status: "failed", error_message: "boom", options: { ...s.runs[0].options, base_restored: true } }, ...s.runs.slice(1)];
    s.rec = { ...s.rec, source_task_id: RUN1, has_summary: true, state: "incomplete", newest_run: { id: RUN2, status: "failed", parked: true } };
    push("failed");
    const notice = page.locator("#record-notice");
    await notice.waitFor({ state: "visible", timeout: 5000 }).catch(() => fail("no notice says the run failed"));
    const said = await notice.innerText();
    if (!said.includes("Reprocessing failed; the previous version is shown.")) fail(`the notice reads ${JSON.stringify(said)}`);
    await reads("Old summary").catch(() => fail("after the failure the Summary does not read the previous version"));
    const kept = await summary.innerText();
    if (kept.includes("New summary")) fail(`the failed run's text is on screen: ${JSON.stringify(kept)}`);

    // Retry.
    await notice.getByRole("button", { name: "Retry" }).click();
    await waitUntil(() => s.resumes.length > 0, 4000);
    if (s.resumes.length !== 1 || s.resumes[0].task_ids?.join() !== RUN2) fail(`Retry resumed ${JSON.stringify(s.resumes)}`);
    push("running");
    await page.waitForFunction(() => document.getElementById("record-notice").hidden, null, { timeout: 5000 })
      .catch(() => fail("the notice stays after Retry"));

    // The retried run completes.
    s.summary = NEW;
    s.runs = [{ ...s.runs[0], status: "completed" }, ...s.runs.slice(1)];
    s.rec = { ...s.rec, source_task_id: RUN2, has_summary: true, state: "complete", seen_at: null, newest_run: { id: RUN2, status: "completed", parked: false } };
    push("completed");
    await reads("New summary: the budget is final.").catch(async () => fail(`after Retry the Summary reads ${JSON.stringify(await summary.innerText())}`));
    if (!(await page.locator("#record-notice").isHidden())) fail("the notice is still shown on the finished run");

    if (errors.length) fail("JS errors: " + JSON.stringify(errors));
  } finally {
    await context.close();
    stub.close();
  }
  return failures;
}

export async function run() {
  const browser = await launch();
  const failures = [];
  try {
    for (const width of [1100, 375]) failures.push(...(await walk(browser, width)));
  } finally {
    await browser.close();
  }
  return failures;
}
