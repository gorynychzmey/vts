// About processing, after a by-hand check (vts-6ybt):
//
//  a. Each run's summary carries a visible chevron that turns when the run is
//     open: `display:flex` on the summary removes the native marker, and an
//     older run did not look openable.
//  b. The work time beside the status chip is named: a tooltip says what it
//     is.
//  c. At 375 px the date, status chip and work time share the summary's first
//     line: the time does not wrap onto a line of its own.
//  d. The run heading's date follows the UI language, not the browser's locale.
import { launch } from "../harness.mjs";
import { startRecordServer } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-about-polish";

const REC_ID = "0e0e0e0e-9999-4000-8000-000000000001";
const NEW_RUN = "0e0e0e0e-9999-4000-8000-0000000000a2";
const OLD_RUN = "0e0e0e0e-9999-4000-8000-0000000000a1";

const step = (name, status, started_at, finished_at) => ({ name, status, started_at, finished_at, attempt: 1, message: null });

function makeRun(id, created, status, steps) {
  return {
    id, status, queue: null, queue_position: null, source_url: "file://a.mp3", source_title: "Board meeting",
    created_at: created, updated_at: created,
    options: { language: "en", transcript: true, diarize: false, prompts: [] },
    steps, capabilities: {}, progress: {}, stats: { processing_seconds: 360 },
  };
}

const RUNS = [
  makeRun(NEW_RUN, "2026-12-12T10:00:00Z", "completed", [step("download", "completed", "2026-12-12T10:00:00Z", "2026-12-12T10:06:00Z")]),
  makeRun(OLD_RUN, "2026-08-01T10:00:00Z", "failed", [step("download", "completed", "2026-08-01T10:00:00Z", "2026-08-01T10:06:00Z")]),
];

export async function run() {
  const failures = [];
  const api = recordApi([recording(REC_ID, { source_task_id: NEW_RUN })]);
  api[`/api/recordings/${REC_ID}/runs`] = RUNS;
  api[`/api/tasks/${NEW_RUN}/log`] = "2026-12-12 10:00:00,000 INFO done";
  api["/api/prompts"] = [];
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(5) },
    onRequest(req, res, { path }) {
      if (req.method === "GET" && path === `/api/tasks/${NEW_RUN}`) {
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify(RUNS[0]));
        return true;
      }
      return req.method === "GET" && answerLookup(res, path);
    },
  });
  const browser = await launch();
  try {
    async function open(width, { uiLocale = "en", browserLocale } = {}) {
      const ctx = await browser.newContext({
        viewport: { width, height: 900 }, timezoneId: "UTC", ...(browserLocale ? { locale: browserLocale } : {}),
      });
      await ctx.addInitScript((l) => { try { localStorage.setItem("vts_locale", l); } catch {} }, uiLocale);
      const page = await ctx.newPage();
      const errors = [];
      page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
      await page.goto(`${stub.baseUrl}/r/${REC_ID}`, { waitUntil: "load" });
      await page.waitForSelector("#record-tab-processing", { timeout: 8000 });
      await page.click("#record-tab-processing");
      await page.waitForFunction(() => document.querySelectorAll("#record-panel-processing details.record-run").length === 2, null, { timeout: 5000 });
      await page.waitForTimeout(200);
      return { ctx, page, errors };
    }

    const read = (page) => page.evaluate(() => [...document.querySelectorAll("#record-panel-processing details.record-run")].map((d) => {
      const chevron = d.querySelector("summary .record-run-chevron");
      const rect = (el) => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, w: r.width, h: r.height }; };
      const time = d.querySelector("summary .record-run-time");
      return {
        open: d.open,
        chevron: chevron ? { ...rect(chevron), transform: getComputedStyle(chevron).transform } : null,
        timeTitle: time && time.title,
        heading: d.querySelector(".record-run-heading").textContent,
        headingBox: rect(d.querySelector(".record-run-heading")),
        timeBox: time && rect(time), chipBox: rect(d.querySelector("summary .task-status")),
        listStyle: getComputedStyle(d.querySelector("summary")).listStyleType,
        hscroll: d.querySelector("summary").scrollWidth - d.querySelector("summary").clientWidth,
      };
    }));

    {
      const { ctx, page, errors } = await open(375, { browserLocale: "de-DE" });
      const before = await read(page);
      if (before.length !== 2) failures.push(`setup: ${before.length} runs`);
      else {
        if (!before[0].open || before[1].open) failures.push(`setup: open states ${before.map((r) => r.open)}, expected [true,false]`);
        for (const [i, r] of before.entries()) {
          if (!r.chevron || r.chevron.w < 4 || r.chevron.h < 4) failures.push(`(a) run ${i} has no visible chevron: ${JSON.stringify(r.chevron)}`);
          if (r.timeTitle !== "Work time") failures.push(`(b) run ${i} work time tooltip is ${JSON.stringify(r.timeTitle)}, expected "Work time"`);
          if (!r.timeBox || r.timeBox.top >= r.headingBox.bottom) failures.push(`(c) run ${i}: the work time sits below the heading at 375 px (${JSON.stringify({ time: r.timeBox, heading: r.headingBox })})`);
          if (r.chipBox.top >= r.headingBox.bottom) failures.push(`(c) run ${i}: the status chip sits below the heading at 375 px`);
          if (r.listStyle !== "none") failures.push(`(a) run ${i}: the summary keeps list-style ${r.listStyle} (a second marker in browsers that draw one)`);
          if (r.hscroll > 0) failures.push(`(c) run ${i}: the summary scrolls sideways by ${r.hscroll}px`);
        }
        if (before[0].chevron && before[1].chevron && before[0].chevron.transform === before[1].chevron.transform) {
          failures.push(`(a) the chevron looks the same open and closed (${before[0].chevron?.transform})`);
        }
        // (d) UI English, browser German: 1 Aug 2026 in the English order.
        if (!before[1].heading.includes("8/1/2026")) failures.push(`(d) the run heading reads ${JSON.stringify(before[1].heading)}, expected the English date 8/1/2026`);
        await page.click("#record-panel-processing details.record-run:nth-child(2) > summary");
        await page.waitForTimeout(250);
        const after = await read(page);
        if (!after[1].open) failures.push("setup: the older run did not open on a click");
        else if (after[1].chevron?.transform !== before[0].chevron?.transform) {
          failures.push(`(a) an opened run's chevron is ${after[1].chevron?.transform}, the first run's open one is ${before[0].chevron?.transform}`);
        }
      }
      failures.push(...errors);
      await ctx.close();
    }
    {
      // German UI, English browser: the date and the tooltip are German.
      const { ctx, page, errors } = await open(1100, { uiLocale: "de", browserLocale: "en-US" });
      const r = await read(page);
      if (!r[1].heading.includes("1.8.2026")) failures.push(`(d) the run heading reads ${JSON.stringify(r[1].heading)}, expected the German date 1.8.2026`);
      if (r[0].timeTitle !== "Bearbeitungszeit") failures.push(`(b) the German tooltip is ${JSON.stringify(r[0].timeTitle)}`);
      failures.push(...errors);
      await ctx.close();
    }
  } finally {
    stub.server.close();
    await browser.close();
  }
  return failures;
}
