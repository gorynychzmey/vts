// USER JOURNEY 4 — find a phrase in the archive and open the recording at
// that moment.
//
// A journey is a scenario that walks the product the way a person does
// (visible labels and clicks only, no calls into the page's functions) from the
// first action to the last. It is changed or removed only when the owner
// decides so; when the product changes under it, the product is wrong or the
// owner is asked, not the journey.
//
// The walk, at 375 px and at 1100 px:
//   Library -> search for something the archive does not hold (the page says
//   so) -> search for a phrase that was said -> one passage with the
//   recording's title, the time and the words -> "Show in transcript" reads the
//   sentences around it with the hit marked -> the recording opens in a new
//   tab at that moment: the sentence is marked, the player waits there, paused.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, silentWav, statusFlags } from "../record-media-fixture.mjs";
import { errorWatcher, json } from "../journey-kit.mjs";

export const name = "journey-find-a-phrase-in-the-archive";

const HIT_ID = "0a0a0a0a-4444-4000-8000-000000000001";
const OTHER_ID = "0a0a0a0a-4444-4000-8000-000000000002";
const HIT_TITLE = "Budget meeting";
const HIT_TEXT = "the budget was approved unanimously";
const HIT_AT = 120;
const BLOCKS = [{
  label: "Speaker 1", speaker: "SPEAKER_00",
  sentences: [
    { start: 0, end: 60, text: "we opened with the agenda" },
    { start: 60, end: 118, text: "then the numbers came up" },
    { start: HIT_AT, end: 150, text: HIT_TEXT },
  ],
}];

async function startServer() {
  const asked = [];
  const hit = recording(HIT_ID, {
    title: HIT_TITLE, duration_sec: 150, listed_at: "2026-12-22T10:05:00Z", recorded_at: "2026-12-22T10:00:00Z", seen_at: "2026-12-22T11:00:00Z",
  });
  const other = recording(OTHER_ID, {
    title: "Team lunch", duration_sec: 600, listed_at: "2026-12-22T09:05:00Z", recorded_at: "2026-12-22T09:00:00Z", seen_at: "2026-12-22T11:00:00Z",
  });
  const api = recordApi([hit, other], { [HIT_ID]: BLOCKS });
  Object.assign(api, {
    "/api/tasks": [], "/api/tasks/count": { total: 0 },
    "/api/presets": [], "/api/me/default_preset": {}, "/api/delivery-adapters": { adapters: [] },
    "/api/delivery-credentials": [], "/api/delivery-targets": [], "/api/speakers": [],
    "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
  });
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${HIT_ID}/media`]: silentWav(150) },
    onRequest(req, res, { path, query }) {
      const p = new URLSearchParams(query);
      if (path === "/api/search") {
        const q = (p.get("q") || "").toLowerCase();
        asked.push(q);
        // What the search engine finds: passages that share the query's words.
        const found = q.split(/\s+/).filter(Boolean).every((w) => HIT_TEXT.includes(w));
        return json(res, {
          query: q, threshold: 0.45,
          hits: found ? [{
            chunk_id: "0a0a0a0a-4444-4000-8000-0000000000c1", recording_id: HIT_ID, source_task_id: null,
            title: HIT_TITLE, text: HIT_TEXT, start_sec: HIT_AT, end_sec: 150, speakers: [], score: 0.7,
          }] : [],
        });
      }
      if (path === `/api/recordings/${HIT_ID}/transcript`) {
        return json(res, {
          recording_id: HIT_ID, title: HIT_TITLE, variant: "raw", content: "", around_sec: HIT_AT,
          entries: BLOCKS[0].sentences.slice(1).map((s) => ({ start_sec: s.start, end_sec: s.end, text: s.text, speaker: null })),
        });
      }
      if (path === "/api/recordings" && req.method === "GET") {
        const items = p.getAll("task_id").length ? [] : [hit, other];
        return json(res, { items, total: items.length });
      }
      return false;
    },
  });
  return { stub, asked };
}

async function walk(browser, width) {
  const failures = [];
  const fail = (msg) => failures.push(`${width}px: ${msg}`);
  const { stub, asked } = await startServer();
  const context = await browser.newContext({ viewport: { width, height: 900 } });
  const { errors, watch } = errorWatcher();
  try {
    const page = await context.newPage();
    watch(page);
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await page.getByRole("tab", { name: "Library" }).click();
    await page.locator("#library-list .recording-row").first().waitFor({ timeout: 5000 }).catch(() => fail("the Library is empty"));

    // Something the archive does not hold.
    const field = page.getByRole("searchbox", { name: "Search the library" });
    const search = page.getByRole("button", { name: "Search inside recordings" });
    await field.fill("zebra crossing");
    await search.click();
    await page.getByText("Nothing relevant enough for “zebra crossing”").waitFor({ timeout: 4000 })
      .catch(() => fail("a search with no answer does not say so"));

    // A phrase that was said.
    await field.fill("budget approved");
    await search.click();
    await page.getByText("1 passages for “budget approved”").waitFor({ timeout: 4000 })
      .catch(async () => fail(`the summary reads ${JSON.stringify(await page.locator("#library-hits-summary").innerText())}`));
    if (asked.join("|") !== "zebra crossing|budget approved") fail(`the server was asked ${JSON.stringify(asked)}`);
    const found = page.locator("#library-hits-list .library-hit");
    if ((await found.count()) !== 1) fail(`${await found.count()} passages shown, wanted 1`);
    const head = await found.first().innerText();
    if (!head.includes(HIT_TITLE) || !head.includes(HIT_TEXT) || !/\b0?2:00\b/.test(head)) fail(`the passage reads ${JSON.stringify(head)}`);

    // The sentences around it.
    await found.first().getByRole("button", { name: "Show in transcript" }).click();
    const context45 = found.first().locator(".library-hit-context");
    await context45.waitFor({ state: "visible", timeout: 4000 }).catch(() => fail("'Show in transcript' showed nothing"));
    const marked = await context45.locator(".is-hit").innerText().catch(() => "");
    if (!marked.includes(HIT_TEXT)) fail(`the marked line in the context is ${JSON.stringify(marked)}`);
    const ctxText = await context45.innerText();
    if (!ctxText.includes("then the numbers came up")) fail(`the context lacks the sentence before: ${JSON.stringify(ctxText)}`);

    // Open the recording at the moment.
    const [tab] = await Promise.all([context.waitForEvent("page"), found.first().getByRole("link", { name: "Open recording" }).click()]);
    watch(tab);
    await tab.waitForLoadState("load");
    await tab.waitForFunction((want) => document.querySelector(".cue.cited")?.textContent === want, HIT_TEXT, { timeout: 8000 })
      .catch(async () => fail(`the marked sentence is ${JSON.stringify(await tab.evaluate(() => document.querySelector(".cue.cited")?.textContent ?? null))}`));
    await tab.waitForFunction((at) => {
      const m = document.querySelector("#record-media-slot audio");
      return m && Math.abs(m.currentTime - at) < 0.5;
    }, HIT_AT, { timeout: 6000 }).catch(() => fail("the player did not wait at the passage"));
    const media = await tab.evaluate(() => {
      const m = document.querySelector("#record-media-slot audio");
      return m ? { t: m.currentTime, paused: m.paused } : null;
    });
    if (!media || !media.paused) fail(`the player is ${JSON.stringify(media)}; it must wait, paused`);
    const outline = await tab.evaluate(() => (document.querySelector(".cue.cited") ? getComputedStyle(document.querySelector(".cue.cited")).outlineWidth : null));
    if (!outline || outline === "0px") fail("the marked sentence has no visible mark");
    const title = await tab.locator("#record-title").innerText().catch(() => "");
    if (!title.includes(HIT_TITLE)) fail(`the page opened on ${JSON.stringify(title)}`);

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
