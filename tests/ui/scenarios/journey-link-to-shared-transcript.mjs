// USER JOURNEY 1 — from a pasted link to a shared transcript.
//
// This is the first of the user journeys: scenarios that walk the product the
// way a person does (visible labels and clicks only, no calls into the page's
// functions) from the first action to the last. A journey is changed or
// removed only when the owner decides so; when the product changes under it,
// the product is wrong or the owner is asked, not the journey.
//
// It exists because Copy and Save on the open tab disappeared in 1.15.0 and no
// scenario noticed: each one checked its own screen, none checked that what a
// person does with a finished recording is still possible.
//
// The walk, at 375 px and at 1100 px:
//   paste a YouTube link -> a row appears in Processing -> events take it to
//   completed -> it is in the Library marked New -> open it -> the transcript
//   is readable -> Copy puts exactly the transcript (speaker names included)
//   on the clipboard -> Save downloads a file with that text and a sensible
//   name -> Share offers the transcript and sends the same text -> the same
//   three on the Summary tab.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, silentWav, statusFlags } from "../record-media-fixture.mjs";

export const name = "journey-link-to-shared-transcript";

const REC_ID = "0a0a0a0a-1111-4000-8000-000000000001";
const TASK_ID = "0a0a0a0a-1111-4000-8000-0000000000a1";
// The user's own row of the vendor prompt: what the new-task form ticks, and
// so what an ordinary recording's summary is stored under (vts-6ybt).
const VENDOR_REF = { source: "user", id: "0a0a0a0a-1111-4000-8000-0000000000f1" };
const LINK = "https://www.youtube.com/watch?v=journeyAAA1";
const TITLE = "Quarterly planning call";
const FILE_ID = "0a0a0a0a-111"; // the recording id as file names take it (12 characters)
const TRANSCRIPT = "Alice: Let us start with the budget.\nBob: The budget is approved.\nAlice: Then we are done.";
const SUMMARY = "# Summary\n\nThe budget is approved.";
const BLOCKS = [
  { label: "Alice", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "Let us start with the budget." }] },
  { label: "Bob", speaker: "SPEAKER_01", sentences: [{ start: 2, end: 4, text: "The budget is approved." }] },
  { label: "Alice", speaker: "SPEAKER_00", sentences: [{ start: 4, end: 6, text: "Then we are done." }] },
];

// Runs in every page of the context, before the app: what reaches the
// clipboard, what is saved as a file, what is handed to the share sheet.
function spies() {
  window.__clip = [];
  window.__saved = [];
  window.__shared = [];
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: {
      write: async (items) => {
        for (const item of items) window.__clip.push(await (await item.getType("text/plain")).text());
      },
      writeText: async (text) => { window.__clip.push(text); },
    },
  });
  Object.defineProperty(navigator, "canShare", { configurable: true, value: () => true });
  Object.defineProperty(navigator, "share", {
    configurable: true,
    value: async (data) => {
      for (const file of data.files || []) window.__shared.push({ name: file.name, text: await file.text() });
    },
  });
  const blobs = new Map();
  const create = URL.createObjectURL.bind(URL);
  URL.createObjectURL = (blob) => { const url = create(blob); blobs.set(url, blob); return url; };
  HTMLAnchorElement.prototype.click = function patched() {
    if (this.hasAttribute("download")) {
      const fileName = this.getAttribute("download");
      void blobs.get(this.href).text().then((text) => window.__saved.push({ name: fileName, text }));
    }
  };
}

async function startServer() {
  const task = (status, extra = {}) => ({
    id: TASK_ID, source_url: LINK, source_title: status === "completed" ? TITLE : null, status,
    queue: null, queue_position: null, options: { transcript: true, prompts: [VENDOR_REF] }, steps: [],
    capabilities: {}, progress: {}, stats: {},
    created_at: "2026-12-22T10:00:00Z", updated_at: "2026-12-22T10:00:00Z", recording_id: REC_ID, ...extra,
  });
  const live = { task: null, listed: false, posts: [] };
  const rec = recording(REC_ID, {
    source_task_id: TASK_ID, title: TITLE, source_url: LINK, has_media: true,
    // As the server answers for that summary: the result is an entry of
    // prompt_results, and summary_ref names it.
    has_summary: true, summary_ref: VENDOR_REF,
    prompt_results: [{ ...VENDOR_REF, name: "Summary", path: "results/user.md", status: "completed" }],
    listed_at: "2026-12-22T10:05:00Z", recorded_at: "2026-12-22T10:00:00Z", seen_at: null,
    speaker_names: ["Alice", "Bob"],
  });
  const api = recordApi([rec], { [REC_ID]: BLOCKS });
  Object.assign(api, {
    "/api/prompts": [{ ...VENDOR_REF, name: "Summary", is_system: true, editable: true }],
    "/api/presets": [], "/api/me/default_preset": {}, "/api/delivery-adapters": { adapters: [] },
    "/api/delivery-credentials": [], "/api/delivery-targets": [], "/api/speakers": [],
    "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
    [`/api/tasks/${TASK_ID}/log`]: "log",
    [`/api/recordings/${REC_ID}/runs`]: [task("completed")],
    [`/api/recordings/${REC_ID}/text/raw`]: TRANSCRIPT,
    [`/api/recordings/${REC_ID}/text/summary`]: SUMMARY,
    [`/api/recordings/${REC_ID}/subtitles`]: "WEBVTT",
  });
  const json = (res, body, status = 200) => {
    res.statusCode = status;
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify(body));
    return true;
  };
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    onRequest(req, res, { path, query }) {
      if (path === "/api/tasks" && req.method === "POST") {
        let data = "";
        req.on("data", (c) => { data += c; });
        req.on("end", () => {
          live.posts.push(JSON.parse(data || "{}"));
          live.task = task("queued", { queue_position: 1 });
          json(res, live.task);
        });
        return true;
      }
      if (path === "/api/tasks/count") return json(res, { total: live.task && !live.listed ? 1 : 0 });
      if (path === "/api/tasks" && req.method === "GET") return json(res, live.task ? [live.task] : []);
      if (path === `/api/tasks/${TASK_ID}` && req.method === "GET") return json(res, live.task || task("completed"));
      if (path === "/api/recordings" && req.method === "GET") {
        const p = new URLSearchParams(query);
        const hit = live.listed && (!p.getAll("task_id").length || p.getAll("task_id").includes(TASK_ID));
        const items = hit ? [rec] : [];
        return json(res, { items, total: items.length });
      }
      return false;
    },
  });
  return { stub, live, rec, task };
}

async function walk(browser, width) {
  const failures = [];
  const fail = (msg) => failures.push(`${width}px: ${msg}`);
  const { stub, live, task } = await startServer();
  const context = await browser.newContext({ viewport: { width, height: 900 } });
  await context.addInitScript(spies);
  const errors = [];
  const watch = (p) => {
    p.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    p.on("console", (m) => {
      if (m.type() === "error" && !m.text().includes("EventSource") && !m.text().startsWith("Failed to load resource")) {
        errors.push("console.error: " + m.text());
      }
    });
  };
  try {
    const page = await context.newPage();
    watch(page);
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await page.waitForSelector("#url", { timeout: 8000 });
    await waitUntil(() => stub.eventConnections() > 0, 5000);

    // Paste a link and press the button.
    await page.fill("#url", LINK);
    await page.getByRole("button", { name: "Create task" }).click();
    const row = page.locator("#task-list .task").filter({ hasText: "youtube.com" });
    await row.first().waitFor({ timeout: 5000 }).catch(() => fail("no row for the link appeared in Processing"));
    if (live.posts.length !== 1 || live.posts[0].url !== LINK) fail(`the link was not sent as given: ${JSON.stringify(live.posts)}`);
    const ordered = JSON.stringify(((live.posts[0] || {}).options || live.posts[0] || {}).prompts);
    if (ordered !== JSON.stringify([VENDOR_REF])) fail(`the form did not order the user's own Summary prompt: ${ordered}`);

    // The server takes the task through to the end.
    stub.push("task_status", { task_id: TASK_ID, data: { status: "running" } });
    live.task = task("running");
    stub.push("task_status", { task_id: TASK_ID, data: { status: "completed", recording_id: REC_ID } });
    live.task = task("completed");
    live.listed = true;
    await page.waitForFunction(
      () => ![...document.querySelectorAll("#task-list .task")].some((el) => el.textContent.includes("youtube.com")),
      null, { timeout: 5000 },
    ).catch(() => fail("a finished task stays in Processing"));

    // It is in the Library, marked New.
    await page.getByRole("tab", { name: "Library" }).click();
    const libraryRow = page.locator("#library-list .recording-row").filter({ hasText: TITLE });
    await libraryRow.first().waitFor({ timeout: 5000 }).catch(() => fail("the recording is not in the Library"));
    const isNew = await libraryRow.first().locator(".list-row-new").isVisible().catch(() => false);
    if (!isNew) fail("the new recording is not marked New");

    // Open it.
    const [tab] = await Promise.all([
      context.waitForEvent("page"),
      libraryRow.first().getByRole("link", { name: TITLE }).click(),
    ]);
    watch(tab);
    await tab.waitForLoadState("load");
    await tab.getByRole("tab", { name: "Transcript" }).waitFor({ timeout: 8000 });

    // The transcript is readable: who speaks, and what.
    await tab.waitForFunction(
      () => document.getElementById("record-panel-transcript")?.textContent.includes("The budget is approved."),
      null, { timeout: 8000 },
    ).catch(() => fail("the transcript did not show"));
    const shown = await tab.locator("#record-panel-transcript").innerText();
    for (const want of ["Alice", "Bob", "Let us start with the budget.", "The budget is approved.", "Then we are done."]) {
      if (!shown.includes(want)) fail(`the transcript on screen lacks ${JSON.stringify(want)}`);
    }

    // What a person does with the open tab, on each of the two tabs.
    const stage = async (tabName, text, fileName, shareLabel) => {
      const clipBefore = await tab.evaluate(() => window.__clip.length);
      await tab.getByRole("button", { name: /^Copy/ }).click();
      await tab.waitForFunction((n) => window.__clip.length > n, clipBefore, { timeout: 4000 })
        .catch(() => fail(`${tabName}: nothing reached the clipboard`));
      const clip = await tab.evaluate(() => window.__clip);
      if (clip[clip.length - 1] !== text) fail(`${tabName}: the clipboard holds ${JSON.stringify(clip[clip.length - 1])}`);

      const savedBefore = await tab.evaluate(() => window.__saved.length);
      await tab.getByRole("button", { name: /^Save/ }).click();
      await tab.waitForFunction((n) => window.__saved.length > n, savedBefore, { timeout: 4000 })
        .catch(() => fail(`${tabName}: no file was saved`));
      const saved = await tab.evaluate(() => window.__saved);
      const file = saved[saved.length - 1];
      if (!file || file.text !== text || file.name !== fileName) {
        fail(`${tabName}: saved ${JSON.stringify(file)}, wanted ${JSON.stringify({ name: fileName, text })}`);
      }

      await tab.getByRole("button", { name: "Share" }).first().click();
      await tab.locator("#share-dialog").waitFor({ state: "visible", timeout: 4000 });
      await tab.locator("#share-options .share-option").filter({ hasText: shareLabel }).first().click();
      await tab.waitForFunction(() => !document.getElementById("share-submit-btn").disabled, null, { timeout: 4000 });
      const sharedBefore = await tab.evaluate(() => window.__shared.length);
      await tab.locator("#share-submit-btn").click();
      await tab.waitForFunction((n) => window.__shared.length > n, sharedBefore, { timeout: 4000 })
        .catch(() => fail(`${tabName}: nothing was handed to the share sheet`));
      const shared = await tab.evaluate(() => window.__shared);
      const sent = shared[shared.length - 1];
      if (!sent || sent.text !== text || sent.name !== fileName) {
        fail(`${tabName}: shared ${JSON.stringify(sent)}, wanted ${JSON.stringify({ name: fileName, text })}`);
      }
      await tab.waitForFunction(() => !document.getElementById("share-dialog").open, null, { timeout: 4000 })
        .catch(() => fail(`${tabName}: the share dialog stayed open`));
    };
    await stage("Transcript", TRANSCRIPT, `transcript-${FILE_ID}.txt`, "Verbatim transcript");

    const summaries = await tab.getByRole("tab", { name: "Summary" }).count();
    if (summaries !== 1) fail(`${summaries} Summary tabs instead of one`);
    await tab.getByRole("tab", { name: "Summary" }).first().click();
    await tab.waitForFunction(
      () => document.getElementById("record-panel-summary")?.textContent.includes("The budget is approved."),
      null, { timeout: 5000 },
    ).catch(() => fail("the summary did not show"));
    await stage("Summary", SUMMARY, `summary-${FILE_ID}.md`, "Summary");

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
