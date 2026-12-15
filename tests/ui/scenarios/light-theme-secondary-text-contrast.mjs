// Secondary text in the light theme is readable: at least 4.5:1 against what
// it sits on (WCAG AA for body-size text) — vts-q4kx.
//
// --ink-faint (#9aa39a) gave 2.1-2.6:1 and --ink-mute (#7c867d) 3.0-3.8:1:
// a card's duration and size, the transcript-size chips, progress captions,
// inactive tabs and segments, field labels. Measured on computed colours
// against the nearest opaque background up the tree.
import { startStubServer, launch, openPage, settled } from "../harness.mjs";
import { startFinishedRecording, openFinished } from "../record-page-stub.mjs";

export const name = "light-theme-secondary-text-contrast";

// A running task: its Processing row's line 2 (the step and the overall
// percentage) is the list's secondary text since the rows replaced the cards
// (vts-6ybt). The card's meta line, size chips and progress captions went with
// the card; the result tabs are measured on the recording page.
const iso = new Date().toISOString();
const TASKS = [{
  id: "t0", status: "running",
  source_url: "file:///x/meeting.m4a", source_title: "meeting.m4a", display_name: "Meeting",
  created_at: iso, updated_at: iso, media_path: "/m.mp4",
  options: { transcript: true, prompts: [] },
  steps: [{ name: "download", status: "completed", started_at: iso, finished_at: iso }],
  stats: { media_seconds: 1830, media_bytes: 41000000 },
  capabilities: { can_restart_summary: false, can_restart_final_summary: false },
}];

const LIST_SELECTORS = [
  ".list-row-state", ".list-row-progress-text",
  ".segmented > button:not(.active)", ".field-label",
];
const RECORD_SELECTORS = ["#record-tabs .tab-btn:not(.active)"];

function measure(sels) {
  const parse = (c) => { const m = c.match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(",").map(Number); return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 }; };
  const lum = ({ r, g, b }) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const bgOf = (el) => { for (let e = el; e; e = e.parentElement) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c.a >= 0.99) return c; } return parse(getComputedStyle(document.body).backgroundColor) || { r: 239, g: 234, b: 224 }; };
  const out = [];
  for (const sel of sels) {
    for (const el of document.querySelectorAll(sel)) {
      if (!el.offsetParent || !el.textContent.trim()) continue;
      const fg = parse(getComputedStyle(el).color); const bg = bgOf(el);
      const [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x);
      out.push({ sel, text: el.textContent.trim().slice(0, 30), ratio: Math.round(((a + 0.05) / (b + 0.05)) * 100) / 100 });
    }
  }
  return out;
}

export async function run() {
  const { server, baseUrl } = await startStubServer({ "/api/tasks": TASKS });
  const { stub, url } = await startFinishedRecording();
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors } = await openPage(browser, baseUrl, { width: 1200, height: 1000 });
    await page.evaluate(() => localStorage.setItem("vts_theme", "light"));
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForSelector('.task[data-task-id="t0"] .list-row-state', { state: "visible" });
    await settled(page);
    const res = await page.evaluate(measure, LIST_SELECTORS);

    const rec = await openFinished(browser, url, {
      viewport: { width: 1200, height: 1000 },
      init: () => localStorage.setItem("vts_theme", "light"),
    });
    if (!rec.ready) failures.push("setup: the recording page never came up");
    res.push(...await rec.page.evaluate(measure, RECORD_SELECTORS));

    const seen = new Set(res.map((r) => r.sel));
    for (const sel of [".list-row-state", ".list-row-progress-text", "#record-tabs .tab-btn:not(.active)"]) {
      if (!seen.has(sel)) failures.push(`setup: nothing visible matched ${sel}`);
    }
    for (const r of res) {
      if (r.ratio < 4.5) failures.push(`${r.sel} "${r.text}" contrast ${r.ratio}:1, below 4.5:1`);
    }
    failures.push(...errors, ...rec.errors);
  } finally {
    await browser.close();
    server.close();
    stub.close();
  }
  return failures;
}
