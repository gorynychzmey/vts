// A row's tags follow the width the rest of line 2 leaves them (vts-z27q). A
// chip is shown whole or counted in "+N"; when the text beside them changes,
// the choice is made again.
//
//  a. A Processing row fitted while queued starts running: the step text and
//     the progress bar take room, and no chip is cut. It is queued again:
//     every tag is back. Progress events that change neither text nor bar fit
//     nothing.
//  b. A Library row whose recording starts processing gets a note: no chip is
//     cut; the note goes: every tag is back.
//  c. A language switch: the row's own words change width, and the tags fit
//     the new ones.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";
import { startLibraryLiveServer, recording } from "../library-live-stub.mjs";

export const name = "row-tags-refit";

const TID = "00000001-aaaa-4000-8000-000000000000";
const RID = "00000001-bbbb-4000-8000-000000000000";
const TAGS = ["work", "roadmap", "planning", "design"].map((n, i) => ({ id: i + 1, name: n }));

const queued = {
  id: TID, recording_id: RID, source_url: "https://example.com/v", source_title: "Run", status: "queued",
  awaiting_step: null, unresolved_voices: null, queue: null, queue_position: null,
  transcript_path: null, summary_path: null, media_path: null, error_message: null, failure_code: null,
  options: { transcript: true }, steps: [], tags: TAGS, capabilities: {},
  created_at: "2026-12-14T12:00:00+00:00", updated_at: "2026-12-14T12:00:00+00:00",
  progress: { transcribe: { current: 0, total: 0 }, summary: { current: 0, total: 0 } }, stats: {},
};

// The row's tag box: {tags shown, "+N" or null, cut: chips not whole}.
const readTags = (page, sel) => page.evaluate((s) => {
  const box = document.querySelector(`${s} .task-tags`);
  const b = box.getBoundingClientRect();
  const chips = [...box.querySelectorAll(".tag-chip")].filter((c) => c.getClientRects().length);
  return {
    tags: chips.filter((c) => !c.classList.contains("tag-more")).length,
    more: chips.find((c) => c.classList.contains("tag-more"))?.textContent.trim() || null,
    cut: chips.filter((c) => {
      const r = c.getBoundingClientRect();
      return r.left < b.left - 0.5 || r.right > b.right + 0.5;
    }).map((c) => c.textContent.trim()),
  };
}, sel);

const frames = (page) => page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const browser = await launch();
  const servers = [];
  const check = async (page, sel, label, { all }) => {
    await frames(page);
    const got = await readTags(page, sel);
    if (got.cut.length) fail(`${label}: chips cut: ${JSON.stringify(got)}`);
    if (all && (got.tags !== 4 || got.more)) fail(`${label}: ${JSON.stringify(got)}, expected all 4 tags`);
    if (!all && (got.tags >= 4 || (got.more !== null && got.more !== `+${4 - got.tags}`))) fail(`${label}: ${JSON.stringify(got)}, expected fewer than 4 tags and their count`);
  };
  try {
    const stub = await startRecordServer({
      api: {
        "/api/status-config": { status_flags: STATUS_FLAGS, tasks_page_size: 10 },
        "/api/speakers": [], "/api/delivery-adapters": { adapters: [] }, "/api/delivery-credentials": [],
        "/api/delivery-targets": [], "/api/presets": [], "/api/me/default_preset": {}, "/api/tags": TAGS,
        "/api/tasks": [queued], "/api/tasks/count": { total: 1 }, "/api/tasks/queue-positions": {},
        // The row reads its run when a worker takes it.
        [`/api/tasks/${TID}`]: { ...queued, status: "running" },
      },
    });
    servers.push(stub);
    // ---- a, c ----
    {
      const sel = `#task-list [data-task-id="${TID}"]`;
      const page = await browser.newPage({ viewport: { width: 560, height: 700 } });
      page.setDefaultTimeout(5000);
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      await page.addInitScript(() => { try { if (!localStorage.getItem("vts_locale")) localStorage.setItem("vts_locale", "en"); } catch {} });
      await page.goto(stub.baseUrl, { waitUntil: "domcontentloaded" });
      await page.waitForSelector(sel);
      if (!(await waitUntil(() => stub.eventConnections() > 0, 5000))) fail("a: no event stream");
      await page.evaluate(() => document.fonts.ready);
      await check(page, sel, "a queued", { all: true });
      const event = (type, data) => stub.push(type, { task_id: TID, data });
      const barIs = (shown) => page.waitForFunction(([s, w]) => document.querySelector(`${s} .list-row-progress`).hidden !== w, [sel, shown]);
      event("task_status", { status: "running", recording_id: RID });
      event("step", { name: "transcribe_segments", status: "running" });
      await barIs(true);
      await page.waitForFunction((s) => document.querySelector(`${s} .list-row-state`).textContent.startsWith("Step 6"), sel);
      await check(page, sel, "a running", { all: false });
      // One digit more in the percentage is room the tags lose.
      const percent = () => page.$eval(`${sel} .list-row-progress-text`, (el) => el.textContent);
      const short = await percent();
      event("transcribe_progress", { segment_index: 50, total: 100 });
      await page.waitForFunction((s) => document.querySelector(s)._runtime.transcribe.current === 50, sel);
      await frames(page);
      const long = await percent();
      if (short.length >= long.length) fail(`a: the percentage went from ${short} to ${long}; the case proves nothing`);
      const stale = await page.$eval(`${sel} .task-tags`, (box) => box._fittedRoom !== box.clientWidth);
      if (stale) fail("a: the tags were not fitted to the room a longer percentage leaves");
      // Ticks: the percentage moves, the text and the bar's room do not.
      await page.evaluate(() => {
        window.__fits = 0;
        const real = window.fitRowTags;
        window.fitRowTags = function (box) { window.__fits += 1; return real(box); };
      });
      for (const n of [51, 52, 53, 54, 55]) event("transcribe_progress", { segment_index: n, total: 100 });
      await page.waitForFunction((s) => document.querySelector(s)._runtime.transcribe.current === 55, sel);
      await frames(page);
      if ((await percent()).length !== long.length) fail(`a: the percentage grew to ${await percent()} during the ticks`);
      const fits = await page.evaluate(() => window.__fits);
      if (fits !== 0) fail(`a: five progress events fitted the tags ${fits} times, expected 0`);
      event("task_status", { status: "queued", recording_id: RID });
      await barIs(false);
      await check(page, sel, "a queued again", { all: true });
      // c. German, through the real control (en -> ru -> de).
      event("task_status", { status: "paused", recording_id: RID });
      await page.waitForFunction((s) => document.querySelector(s).classList.contains("status-paused"), sel);
      for (const locale of ["ru", "de", "en"]) {
        const before = await page.$eval(`${sel} .list-row-state`, (el) => el.textContent);
        await page.evaluate(() => document.getElementById("locale-toggle-btn").click());
        await page.waitForFunction(([s, l, b]) => document.documentElement.lang === l && document.querySelector(`${s} .list-row-state`).textContent !== b, [sel, locale, before]);
        // As it stands and as a fresh fit makes it: the same choice. The
        // language may bring a font file of its own, which moves the widths.
        await page.waitForFunction((q) => {
          const el = document.querySelector(`${q} .list-row-state`);
          const { fontSize, fontFamily } = getComputedStyle(el);
          return document.fonts.check(`${fontSize} ${fontFamily}`, el.textContent);
        }, sel);
        await frames(page);
        const got = await readTags(page, sel);
        await page.evaluate((s) => fitRowTags(document.querySelector(`${s} .task-tags`)), sel);
        const fresh = await readTags(page, sel);
        if (got.cut.length || JSON.stringify(got) !== JSON.stringify(fresh)) fail(`c ${locale}: ${JSON.stringify(got)}, a fresh fit gives ${JSON.stringify(fresh)}`);
      }
      if (errors.length) fail(`a: ${errors.join("; ")}`);
      await page.close();
    }
    // ---- b ----
    {
      const lib = await startLibraryLiveServer([{
        ...recording(RID, TID, "2026-12-14T10:00:00Z", "Talk"), seen_at: "2026-12-14T10:00:00Z",
        duration_sec: 60, speaker_names: ["Anna"], tags: TAGS,
      }]);
      servers.push(lib);
      const sel = `#library-list [data-recording-id="${RID}"]`;
      const page = await browser.newPage({ viewport: { width: 520, height: 700 } });
      page.setDefaultTimeout(5000);
      await page.addInitScript(() => { try { localStorage.setItem("vts_locale", "en"); } catch {} });
      await page.goto(lib.baseUrl, { waitUntil: "domcontentloaded" });
      await page.click("#main-tab-library");
      await page.waitForSelector(sel);
      await page.evaluate(() => document.fonts.ready);
      await check(page, sel, "b before", { all: true });
      const repaint = (state) => page.evaluate(([s, st]) => {
        const row = document.querySelector(s);
        repaintLibraryCard(row, { ...row._recording, state: st });
      }, [sel, state]);
      await repaint("processing");
      await check(page, sel, "b processing", { all: false });
      await repaint("complete");
      await check(page, sel, "b complete again", { all: true });
      await page.close();
    }
  } finally {
    await browser.close();
    for (const s of servers) (s.close ? s.close() : s.server.close());
  }
  return failures;
}
