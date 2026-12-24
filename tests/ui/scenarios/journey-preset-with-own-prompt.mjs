// USER JOURNEY 9 — choose a preset that carries one's own prompt; its result
// has its own tab.
//
// A journey is a scenario that walks the product the way a person does
// (visible labels and clicks only, no calls into the page's functions) from the
// first action to the last. It is changed or removed only when the owner
// decides so; when the product changes under it, the product is wrong or the
// owner is asked, not the journey.
//
// The walk, at 375 px and at 1100 px:
//   the preset pill -> "Lecture notes" -> the prompt control now names the
//   person's own prompt "Action items" -> paste a link -> Create task -> the
//   request carries that prompt and nothing else -> the run completes -> open
//   the recording: a tab "Action items", before "About processing", holds that
//   prompt's text, and Copy and Save on it hand out exactly that text (the
//   saved file is "<recording title> - <tab>.md").
import { launch, openTaskSettings } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, silentWav, statusFlags } from "../record-media-fixture.mjs";
import { errorWatcher, json, readJson, spies, taskOf, processing } from "../journey-kit.mjs";

export const name = "journey-preset-with-own-prompt";

const REC_ID = "0a0a0a0a-9999-4000-8000-000000000001";
const TASK_ID = "0a0a0a0a-9999-4000-8000-0000000000a1";
const LINK = "https://www.youtube.com/watch?v=lectureAAA1";
const TITLE = "Lecture on budgets";
const VENDOR = { source: "user", id: "0a0a0a0a-9999-4000-8000-0000000000b1", name: "Summary", editable: true, is_system: true };
const OWN = { source: "user", id: "0a0a0a0a-9999-4000-8000-0000000000b2", name: "Action items", editable: true };
const RESULT = "- call the bank\n- send the minutes";
const PRESETS = [
  { source: "system", id: "default", name: "Default", editable: false, options: { language: "", audio_only: false, transcript: true, prompts: [{ source: VENDOR.source, id: VENDOR.id }] } },
  { source: "user", id: "p-lecture", name: "Lecture notes", editable: true, options: { language: "", audio_only: false, transcript: true, diarize: false, prompts: [{ source: OWN.source, id: OWN.id }] } },
];

async function startServer() {
  const live = { task: null, listed: false, posts: [] };
  const options = { transcript: true, prompts: [{ source: OWN.source, id: OWN.id }] };
  const task = (status, extra = {}) => taskOf(TASK_ID, REC_ID, status, {
    source_url: LINK, source_title: status === "completed" ? TITLE : null, options, ...extra,
  });
  const rec = recording(REC_ID, {
    source_task_id: TASK_ID, title: TITLE, source_url: LINK, has_media: true, has_summary: false,
    prompt_results: [{ source: OWN.source, id: OWN.id, name: OWN.name, status: "completed" }],
    listed_at: "2026-12-22T10:05:00Z", recorded_at: "2026-12-22T10:00:00Z", seen_at: null,
  });
  const api = recordApi([rec], {
    [REC_ID]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "Call the bank and send the minutes." }] }],
  });
  Object.assign(api, {
    "/api/prompts": [VENDOR, OWN],
    "/api/presets": PRESETS, "/api/me/default_preset": { source: "system", id: "default" },
    "/api/delivery-adapters": { adapters: [] }, "/api/delivery-credentials": [], "/api/delivery-targets": [], "/api/speakers": [],
    "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
    [`/api/tasks/${TASK_ID}/log`]: "log",
    [`/api/recordings/${REC_ID}/runs`]: [task("completed")],
    [`/api/recordings/${REC_ID}/text/raw`]: "Call the bank and send the minutes.",
    [`/api/recordings/${REC_ID}/results/${OWN.source}/${OWN.id}`]: RESULT,
  });
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    async onRequest(req, res, { path, query }) {
      if (path === "/api/tasks" && req.method === "POST") {
        live.posts.push(await readJson(req));
        live.task = task("queued", { queue_position: 1 });
        return json(res, live.task);
      }
      if (path === "/api/tasks/count") return json(res, { total: live.task && !live.listed ? 1 : 0 });
      if (path === "/api/tasks" && req.method === "GET") return json(res, processing(live.task));
      if (path === `/api/tasks/${TASK_ID}` && req.method === "GET") return json(res, live.task || task("completed"));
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
  await context.addInitScript(spies);
  const { errors, watch } = errorWatcher();
  try {
    const page = await context.newPage();
    watch(page);
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await page.waitForSelector("#url", { timeout: 8000 });
    await waitUntil(() => stub.eventConnections() > 0, 5000);
    await openTaskSettings(page);

    // Before the choice the form carries the default preset's prompt.
    await page.waitForFunction(() => document.getElementById("prompt-select")?.innerText.includes("Summary"), null, { timeout: 4000 })
      .catch(() => fail("the default preset's prompt (Summary) is not on the form"));

    await page.locator("#preset-pill").click();
    await page.locator("#preset-menu").getByRole("button", { name: /Lecture notes/ }).click();
    await page.waitForFunction(() => document.getElementById("preset-pill-label")?.textContent.trim() === "Lecture notes", null, { timeout: 4000 })
      .catch(() => fail("the preset pill does not name the chosen preset"));
    await page.waitForFunction(() => {
      const t = document.getElementById("prompt-select")?.innerText || "";
      return t.includes("Action items") && !t.includes("Summary");
    }, null, { timeout: 4000 }).catch(async () => fail(`the prompt control reads ${JSON.stringify(await page.locator("#prompt-select").innerText())}`));

    await page.fill("#url", LINK);
    await page.getByRole("button", { name: "Create task" }).click();
    await waitUntil(() => live.posts.length > 0, 5000);
    const sent = live.posts[0] || {};
    if (sent.url !== LINK) fail(`the link was sent as ${JSON.stringify(sent.url)}`);
    if (JSON.stringify(sent.prompts) !== JSON.stringify([{ source: OWN.source, id: OWN.id }])) fail(`the request carries prompts ${JSON.stringify(sent.prompts)}`);

    stub.push("task_status", { task_id: TASK_ID, data: { status: "running" } });
    live.task = task("running");
    stub.push("task_status", { task_id: TASK_ID, data: { status: "completed", recording_id: REC_ID } });
    live.task = task("completed");
    live.listed = true;
    await page.waitForFunction(() => document.querySelectorAll("#task-list .task").length === 0, null, { timeout: 5000 })
      .catch(() => fail("a finished task stays in Processing"));
    // It stays gone: the emptied list is loaded again.
    await page.waitForTimeout(300);
    if (await page.locator("#task-list .task").count()) fail("a finished task comes back to Processing");

    await page.getByRole("tab", { name: "Library" }).click();
    const row = page.locator("#library-list .recording-row").filter({ hasText: TITLE });
    await row.first().waitFor({ timeout: 5000 }).catch(() => fail("the recording is not in the Library"));
    const [tab] = await Promise.all([context.waitForEvent("page"), row.first().getByRole("link", { name: TITLE }).click()]);
    watch(tab);
    await tab.waitForLoadState("load");
    await tab.getByRole("tab", { name: "Transcript" }).waitFor({ timeout: 8000 });

    const labels = await tab.locator("#record-tabs .tab-btn").allInnerTexts();
    const own = labels.indexOf("Action items");
    const about = labels.indexOf("About processing");
    if (own < 0) fail(`no tab named after the prompt: ${JSON.stringify(labels)}`);
    if (about >= 0 && own > about) fail(`the prompt's tab is after About processing: ${JSON.stringify(labels)}`);
    if (labels.includes("Summary")) fail(`a Summary tab for a prompt nobody ran: ${JSON.stringify(labels)}`);

    await tab.getByRole("tab", { name: "Action items" }).click();
    await tab.waitForFunction(() => document.getElementById("record-panel-prompt_user-0a0a0a0a-9999-4000-8000-0000000000b2")?.textContent.includes("send the minutes"),
      null, { timeout: 5000 }).catch(() => fail("the tab does not show the prompt's result"));
    const shown = await tab.locator(".record-panel:visible").first().innerText();
    if (!shown.includes("call the bank") || !shown.includes("send the minutes")) fail(`the tab reads ${JSON.stringify(shown)}`);

    await tab.getByRole("button", { name: /^Copy/ }).click();
    await tab.waitForFunction(() => window.__clip.length > 0, null, { timeout: 4000 }).catch(() => fail("nothing reached the clipboard"));
    const clip = await tab.evaluate(() => window.__clip);
    if (clip[clip.length - 1] !== RESULT) fail(`the clipboard holds ${JSON.stringify(clip[clip.length - 1])}`);
    await tab.getByRole("button", { name: /^Save/ }).click();
    await tab.waitForFunction(() => window.__saved.length > 0, null, { timeout: 4000 }).catch(() => fail("no file was saved"));
    const file = (await tab.evaluate(() => window.__saved)).pop();
    if (!file || file.text !== RESULT || file.name !== `${TITLE} - Action items.md`) fail(`saved ${JSON.stringify(file)}`);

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
