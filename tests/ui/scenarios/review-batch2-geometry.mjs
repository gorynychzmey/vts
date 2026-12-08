// Layout defects from the global UI review, batch 2 (vts-q4kx), each measured
// as the user sees it:
//
//   1. On a phone a long status chip ("wartet auf Stimmzuordnung") ran into
//      the elapsed clock beside it: the chip could not shrink or wrap.
//   2. The prompt picker is 352px wide and anchored to the pill's left edge:
//      when the pill sits far right (German at 1280px) or the screen is narrow
//      (320px) it ran past the viewport, cutting names and badges off.
//   3. The About dialog's title did not wrap: a long task name ran under the
//      close button and made the dialog scroll sideways.
import { startStubServer, launch, openPage, clickReal, settled, openTaskAbout } from "../harness.mjs";

export const name = "review-batch2-geometry";

const TASK_ID = "77777777-7777-7777-7777-777777777777";
const LONG_ID = "88888888-8888-8888-8888-888888888888";
const FLAGS = {
  awaiting_input: {
    is_active: false, is_pending: false, is_finished: false, shows_progress: false,
    can_pause: false, can_resume: true, can_archive: true, needs_input: true,
  },
};
const iso = "2026-07-17T10:00:00Z";
const AWAITING = {
  id: TASK_ID, source_url: "http://x/v", source_title: "Planung", display_name: "Planung",
  status: "awaiting_input", awaiting_step: "match_speakers",
  queue: null, queue_position: null, transcript_path: null, summary_path: null,
  options: { transcript: true, diarize: true, prompts: [] },
  steps: [
    { name: "diarize", status: "completed", started_at: iso, finished_at: "2026-07-17T10:01:00Z" },
    { name: "match_speakers", status: "failed", started_at: "2026-07-17T10:01:00Z", finished_at: null },
  ],
  capabilities: { can_restart_summary: false, can_restart_final_summary: false },
  created_at: iso, updated_at: iso, started_at: iso, progress: {}, stats: { media_seconds: 600 },
};
const LONG_TITLE = "Стратегическая сессия правления: инвестиционная программа 2027, бюджет на ИТ и кадровые вопросы по региональным офисам (часть 3, полная запись)";
const LONG = {
  id: LONG_ID, status: "completed", source_url: "https://y/long", source_title: LONG_TITLE, display_name: LONG_TITLE,
  created_at: iso, updated_at: iso, media_path: "/m.mp4", summary_path: "/x/summary/final.md",
  options: { transcript: true, prompts: [] },
  steps: [{ name: "summarize_final", status: "completed", started_at: iso, finished_at: iso }],
  capabilities: { can_restart_summary: false, can_restart_final_summary: false },
};
const PROMPTS = [
  { source: "user", id: "p0", name: "Summary", editable: true, is_system: true },
  { source: "user", id: "p1", name: "Протокол встречи", editable: true, is_system: false },
  { source: "user", id: "p2", name: "Мемо для руководителя (одна страница, без воды, с решениями и сроками)", editable: true, is_system: false },
];

async function withLocale(browser, baseUrl, locale, viewport) {
  const { page, errors } = await openPage(browser, baseUrl, viewport);
  await page.evaluate((l) => localStorage.setItem("vts_locale", l), locale);
  await page.reload({ waitUntil: "networkidle" });
  await page.waitForFunction((l) => document.documentElement.lang === l, locale, { timeout: 5000 });
  await settled(page);
  return { page, errors };
}

export async function run() {
  const { server, baseUrl } = await startStubServer({
    "/api/status-config": { status_flags: FLAGS },
    "/api/tasks": [AWAITING, LONG],
    "/api/prompts": PROMPTS,
  });
  const browser = await launch();
  const failures = [];
  try {
    // --- 1. status chip vs clock on a phone ---
    for (const [locale, width] of [["de", 360], ["de", 390], ["ru", 360]]) {
      const { page, errors } = await withLocale(browser, baseUrl, locale, { width, height: 800 });
      const card = `.task[data-task-id="${TASK_ID}"]`;
      await page.waitForSelector(`${card} .task-status`, { state: "visible" });
      const g = await page.evaluate((sel) => {
        const c = document.querySelector(sel);
        const box = (q) => { const el = c.querySelector(q); if (!el || !el.offsetParent) return null; const r = el.getBoundingClientRect(); return { l: r.left, r: r.right, t: r.top, b: r.bottom, text: el.textContent.trim() }; };
        return { status: box(".task-status"), clock: box(".task-runtime"), vw: document.documentElement.clientWidth };
      }, card);
      if (!g.status) { failures.push(`${locale} ${width}px: no status chip`); }
      else {
        if (g.status.r > g.vw) failures.push(`${locale} ${width}px: status chip runs past the screen (${Math.round(g.status.r)} > ${g.vw})`);
        if (g.clock && g.clock.text) {
          const overlapX = Math.min(g.status.r, g.clock.r) - Math.max(g.status.l, g.clock.l);
          const overlapY = Math.min(g.status.b, g.clock.b) - Math.max(g.status.t, g.clock.t);
          if (overlapX > 0.5 && overlapY > 0.5) {
            failures.push(`${locale} ${width}px: status "${g.status.text}" overlaps the clock "${g.clock.text}" by ${Math.round(overlapX)}px`);
          }
        }
      }
      failures.push(...errors.map((e) => `${locale} ${width}px: ${e}`));
      await page.close();
    }

    // --- 2. prompt picker stays on screen ---
    for (const [locale, width] of [["de", 1280], ["ru", 320], ["de", 360]]) {
      const { page } = await withLocale(browser, baseUrl, locale, { width, height: 900 });
      await clickReal(page, "#prompt-select .prompt-select-toggle");
      await page.waitForSelector("#prompt-select .prompt-select-popover", { state: "visible" });
      await settled(page);
      const g = await page.evaluate(() => {
        const pop = document.querySelector("#prompt-select .prompt-select-popover");
        const r = pop.getBoundingClientRect();
        const clipped = [...pop.querySelectorAll(".prompt-badge")].filter((b) => {
          const br = b.getBoundingClientRect();
          return br.right > r.right + 0.5 || br.width < 4;
        }).length;
        return { l: r.left, r: r.right, vw: document.documentElement.clientWidth, sw: document.documentElement.scrollWidth, clipped };
      });
      if (g.l < 0 || g.r > g.vw) failures.push(`${locale} ${width}px: prompt picker spans ${Math.round(g.l)}..${Math.round(g.r)}, viewport ${g.vw}`);
      if (g.sw > g.vw) failures.push(`${locale} ${width}px: the open picker makes the page scroll sideways (scrollWidth ${g.sw} > ${g.vw})`);
      if (g.clipped) failures.push(`${locale} ${width}px: ${g.clipped} prompt badge(s) cut off inside the picker`);
      await page.close();
    }

    // --- 3. About dialog title wraps and leaves the close button alone ---
    for (const width of [1100, 390]) {
      const { page } = await withLocale(browser, baseUrl, "ru", { width, height: 900 });
      await openTaskAbout(page, `.task[data-task-id="${LONG_ID}"]`);
      await page.waitForFunction(() => document.getElementById("task-about-dialog")?.open);
      const g = await page.evaluate(() => {
        const d = document.getElementById("task-about-dialog");
        const close = d.querySelector("button[class*='close'], .dialog-close, [data-close]") || [...d.querySelectorAll("button")].find((b) => b.getBoundingClientRect().top - d.getBoundingClientRect().top < 80);
        const title = d.querySelector(".about-title-row a, .about-title-row h2, .about-title, h2");
        const cr = close.getBoundingClientRect();
        const tr = title.getBoundingClientRect();
        return {
          closeW: Math.round(cr.width), closeH: Math.round(cr.height),
          overlap: Math.min(tr.right, cr.right) - Math.max(tr.left, cr.left) > 0.5 && Math.min(tr.bottom, cr.bottom) - Math.max(tr.top, cr.top) > 0.5,
          sideScroll: d.scrollWidth - d.clientWidth,
        };
      });
      if (g.overlap) failures.push(`${width}px: About title runs under the close button`);
      if (g.closeW < 28 || Math.abs(g.closeW - g.closeH) > 2) failures.push(`${width}px: About close button squeezed to ${g.closeW}x${g.closeH}`);
      if (g.sideScroll > 1) failures.push(`${width}px: About dialog scrolls sideways by ${g.sideScroll}px`);
      await page.close();
    }
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
