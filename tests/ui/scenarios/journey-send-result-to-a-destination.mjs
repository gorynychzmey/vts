// USER JOURNEY 10 — send a finished result to another delivery destination.
//
// A journey is a scenario that walks the product the way a person does
// (visible labels and clicks only, no calls into the page's functions) from the
// first action to the last. It is changed or removed only when the owner
// decides so; when the product changes under it, the product is wrong or the
// owner is asked, not the journey.
//
// The walk, at 375 px and at 1100 px:
//   open a recording that was delivered to "Notes app" -> menu "Process
//   again…" -> the "Deliver to" control shows it ticked, "Send the results
//   again" is on -> untick "Notes app", tick "Team share" -> start from
//   "Delivery" -> Start -> the request names only "Team share", starts at the
//   delivery stage and asks to send again -> the page follows the new run to
//   its end: About processing lists it as the newest, completed -> under that
//   run the recording says "Team share" has the result on its way, then,
//   without a reload, that it was delivered, with a link to the document.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, silentWav, statusFlags } from "../record-media-fixture.mjs";
import { errorWatcher, json, readJson, taskOf } from "../journey-kit.mjs";

export const name = "journey-send-result-to-a-destination";

const REC_ID = "0a0a0a0a-aaaa-4000-8000-000000000001";
const RUN1 = "0a0a0a0a-aaaa-4000-8000-0000000000a1";
const RUN2 = "0a0a0a0a-aaaa-4000-8000-0000000000a2";
const TITLE = "Board call";
const STAGES = ["download", "transcription", "diarization", "speaker_matching", "clean_text", "prompts", "delivery"];
const OPTIONS = {
  language: "", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
  prompts: [{ source: "system", id: "summary" }], delivery: [{ deliver_to: "d1" }],
};
const TARGETS = [["d1", "Notes app"], ["d2", "Team share"]].map(([id, name]) => ({ id, name, adapter: "webdav", adapter_available: true, credential_id: "c1", config: {} }));
const DOC_URL = "https://docs.example.invalid/board-call";
// As /api/recordings/{id}/runs lists a run's deliveries.
const delivery = (id, name, state, external_url = null) => ({
  id: `del-${id}`, target_id: id, target_name: name, state, error_code: null, external_url, retryable: false,
});
const BLOCKS = [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "The budget is final." }] }];

async function startServer() {
  const s = {
    runs: [taskOf(RUN1, REC_ID, "completed", { options: OPTIONS, deliveries: [delivery("d1", "Notes app", "delivered")] })],
    rec: recording(REC_ID, { source_task_id: RUN1, title: TITLE, has_media: true, options: OPTIONS, seen_at: "2026-12-22T11:00:00Z", listed_at: "2026-12-22T10:05:00Z" }),
    starts: [], previews: [],
  };
  const api = recordApi([s.rec], { [REC_ID]: BLOCKS });
  Object.assign(api, {
    "/api/tasks": [], "/api/tasks/count": { total: 0 },
    "/api/presets": [], "/api/me/default_preset": {},
    "/api/delivery-adapters": { adapters: [{ name: "webdav", label: "WebDAV", fields: [] }], incompatible: {}, variants: [] },
    "/api/delivery-credentials": [{ id: "c1", name: "nc", adapter: "webdav", config: {} }],
    "/api/delivery-targets": TARGETS, "/api/speakers": [],
    "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
  });
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    async onRequest(req, res, { path }) {
      if (req.method === "POST" && path === `/api/recordings/${REC_ID}/reprocess/preview`) {
        const body = await readJson(req);
        s.previews.push(body);
        const same = JSON.stringify(body.options.delivery) === JSON.stringify(OPTIONS.delivery);
        return json(res, { first_changed: same ? null : "delivery", stages: STAGES.map((stage) => ({ stage, selectable: true })), error: null });
      }
      if (req.method === "POST" && path === `/api/recordings/${REC_ID}/reprocess`) {
        s.starts.push(await readJson(req));
        s.runs = [taskOf(RUN2, REC_ID, "queued", { options: { ...s.starts[0].options, start_stage: "delivery" } }), ...s.runs];
        s.rec = { ...s.rec, source_task_id: RUN2, state: "processing", newest_run: { id: RUN2, status: "queued", parked: false } };
        return json(res, { id: RUN2 }, 201);
      }
      if (req.method !== "GET") return false;
      if (path === `/api/recordings/${REC_ID}`) return json(res, s.rec);
      if (path === `/api/recordings/${REC_ID}/runs`) return json(res, s.runs);
      if (path === "/api/recordings") return json(res, { items: [s.rec], total: 1 });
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
    await page.waitForFunction(() => document.getElementById("record-panel-transcript")?.textContent.includes("The budget is final."), null, { timeout: 8000 })
      .catch(() => fail("the recording did not open"));
    await waitUntil(() => stub.eventConnections() > 0, 5000);

    await page.getByRole("button", { name: "More actions" }).first().click();
    await page.getByRole("button", { name: /^Process again/ }).click();
    const dialog = page.locator("#reprocess-dialog");
    await dialog.waitFor({ state: "visible", timeout: 4000 }).catch(() => fail("'Process again…' did not open the dialog"));

    // The destination it was delivered to is on; sending again is on.
    const deliverTo = dialog.getByRole("button", { name: /Deliver to/ });
    await deliverTo.click();
    const row = (target) => dialog.locator("#delivery-select label.delivery-row").filter({ hasText: target });
    const box = (target) => row(target).locator('input[type="checkbox"]');
    await box("Notes app").waitFor({ state: "attached", timeout: 4000 }).catch(() => fail("the destinations are not listed under 'Deliver to'"));
    if (!(await box("Notes app").isChecked())) fail("'Notes app', the earlier destination, is not ticked");
    if (await box("Team share").isChecked()) fail("'Team share' is ticked before anyone chose it");
    const resend = dialog.getByLabel("Send the results again");
    if (!(await resend.isChecked())) fail("'Send the results again' is off by default");

    // Another destination.
    await row("Notes app").click();
    await row("Team share").click();
    await dialog.getByLabel("Start from").selectOption({ label: "Delivery" });
    await dialog.getByRole("button", { name: "Start", exact: true }).click();
    await waitUntil(() => s.starts.length > 0, 4000);
    const body = s.starts[0] || {};
    if (JSON.stringify(body.options?.delivery) !== JSON.stringify([{ deliver_to: "d2" }])) fail(`the request names ${JSON.stringify(body.options?.delivery)}`);
    if (body.start_stage !== "delivery" || body.resend !== true) fail(`the request starts at ${JSON.stringify(body.start_stage)}, resend ${JSON.stringify(body.resend)}`);
    await page.waitForFunction(() => !document.getElementById("reprocess-dialog").open, null, { timeout: 4000 })
      .catch(() => fail("the dialog stayed open after Start"));

    // The run goes to its end.
    push("queued");
    s.runs = [{ ...s.runs[0], status: "running" }, ...s.runs.slice(1)];
    s.rec = { ...s.rec, newest_run: { id: RUN2, status: "running", parked: false } };
    push("running");
    await page.waitForFunction(() => !document.getElementById("record-progress").hidden, null, { timeout: 5000 })
      .catch(() => fail("the progress strip does not show for the new run"));
    s.runs = [{ ...s.runs[0], status: "completed", deliveries: [delivery("d2", "Team share", "sending")] }, ...s.runs.slice(1)];
    s.rec = { ...s.rec, state: "complete", newest_run: { id: RUN2, status: "completed", parked: false } };
    push("completed");
    await page.waitForFunction(() => document.getElementById("record-progress").hidden, null, { timeout: 5000 })
      .catch(() => fail("the progress strip stays after the run finished"));
    await page.getByRole("tab", { name: "About processing" }).click();
    await page.waitForFunction(([a, b]) => {
      const runs = [...document.querySelectorAll("#record-panel-processing details.record-run")];
      return runs.length === 2 && runs[0].dataset.taskId === a && runs[0].querySelector(".task-status")?.classList.contains("status-completed") && runs[1].dataset.taskId === b;
    }, [RUN2, RUN1], { timeout: 5000 }).catch(async () => fail(`About processing lists ${JSON.stringify(await page.locator("#record-panel-processing details.record-run").evaluateAll((els) => els.map((e) => e.dataset.taskId + ":" + e.querySelector(".task-status")?.className)))}`));

    // The recording says where the result went and whether it arrived.
    const sent = page.locator(`#record-panel-processing details.record-run[data-task-id="${RUN2}"] .about-delivery`);
    const shows = async (expected, what) => {
      await page.waitForFunction(([run, want]) => {
        const rows = [...document.querySelectorAll(`#record-panel-processing details.record-run[data-task-id="${run}"] .about-delivery`)];
        return JSON.stringify(rows.map((e) => [".about-delivery-name", ".about-delivery-state"].map((c) => e.querySelector(c)?.textContent).join(": "))) === want;
      }, [RUN2, JSON.stringify(expected)], { timeout: 5000 }).catch(async () => fail(`${what}: the run says ${JSON.stringify(await sent.allTextContents())}`));
    };
    await shows(["Team share: On its way"], "while it is being sent");
    s.runs = [{ ...s.runs[0], deliveries: [delivery("d2", "Team share", "delivered", DOC_URL)] }, ...s.runs.slice(1)];
    stub.push("delivery", { task_id: RUN2, data: { recording_id: REC_ID } });
    await shows(["Team share: Delivered"], "after it arrived");
    const href = await sent.getByRole("link", { name: "Open the delivered document" }).getAttribute("href", { timeout: 2000 }).catch(() => null);
    if (href !== DOC_URL) fail(`the link to the delivered document is ${JSON.stringify(href)}`);
    if (await page.locator("#record-notice").isVisible()) fail("a notice shows although nothing failed");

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
