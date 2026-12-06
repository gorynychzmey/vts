// Three small visual defects from the global UI review (vts-561w), each
// measured as the user sees it:
//
//   1. On a phone the voice-resolution dialog's action row overflowed to the
//      LEFT (it is end-justified and did not wrap): "Cancel" sat off-screen
//      where no scroll reaches it, at 360px in ru and at 390px in de.
//   2. The voice registry's initials had no circle: only .avatar.lg existed,
//      the base .avatar it modifies did not.
//   3. Checkboxes were browser blue inside the terracotta option pills — no
//      accent-color anywhere.
import { startStubServer, launch, openPage, clickReal, dialogOpen, openFromHeaderMenu, settled } from "../harness.mjs";

export const name = "review-small-css-defects";

const TASK_ID = "77777777-7777-7777-7777-777777777777";
const FLAGS = {
  awaiting_input: {
    is_active: false, is_pending: false, is_finished: false, shows_progress: false,
    can_pause: false, can_resume: true, can_archive: true, needs_input: true,
  },
};
const AWAITING_TASK = {
  id: TASK_ID, source_url: "http://x/v", source_title: "Meeting recording",
  status: "awaiting_input", awaiting_step: "match_speakers",
  queue: null, queue_position: null, transcript_path: null, summary_path: null,
  options: { transcript: true, diarize: true, prompts: [] },
  steps: [
    { name: "diarize", status: "completed", started_at: "2026-07-17T10:00:00Z", finished_at: "2026-07-17T10:01:00Z" },
    { name: "match_speakers", status: "failed", started_at: "2026-07-17T10:01:00Z", finished_at: null },
  ],
  capabilities: { can_restart_summary: false, can_restart_final_summary: false },
  created_at: "2026-07-17T10:00:00Z", updated_at: "2026-07-17T10:01:00Z",
  progress: {}, stats: { media_seconds: 600 },
};
const match = (label, share) => ({
  outcome: "grey", speaker_id: null, distance: 0.32, share, seconds: 120, noise: false,
  display_label: label, decided_speaker_id: null, decided_name: null, decided_is_noise: null,
  candidates: [{ speaker_id: "sp1", name: "Пётр Петров", distance: 0.32 }],
});
const SPEAKERS = [
  { id: "sp1", name: "Пётр Петров", sample_count: 2 },
  { id: "sp2", name: "Игорь (ООО «Вектор»)", sample_count: 1 },
];

async function openLocale(browser, baseUrl, locale, viewport) {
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
    "/api/tasks": [AWAITING_TASK],
    [`/api/tasks/${TASK_ID}/speaker-matches`]: { SPEAKER_00: match("Голос 1", 0.6), SPEAKER_01: match("Голос 2", 0.4) },
    "/api/speakers": SPEAKERS,
  });
  const browser = await launch();
  const failures = [];
  try {
    // --- 1. voice dialog actions stay on screen on a phone ---
    for (const [locale, width] of [["ru", 360], ["de", 390], ["de", 360]]) {
      const { page, errors } = await openLocale(browser, baseUrl, locale, { width, height: 800 });
      await page.waitForSelector(`[data-task-id="${TASK_ID}"]`, { timeout: 5000 });
      await clickReal(page, `[data-task-id="${TASK_ID}"] .task-menu-btn`);
      await page.waitForSelector(`[data-task-id="${TASK_ID}"] .resolve-voices-btn`, { state: "visible" });
      await clickReal(page, `[data-task-id="${TASK_ID}"] .resolve-voices-btn`);
      await page.waitForFunction(() => document.getElementById("voice-resolution-dialog")?.open);
      await page.waitForSelector("#voice-list .voice-row", { state: "visible" });
      await settled(page);
      const off = await page.evaluate(() => {
        const out = [];
        const vw = document.documentElement.clientWidth;
        for (const b of document.querySelectorAll("#voice-resolution-dialog .voice-dialog-actions button")) {
          const r = b.getBoundingClientRect();
          if (!r.width || getComputedStyle(b).display === "none") continue;
          if (r.left < 0 || r.right > vw) out.push(`${(b.textContent || "").trim()} at ${Math.round(r.left)}..${Math.round(r.right)} (viewport ${vw})`);
        }
        return out;
      });
      if (off.length) failures.push(`${locale} ${width}px: voice dialog buttons off-screen: ${off.join("; ")}`);
      failures.push(...errors.map((e) => `${locale} ${width}px: ${e}`));
      await page.close();
    }

    // --- 2. registry initials sit in a circle; 3. checkboxes are on-brand ---
    const { page, errors } = await openLocale(browser, baseUrl, "ru", { width: 1100, height: 900 });
    const accent = await page.evaluate(() => {
      const cb = document.querySelector('#task-form input[type="checkbox"]');
      if (!cb) return { missing: true };
      const probe = document.createElement("div");
      probe.style.color = "var(--accent)";
      document.body.appendChild(probe);
      const want = getComputedStyle(probe).color;
      probe.remove();
      return { got: getComputedStyle(cb).accentColor, want };
    });
    if (accent.missing) failures.push("no checkbox in the new-task form to measure");
    else if (accent.got !== accent.want) failures.push(`checkbox accent-color is ${accent.got}, expected the brand accent ${accent.want}`);

    await openFromHeaderMenu(page, "#speaker-registry-btn");
    if (!(await dialogOpen(page, "speaker-registry-dialog"))) {
      failures.push("voice registry did not open");
    } else {
      await page.waitForSelector("#speaker-registry-dialog .avatar", { state: "visible" });
      const avatars = await page.$$eval("#speaker-registry-dialog .avatar", (els) =>
        els.map((el) => {
          const cs = getComputedStyle(el);
          const r = el.getBoundingClientRect();
          return { text: el.textContent, w: Math.round(r.width), h: Math.round(r.height), radius: cs.borderRadius, bg: cs.backgroundColor };
        })
      );
      for (const a of avatars) {
        if (a.w < 20 || a.w !== a.h || a.radius !== "50%" || a.bg === "rgba(0, 0, 0, 0)") {
          failures.push(`avatar ${JSON.stringify(a.text)} is not a filled circle: ${JSON.stringify(a)}`);
        }
      }
      const texts = avatars.map((a) => a.text);
      if (JSON.stringify(texts) !== JSON.stringify(["ПП", "И"])) {
        failures.push(`initials are ${JSON.stringify(texts)}, expected ["ПП","И"] (a parenthetical's bracket is not an initial)`);
      }
    }
    failures.push(...errors);
    await page.close();
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
