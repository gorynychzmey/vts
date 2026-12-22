// USER JOURNEY 7 — a link fails, the reason is readable, Retry finishes it.
//
// A journey is a scenario that walks the product the way a person does
// (visible labels and clicks only, no calls into the page's functions) from the
// first action to the last. It is changed or removed only when the owner
// decides so; when the product changes under it, the product is wrong or the
// owner is asked, not the journey.
//
// The walk, at 375 px and at 1100 px:
//   paste the link of a live stream that has not started -> Create task -> the
//   download fails -> the row says in words that the stream is not available
//   yet and to use Retry later (not yt-dlp's text) and offers "Retry" ->
//   Retry -> the run goes on and completes -> the row leaves Processing and the
//   recording is in the Library, marked New.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, statusFlags } from "../record-media-fixture.mjs";
import { errorWatcher, json, readJson, taskOf } from "../journey-kit.mjs";

export const name = "journey-failed-link-then-retry";

const REC_ID = "0a0a0a0a-7777-4000-8000-000000000001";
const TASK_ID = "0a0a0a0a-7777-4000-8000-0000000000a1";
const LINK = "https://www.youtube.com/watch?v=liveNotYet1";
const TITLE = "Town hall stream";
const RAW = "ERROR: [youtube] liveNotYet1: This live event will begin in a few moments.";
const READABLE = "The YouTube live stream is not available yet. Use Retry later, once the stream has started.";

async function startServer() {
  const live = { task: null, listed: false, posts: [], resumes: [] };
  const task = (status, extra = {}) => taskOf(TASK_ID, status === "completed" ? REC_ID : null, status, {
    source_url: LINK, source_title: status === "completed" ? TITLE : null, ...extra,
  });
  const rec = recording(REC_ID, {
    source_task_id: TASK_ID, title: TITLE, source_url: LINK, has_media: false,
    listed_at: "2026-12-22T10:05:00Z", recorded_at: "2026-12-22T10:00:00Z", seen_at: null,
  });
  const api = recordApi([rec], {});
  Object.assign(api, {
    "/api/presets": [], "/api/me/default_preset": {}, "/api/delivery-adapters": { adapters: [] },
    "/api/delivery-credentials": [], "/api/delivery-targets": [], "/api/speakers": [],
    "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
    "/api/tasks/queue-positions": {},
  });
  const stub = await startRecordServer({
    api,
    async onRequest(req, res, { path, query }) {
      const setStatus = (status, extra) => {
        live.task = task(status, extra);
        stub.push("task_status", { task_id: TASK_ID, data: { status, recording_id: status === "completed" ? REC_ID : null } });
      };
      if (path === "/api/tasks" && req.method === "POST") {
        live.posts.push(await readJson(req));
        live.task = task("queued", { queue_position: 1 });
        return json(res, live.task);
      }
      if (path === "/api/tasks/resume" && req.method === "POST") {
        live.resumes.push((await readJson(req)).task_ids);
        setStatus("running");
        return json(res, { results: { [TASK_ID]: "queued" } });
      }
      if (path === "/api/tasks/count") return json(res, { total: live.task && !live.listed ? 1 : 0 });
      // The list's compact rows carry the failure's code, not its raw text.
      if (path === "/api/tasks" && req.method === "GET") {
        return json(res, live.task ? [{ ...live.task, error_message: undefined }] : []);
      }
      if (path === `/api/tasks/${TASK_ID}` && req.method === "GET") return json(res, live.task);
      if (path === "/api/recordings" && req.method === "GET") {
        const p = new URLSearchParams(query);
        const hit = live.listed && (!p.getAll("task_id").length || p.getAll("task_id").includes(TASK_ID));
        return json(res, { items: hit ? [rec] : [], total: hit ? 1 : 0 });
      }
      return false;
    },
  });
  return { stub, live, task };
}

async function walk(browser, width) {
  const failures = [];
  const fail = (msg) => failures.push(`${width}px: ${msg}`);
  const { stub, live, task } = await startServer();
  const context = await browser.newContext({ viewport: { width, height: 900 } });
  const { errors, watch } = errorWatcher();
  const push = (status, extra = {}) => stub.push("task_status", {
    task_id: TASK_ID, data: { status, recording_id: status === "completed" ? REC_ID : null, ...extra },
  });
  try {
    const page = await context.newPage();
    watch(page);
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await page.waitForSelector("#url", { timeout: 8000 });
    await waitUntil(() => stub.eventConnections() > 0, 5000);

    await page.fill("#url", LINK);
    await page.getByRole("button", { name: "Create task" }).click();
    const row = page.locator("#task-list .task").filter({ hasText: "youtube.com" });
    await row.first().waitFor({ timeout: 5000 }).catch(() => fail("no row for the link appeared in Processing"));
    if (live.posts.length !== 1 || live.posts[0].url !== LINK) fail(`the link was sent as ${JSON.stringify(live.posts)}`);

    // The download fails.
    live.task = task("failed", { error_message: RAW, failure_code: "download_live_not_started" });
    push("failed", { error: RAW, failure_code: "download_live_not_started" });
    await page.waitForFunction(() => document.querySelector("#task-list .task .list-row-action")?.textContent.trim() === "Retry", null, { timeout: 5000 })
      .catch(() => fail("a failed run does not offer Retry"));
    const shown = await row.first().innerText();
    if (!shown.includes(READABLE)) fail(`the failed row reads ${JSON.stringify(shown)}`);
    if (shown.includes("yt-dlp") || shown.includes("ERROR:") || shown.includes("[youtube]")) fail(`the failed row shows the tool's own text: ${JSON.stringify(shown)}`);

    // The same after the page is opened again: the list says it as well.
    await page.reload({ waitUntil: "load" });
    await row.first().waitFor({ timeout: 6000 }).catch(() => fail("after a reload the failed run is not in Processing"));
    const again = await row.first().innerText();
    if (!again.includes(READABLE) || again.includes("[youtube]")) fail(`after a reload the failed row reads ${JSON.stringify(again)}`);
    await waitUntil(() => stub.eventConnections() > 1, 5000);

    // Retry.
    await row.first().getByRole("button", { name: "Retry" }).click();
    await waitUntil(() => live.resumes.length > 0, 4000);
    if (live.resumes.length !== 1 || live.resumes[0].join() !== TASK_ID) fail(`Retry resumed ${JSON.stringify(live.resumes)}`);
    await page.waitForFunction(() => document.querySelector("#task-list .task .list-row-action")?.textContent.trim() !== "Retry", null, { timeout: 5000 })
      .catch(() => fail("the row still offers Retry after it was pressed"));
    if ((await row.first().innerText()).includes(READABLE)) fail("the failure is still on the row after Retry");

    live.task = task("completed");
    live.listed = true;
    push("completed");
    await page.waitForFunction(() => document.querySelectorAll("#task-list .task").length === 0, null, { timeout: 5000 })
      .catch(() => fail("a finished task stays in Processing"));

    await page.getByRole("tab", { name: "Library" }).click();
    const libraryRow = page.locator("#library-list .recording-row").filter({ hasText: TITLE });
    await libraryRow.first().waitFor({ timeout: 5000 }).catch(() => fail("the recording is not in the Library"));
    if (!(await libraryRow.first().locator(".list-row-new").isVisible().catch(() => false))) fail("the new recording is not marked New");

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
