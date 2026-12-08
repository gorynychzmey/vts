// Secondary text in the light theme is readable: at least 4.5:1 against what
// it sits on (WCAG AA for body-size text) — vts-q4kx.
//
// --ink-faint (#9aa39a) gave 2.1-2.6:1 and --ink-mute (#7c867d) 3.0-3.8:1:
// a card's duration and size, the transcript-size chips, progress captions,
// inactive tabs and segments, field labels. Measured on computed colours
// against the nearest opaque background up the tree.
import { startStubServer, launch, openPage, settled } from "../harness.mjs";

export const name = "light-theme-secondary-text-contrast";

const iso = new Date().toISOString();
const TASKS = [{
  id: "t0", status: "completed",
  source_url: "file:///x/meeting.m4a", source_title: "meeting.m4a", display_name: "Meeting",
  created_at: iso, updated_at: iso, media_path: "/m.mp4",
  transcript_path: "/x/transcript.txt", summary_path: "/x/summary/final.md",
  options: { transcript: true, prompts: [] },
  steps: [{ name: "summarize_final", status: "completed", started_at: iso, finished_at: iso }],
  stats: { media_seconds: 1830, media_bytes: 41000000, transcript_chars: 38100, summary_chars: 640 },
  capabilities: { can_restart_summary: false, can_restart_final_summary: false },
}];

const SELECTORS = [
  ".task-meta-row", ".task-size-label", ".progress-caption", ".tab-btn:not(.active)",
  ".segmented > button:not(.active)", ".field-label", ".task-expired:not(.hidden)",
];

export async function run() {
  const { server, baseUrl } = await startStubServer({ "/api/tasks": TASKS });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors } = await openPage(browser, baseUrl, { width: 1200, height: 1000 });
    await page.evaluate(() => localStorage.setItem("vts_theme", "light"));
    await page.reload({ waitUntil: "networkidle" });
    const card = '.task[data-task-id="t0"]';
    await page.waitForSelector(`${card} .toggle-btn`, { state: "visible" });
    await page.click(`${card} .toggle-btn`);
    await settled(page);
    const res = await page.evaluate((sels) => {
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
    }, SELECTORS);
    const seen = new Set(res.map((r) => r.sel));
    for (const sel of [".task-meta-row", ".tab-btn:not(.active)", ".progress-caption"]) {
      if (!seen.has(sel)) failures.push(`setup: nothing visible matched ${sel}`);
    }
    for (const r of res) {
      if (r.ratio < 4.5) failures.push(`${r.sel} "${r.text}" contrast ${r.ratio}:1, below 4.5:1`);
    }
    failures.push(...errors);
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
