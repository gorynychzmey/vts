// Polish of the Processing / Library rows after a by-hand check (vts-6ybt):
//
//  a. A failed Processing row says "Failed: <detail>" in full at 375 px (it
//     used to point at Resume and the Log, neither of which is on the row).
//  b. The Processing list's heading and its end marker use the Processing
//     wording, not "Tasks".
//  c. At 375 px a Library row's tags never cut a chip mid-word: a chip is
//     shown whole or not at all, a "+N" chip counts the hidden ones, and the
//     speakers keep their text whole. At 1100 px every tag shows.
//  d. The row's date follows the chosen UI language, not the browser's locale.
import { launch } from "../harness.mjs";
import { startRecordServer } from "../record-stub.mjs";
import { startLibraryLiveServer, recording } from "../library-live-stub.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

export const name = "list-rows-polish";

const TID = "00000003-6666-4000-8000-000000000000";
const rid = (n) => `aaaaaaaa-9999-4000-8000-${String(n).padStart(12, "0")}`;

const failedTask = {
  id: TID, recording_id: "rec-3", source_url: "https://example.com/v3", source_title: "Run 3",
  status: "failed", awaiting_step: null, unresolved_voices: null, queue: null, queue_position: null,
  transcript_path: null, summary_path: null, media_path: null,
  error_message: "ffmpeg exited with 1", failure_code: null,
  options: { transcript: true, diarize: true, prompts: [] },
  steps: [], tags: [],
  capabilities: { can_restart_summary: false, can_restart_final_summary: false, can_resolve_speakers: false },
  created_at: "2026-12-14T12:00:44.000000+00:00", updated_at: "2026-12-14T12:00:44.000000+00:00",
  progress: { transcribe: { current: 0, total: 0 }, summary: { current: 0, total: 0 } }, stats: {},
};

function dataset() {
  const at = (h) => `2026-12-1${h}T10:00:00Z`;
  return [
    // three tags, four speakers: the tags yield to the speakers
    {
      ...recording(rid(1), "t-1", at(4), "Weekly planning call with the product and design teams"),
      seen_at: null, duration_sec: 3725, speaker_names: ["Anna", "Boris", "Clara", "Dan"],
      tags: [{ id: 1, name: "work" }, { id: 2, name: "roadmap" }, { id: 3, name: "q1-planning" }],
    },
    // one speaker, four tags: some tags fit, the rest are counted
    {
      ...recording(rid(2), "t-2", at(3), "Interview Anna"),
      seen_at: at(3), duration_sec: 1250, speaker_names: ["Anna"],
      tags: [{ id: 4, name: "interview" }, { id: 5, name: "hiring" }, { id: 6, name: "panel" }, { id: 7, name: "followup" }],
    },
    // one tag longer than the line: shown whole or counted, never cut
    {
      ...recording(rid(3), "t-3", at(2), "Long tag"),
      seen_at: at(2), duration_sec: 60, speaker_names: ["Anna"],
      tags: [{ id: 8, name: "a-tag-name-of-sixty-four-characters-".repeat(2).slice(0, 64) }],
    },
  ];
}

const TOTALS = { 1: 3, 2: 4, 3: 1 };
const row = (n) => `#library-list [data-recording-id="${rid(n)}"]`;

// For one row: the speakers text and whether it is cut, each tag chip with
// whether it is visible and whole inside the tag box.
const readRow = (page, n) => page.evaluate((sel) => {
  const el = document.querySelector(sel);
  const lead = el.querySelector(".list-row-meta-lead");
  const box = el.querySelector(".task-tags");
  const boxRect = box.getBoundingClientRect();
  const chips = Array.from(box.querySelectorAll(".tag-chip")).map((chip) => {
    const r = chip.getBoundingClientRect();
    const shown = getComputedStyle(chip).display !== "none" && r.width > 0;
    const label = chip.querySelector(".tag-chip-label");
    return {
      text: chip.textContent.trim(), shown, clipped: shown && label.scrollWidth > label.clientWidth + 1, more: chip.classList.contains("tag-more"),
      whole: shown && r.left >= boxRect.left - 0.5 && r.right <= boxRect.right + 0.5,
    };
  });
  return {
    lead: lead.textContent, leadCut: lead.scrollWidth > lead.clientWidth + 1,
    chips, boxHidden: box.classList.contains("hidden"),
    rowOverflow: el.scrollWidth > el.clientWidth + 1,
  };
}, row(n));

async function openLibraryAs(browser, baseUrl, { width, uiLocale, browserLocale, init }) {
  const ctx = await browser.newContext({
    viewport: { width, height: 900 }, timezoneId: "UTC", ...(browserLocale ? { locale: browserLocale } : {}),
  });
  await ctx.addInitScript((l) => { try { localStorage.setItem("vts_locale", l); } catch {} }, uiLocale);
  if (init) await ctx.addInitScript(init);
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
  await page.waitForSelector("#main-tab-library", { timeout: 8000 });
  await page.click("#main-tab-library");
  await page.waitForSelector(row(2), { timeout: 8000 });
  await page.waitForTimeout(300);
  return { ctx, page, errors };
}

export async function run() {
  const failures = [];
  const browser = await launch();
  const servers = [];
  try {
    // ---- a, b: Processing ----
    const proc = await startRecordServer({
      api: {
        "/api/status-config": { status_flags: STATUS_FLAGS, tasks_page_size: 20 },
        "/api/speakers": [], "/api/delivery-adapters": { adapters: [] },
        "/api/delivery-credentials": [], "/api/delivery-targets": [],
        "/api/presets": [], "/api/me/default_preset": {},
        "/api/tasks": [failedTask], "/api/tasks/count": { total: 1 }, "/api/tasks/queue-positions": {},
      },
    });
    servers.push(proc);
    {
      const page = await browser.newPage({ viewport: { width: 375, height: 800 }, timezoneId: "UTC" });
      await page.addInitScript(() => { try { localStorage.setItem("vts_locale", "en"); } catch {} });
      await page.goto(proc.baseUrl, { waitUntil: "domcontentloaded" });
      const ok = await page.waitForSelector(`#task-list [data-task-id="${TID}"]`, { timeout: 8000 }).then(() => true, () => false);
      if (!ok) failures.push("setup: the failed row never appeared");
      else {
        await page.waitForTimeout(300);
        const g = await page.evaluate((sel) => {
          const state = document.querySelector(`${sel} .list-row-state`);
          const heading = document.querySelector("#view-tasks .task-section h2");
          const end = document.querySelector("#task-sentinel .task-sentinel-end");
          return {
            text: state.textContent.trim(), cut: state.scrollWidth > state.clientWidth + 1,
            heading: heading && heading.textContent.trim(), endKey: end && end.getAttribute("data-i18n"),
            endText: end && end.textContent.trim(),
          };
        }, `#task-list [data-task-id="${TID}"]`);
        if (g.text !== "Failed: ffmpeg exited with 1") failures.push(`(a) failed row line 2 reads ${JSON.stringify(g.text)}, expected "Failed: ffmpeg exited with 1"`);
        if (g.cut) failures.push("(a) the failed row's detail is cut with an ellipsis at 375 px");
        if (g.heading !== "Processing") failures.push(`(b) the list heading reads ${JSON.stringify(g.heading)}, expected "Processing"`);
        if (g.endText !== "No more runs") failures.push(`(b) the list's end marker reads ${JSON.stringify(g.endText)}, expected "No more runs"`);
      }
      await page.close();
    }

    // ---- c, d: Library ----
    const lib = await startLibraryLiveServer(dataset());
    servers.push(lib);
    {
      const { ctx, page, errors } = await openLibraryAs(browser, lib.baseUrl, { width: 375, uiLocale: "en", browserLocale: "de-DE" });
      const r1 = await readRow(page, 1);
      const r2 = await readRow(page, 2);
      const r3 = await readRow(page, 3);
      for (const [label, r] of [["row 1", r1], ["row 2", r2], ["row 3", r3]]) {
        const cut = r.chips.filter((c) => c.shown && (!c.whole || c.clipped));
        if (cut.length) failures.push(`(c) ${label}: chip(s) cut by the tag box at 375 px: ${JSON.stringify(cut)}`);
        if (r.rowOverflow) failures.push(`(c) ${label} overflows sideways at 375 px`);
        const shownTags = r.chips.filter((c) => c.shown && !c.more).length;
        const more = r.chips.find((c) => c.more && c.shown);
        const total = TOTALS[label.slice(4)];
        if (more) {
          if (more.text !== `+${total - shownTags}`) failures.push(`(c) ${label}: "${more.text}" with ${shownTags} of ${total} tags shown`);
        } else if (shownTags !== total && !r.boxHidden) {
          failures.push(`(c) ${label}: ${shownTags} of ${total} tags shown and no +N chip`);
        }
      }
      if (r1.leadCut) failures.push(`(c) row 1: the speakers are cut: ${JSON.stringify(r1.lead)}`);
      if (!r1.lead.includes("Anna, Boris, Clara")) failures.push(`(c) row 1 meta reads ${JSON.stringify(r1.lead)}, expected the three named speakers`);
      if (r2.chips.filter((c) => c.shown && !c.more).length < 1) failures.push("(c) row 2: no tag fits next to one speaker at 375 px");
      // (d) the UI is English, the browser German: the date is the English one.
      if (!r1.lead.startsWith("12/14/2026")) failures.push(`(d) the date reads ${JSON.stringify(r1.lead.slice(0, 12))} with the UI in English and the browser in German, expected 12/14/2026`);
      failures.push(...errors);
      await ctx.close();
    }
    {
      // (d) the browser's regional variant of the UI language is kept: UI
      // English in a British browser reads day first.
      const { ctx, page, errors } = await openLibraryAs(browser, lib.baseUrl, { width: 1100, uiLocale: "en", browserLocale: "en-GB" });
      const r1 = await readRow(page, 1);
      if (!r1.lead.startsWith("14/12/2026")) failures.push(`(d) the date reads ${JSON.stringify(r1.lead.slice(0, 12))} with the UI in English and the browser in en-GB, expected 14/12/2026`);
      failures.push(...errors);
      await ctx.close();
    }
    {
      // (e) a row whose tags did not change keeps its chips on a re-render
      // (a progress event repaints the row on every tick). Rows are never
      // observed one by one: a hidden or removed row reports nothing, so a
      // per-row observer could not let go of it. Only the two lists are.
      const init = () => {
        window.__observed = [];
        const orig = ResizeObserver.prototype.observe;
        ResizeObserver.prototype.observe = function (el) { window.__observed.push(el.id || el.className); return orig.apply(this, arguments); };
      };
      const { ctx, page, errors } = await openLibraryAs(browser, lib.baseUrl, { width: 375, uiLocale: "en", init });
      await page.evaluate((sel) => {
        const box = document.querySelector(`${sel} .task-tags`);
        box.firstElementChild.dataset.mark = "kept";
        paintRecordingRow(document.querySelector(sel), document.querySelector(sel)._recording);
      }, row(2));
      const kept = await page.evaluate((sel) => document.querySelector(`${sel} .task-tags`).firstElementChild.dataset.mark, row(2));
      if (kept !== "kept") failures.push("(e) repainting a row with unchanged tags rebuilt its chips");
      // tags some -> none, a row removed, and a row removed while the tab is hidden
      await page.evaluate((sel) => {
        const el = document.querySelector(sel);
        el._recording = { ...el._recording, tags: [] };
        renderTaskTags(el);
      }, row(1));
      await page.evaluate((sel) => document.querySelector(sel).remove(), row(1));
      await page.click("#main-tab-tasks").catch(() => page.click("[data-view=tasks]"));
      await page.evaluate((sel) => document.querySelector(sel).remove(), row(3));
      const observed = await page.evaluate(() => window.__observed.slice());
      if (JSON.stringify(observed.sort()) !== JSON.stringify(["library-list", "task-list"])) {
        failures.push(`(e) ResizeObserver watched ${JSON.stringify(observed)}, expected only the two lists`);
      }
      // After a language switch the line's words change width: no chip is cut.
      await page.evaluate(() => { state.locale = "de"; applyI18nToPage(); });
      for (const n of [2]) {
        const r = await readRow(page, n);
        const cutDe = r.chips.filter((c) => c.shown && (!c.whole || c.clipped));
        if (cutDe.length) failures.push(`(e) row ${n} has cut chip(s) after a language switch: ${JSON.stringify(cutDe)}`);
      }
      await page.evaluate(() => { state.locale = "en"; applyI18nToPage(); });
      // (f) a row added later is fitted at once: no chip cut at 375 px
      await page.click("#main-tab-library");
      await page.evaluate((r) => {
        const el = renderRecordingRow(r);
        libraryList.prepend(el);
      }, { ...dataset()[0], id: rid(9), title: "Added later" });
      await page.waitForTimeout(150);
      const added = await readRow(page, 9);
      const addedCut = added.chips.filter((c) => c.shown && (!c.whole || c.clipped));
      if (addedCut.length) failures.push(`(f) a row added later has cut chip(s): ${JSON.stringify(addedCut)}`);
      if (added.chips.some((c) => c.shown) === false) failures.push("(f) a row added later shows no tag chip at all");
      failures.push(...errors);
      await ctx.close();
    }
    {
      const { ctx, page, errors } = await openLibraryAs(browser, lib.baseUrl, { width: 1100, uiLocale: "de", browserLocale: "en-US" });
      const r1 = await readRow(page, 1);
      const r2 = await readRow(page, 2);
      if (!r1.lead.startsWith("14.12.2026")) failures.push(`(d) the date reads ${JSON.stringify(r1.lead.slice(0, 12))} with the UI in German, expected 14.12.2026`);
      for (const [label, r, total] of [["row 1", r1, 3], ["row 2", r2, 4]]) {
        const shown = r.chips.filter((c) => c.shown && !c.more && c.whole).length;
        if (shown !== total || r.chips.some((c) => c.more && c.shown)) failures.push(`(c) ${label} at 1100 px shows ${shown} of ${total} tags or a +N chip`);
      }
      failures.push(...errors);
      await ctx.close();
    }
  } finally {
    for (const s of servers) s.server.close();
    await browser.close();
  }
  return failures;
}
