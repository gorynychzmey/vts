// USER JOURNEY 6 — pause, resume and cancel a run from the Processing list.
//
// A journey is a scenario that walks the product the way a person does
// (visible labels and clicks only, no calls into the page's functions) from the
// first action to the last. It is changed or removed only when the owner
// decides so; when the product changes under it, the product is wrong or the
// owner is asked, not the journey.
//
// The walk, at 375 px and at 1100 px:
//   a run is working in Processing -> "Pause" -> the row says "Paused" and
//   offers "Resume" -> "Resume" -> it works again and offers "Pause" ->
//   open the run's recording -> menu "Cancel processing" -> confirm -> the run
//   leaves the Processing list, which says nothing is being processed.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, statusFlags } from "../record-media-fixture.mjs";
import { errorWatcher, json, readJson, taskOf } from "../journey-kit.mjs";

export const name = "journey-pause-resume-cancel";

const REC_ID = "0a0a0a0a-6666-4000-8000-000000000001";
const TASK_ID = "0a0a0a0a-6666-4000-8000-0000000000a1";
const TITLE = "Interview recording";
const CONFIRM = "Cancel processing? What was already produced stays in the Library.";
const DOWNLOAD = { name: "download", status: "completed", attempt: 1, started_at: "2026-12-22T10:00:01Z", finished_at: "2026-12-22T10:00:05Z", message: null };
const TRANSCRIBE = { name: "transcribe_segments", status: "running", attempt: 1, started_at: "2026-12-22T10:00:06Z", finished_at: null, message: null };

async function startServer() {
  const live = { task: null, calls: [] };
  const mk = (status) => taskOf(TASK_ID, REC_ID, status, {
    source_url: "https://example.com/interview", source_title: TITLE,
    steps: [DOWNLOAD, { ...TRANSCRIBE, status: status === "running" ? "running" : "pending" }],
  });
  live.task = mk("running");
  const rec = recording(REC_ID, { source_task_id: TASK_ID, title: TITLE, state: "processing", has_transcript: false, has_media: false });
  const api = recordApi([rec], {});
  Object.assign(api, {
    "/api/presets": [], "/api/me/default_preset": {}, "/api/delivery-adapters": { adapters: [] },
    "/api/delivery-credentials": [], "/api/delivery-targets": [], "/api/speakers": [],
    "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
    "/api/tasks/queue-positions": {},
    [`/api/tasks/${TASK_ID}/log`]: "log",
  });
  const stub = await startRecordServer({
    api,
    async onRequest(req, res, { path }) {
      const setStatus = (status) => {
        live.task = mk(status);
        stub.push("task_status", { task_id: TASK_ID, data: { status, recording_id: REC_ID } });
      };
      if (req.method === "POST" && path === "/api/tasks/pause") {
        live.calls.push(["pause", (await readJson(req)).task_ids]);
        setStatus("paused");
        return json(res, { results: { [TASK_ID]: "paused" } });
      }
      if (req.method === "POST" && path === "/api/tasks/resume") {
        live.calls.push(["resume", (await readJson(req)).task_ids]);
        setStatus("running");
        return json(res, { results: { [TASK_ID]: "queued" } });
      }
      if (req.method === "DELETE" && path === "/api/tasks") {
        live.calls.push(["cancel", (await readJson(req)).task_ids]);
        live.task = null;
        stub.push("task_status", { task_id: TASK_ID, data: { status: "deleted", recording_id: REC_ID } });
        return json(res, { results: { [TASK_ID]: "deleted" } });
      }
      if (req.method !== "GET") return false;
      if (path === "/api/tasks") return json(res, live.task ? [live.task] : []);
      if (path === "/api/tasks/count") return json(res, { total: live.task ? 1 : 0 });
      if (path === `/api/tasks/${TASK_ID}`) return live.task ? json(res, live.task) : json(res, { detail: "Task not found" }, 404);
      if (path === `/api/recordings/by-task/${TASK_ID}`) return live.task ? json(res, rec) : json(res, { detail: "Not Found" }, 404);
      if (path === `/api/recordings/${REC_ID}`) return live.task ? json(res, { ...rec, source_task_id: TASK_ID }) : json(res, { detail: "Not Found" }, 404);
      if (path === `/api/recordings/${REC_ID}/runs`) return live.task ? json(res, [live.task]) : json(res, { detail: "Not Found" }, 404);
      if (path === "/api/recordings") return json(res, { items: [], total: 0 });
      return false;
    },
  });
  return { stub, live };
}

async function walk(browser, width) {
  const failures = [];
  const fail = (msg) => failures.push(`${width}px: ${msg}`);
  const { stub, live } = await startServer();
  const context = await browser.newContext({ viewport: { width, height: 900 } });
  const { errors, watch } = errorWatcher();
  try {
    const page = await context.newPage();
    watch(page);
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    const row = page.locator("#task-list .task").filter({ hasText: TITLE });
    await row.first().waitFor({ timeout: 6000 }).catch(() => fail("the working run is not in Processing"));
    await waitUntil(() => stub.eventConnections() > 0, 5000);
    const action = row.first().locator(".list-row-action");
    const state = () => row.first().innerText();

    if ((await action.innerText()) !== "Pause") fail(`a working run offers ${JSON.stringify(await action.innerText())}`);
    await action.click();
    await page.waitForFunction(() => document.querySelector("#task-list .task .list-row-action")?.textContent.trim() === "Resume", null, { timeout: 5000 })
      .catch(() => fail("after Pause the row does not offer Resume"));
    if (!(await state()).includes("Paused")) fail(`after Pause the row reads ${JSON.stringify(await state())}`);
    if (live.calls.map((c) => c[0]).join() !== "pause" || live.calls[0][1].join() !== TASK_ID) fail(`Pause sent ${JSON.stringify(live.calls)}`);

    await action.click();
    await page.waitForFunction(() => document.querySelector("#task-list .task .list-row-action")?.textContent.trim() === "Pause", null, { timeout: 5000 })
      .catch(() => fail("after Resume the row does not offer Pause again"));
    if ((await state()).includes("Paused")) fail(`after Resume the row still reads ${JSON.stringify(await state())}`);
    if (live.calls.map((c) => c[0]).join() !== "pause,resume") fail(`the calls so far: ${JSON.stringify(live.calls)}`);

    // Cancel, from the run's recording.
    const [tab] = await Promise.all([context.waitForEvent("page"), row.first().getByRole("link", { name: TITLE }).click()]);
    watch(tab);
    let asked = null;
    tab.on("dialog", (d) => { asked = d.message(); void d.accept(); });
    await tab.waitForLoadState("load");
    await tab.getByRole("button", { name: "More actions" }).first().click();
    await tab.getByRole("button", { name: "Cancel processing" }).click();
    await waitUntil(() => live.calls.some((c) => c[0] === "cancel"), 4000);
    if (asked !== CONFIRM) fail(`Cancel asked ${JSON.stringify(asked)}`);
    if (live.calls[live.calls.length - 1].join() !== `cancel,${TASK_ID}`) fail(`Cancel sent ${JSON.stringify(live.calls)}`);

    await page.bringToFront();
    await page.getByText("Nothing is being processed. Finished recordings are in the Library.").waitFor({ timeout: 6000 })
      .catch(async () => fail(`after Cancel Processing reads ${JSON.stringify(await page.locator("#task-list").innerText())}`));
    if ((await page.locator("#task-list .task").count()) !== 0) fail("the cancelled run is still a row in Processing");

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
