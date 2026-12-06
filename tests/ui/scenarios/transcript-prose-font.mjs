// Transcripts and results read as prose; only the log stays monospace
// (vts-p4s0).
//
// The text panels were IBM Plex Mono at the browser's 16px — body had no
// font-size, so anything without its own size fell back to 16px against a
// 13.5px interface. On a phone the transcript wrapped to 3-4 words a line.
// Measured on computed styles of the real card panels, which is what the
// reader gets; the log keeps the monospace face because its columns line up.
import { startStubServer, launch, openPage } from "../harness.mjs";

export const name = "transcript-prose-font";

const iso = new Date().toISOString();
const TASKS = [{
  id: "t0", status: "completed",
  source_url: "https://y/t0", source_title: "Meeting", display_name: "Meeting",
  created_at: iso, updated_at: iso, media_path: "/m.mp4",
  transcript_path: "/x/transcript.txt", summary_path: "/x/summary/final.md",
  options: { transcript: true, prompts: [] },
  steps: [{ name: "summarize_final", status: "completed", started_at: iso, finished_at: iso }],
  capabilities: { can_restart_summary: false, can_restart_final_summary: false },
}];

const MONO = /mono/i;

export async function run() {
  const { server, baseUrl } = await startStubServer({ "/api/tasks": TASKS });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    await page.waitForSelector('.task[data-task-id="t0"]', { state: "attached" });
    const got = await page.evaluate(() => {
      const card = document.querySelector('.task[data-task-id="t0"]');
      const style = (sel) => {
        const el = card.querySelector(sel);
        if (!el) return null;
        const cs = getComputedStyle(el);
        return { family: cs.fontFamily, size: cs.fontSize };
      };
      return {
        body: getComputedStyle(document.body).fontSize,
        transcript: style("pre.tab-content.transcript"),
        summary: style("pre.tab-content.summary"),
        redacted: style("pre.tab-content.redacted"),
        log: style("pre.tab-content.log"),
      };
    });

    if (got.body !== "13.5px") failures.push(`body font-size is ${got.body}, expected the 13.5px interface size`);
    for (const panel of ["transcript", "summary", "redacted"]) {
      const s = got[panel];
      if (!s) { failures.push(`no ${panel} panel in the card`); continue; }
      if (MONO.test(s.family)) failures.push(`${panel} panel is monospace (${s.family}), expected the prose face`);
      if (s.size !== "13.5px") failures.push(`${panel} panel is ${s.size}, expected 13.5px`);
    }
    if (!got.log) failures.push("no log panel in the card");
    else if (!MONO.test(got.log.family)) failures.push(`log panel lost its monospace face (${got.log.family})`);

    failures.push(...errors);
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
