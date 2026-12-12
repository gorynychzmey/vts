// Verifies the About-task dialog: hidden (and display:none) on boot — anti-flicker
// regression; opens from the stats chip; shows run parameters (language, yes/no
// boolean ICONS, prompt names); a clickable title link; the results section with
// per-prompt finalize timings for a completed task; closes via the X button.
// Also verifies a RUNNING task with no prompt_results resolves the user prompt
// NAME from /api/prompts (not its GUID).
import { startStubServer, launch, openPage, isVisible, clickReal, dialogOpen, openTaskAbout } from "../harness.mjs";

export const name = "task-about-dialog";

const TASK = {
  id: "44444444-4444-4444-4444-444444444444",
  source_url: "http://x/v", source_title: "About me",
  media_path: "/artifacts/44/media/video.mkv",
  status: "completed", summary_path: "/x/summary/final.md", transcript_path: "/x/t.txt",
  options: {
    language: "russian", audio_only: false, transcript: true,
    prompts: [{ source: "system", id: "summary" }, { source: "user", id: "u1" }],
    prompt_results: [
      { source: "system", id: "summary", name: "Summary", path: "/x/final.md", status: "completed" },
      { source: "user", id: "u1", name: "My memo", path: "/x/results/user__u1.md", status: "completed" },
    ],
  },
  steps: [
    { name: "summarize_final", status: "completed", started_at: "2026-06-28T10:01:00Z", finished_at: "2026-06-28T10:02:00Z" },
    { name: "finalize:user:u1", status: "completed", started_at: "2026-06-28T10:02:00Z", finished_at: "2026-06-28T10:03:30Z" },
  ],
  created_at: "2026-06-28T10:00:00Z", updated_at: "2026-06-28T10:03:30Z",
  progress: { transcribe: { current: 1, total: 1 }, summary: { current: 2, total: 2 } },
  stats: { processing_seconds: 210, transcript_chars: 1000, redacted_chars: 800, summary_chars: 300,
           media_seconds: 600, media_bytes: 1048576 },
};

// A still-running task: has the user prompt ref but NO prompt_results yet. The
// dialog must resolve the user name from /api/prompts, not show the GUID.
const RUNNING_TASK = {
  id: "55555555-5555-5555-5555-555555555555",
  source_url: "http://x/r", source_title: "Running one",
  status: "running",
  options: {
    language: null, audio_only: true, transcript: true,
    prompts: [{ source: "system", id: "summary" }, { source: "user", id: "u1" }],
  },
  steps: [{ name: "download", status: "completed", started_at: "2026-06-28T10:00:00Z", finished_at: "2026-06-28T10:00:30Z" }],
  created_at: "2026-06-28T10:00:00Z", updated_at: "2026-06-28T10:00:30Z",
  progress: { transcribe: { current: 0, total: 1 }, summary: { current: 0, total: 2 } },
  stats: { media_seconds: 600, media_bytes: 1048576 },
};

const PROMPTS = [{ source: "user", id: "u1", name: "My memo", editable: true }];

export async function run() {
  const { server, baseUrl } = await startStubServer({
    "/api/tasks": [TASK, RUNNING_TASK],
    "/api/prompts": PROMPTS,
  });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors } = await openPage(browser, baseUrl);

    // ANTI-FLICKER: closed dialog must be display:none right after boot.
    const closedDisplay = await page.evaluate(() => {
      const d = document.getElementById("task-about-dialog");
      return d ? getComputedStyle(d).display : "MISSING";
    });
    if (closedDisplay !== "none") {
      failures.push(`closed About-dialog display is ${JSON.stringify(closedDisplay)}, expected "none"`);
    }
    if (await isVisible(page, "#task-about-dialog")) {
      failures.push("closed About-dialog is visible on boot");
    }

    // The meta line under each title carries duration/size as plain text. It was
    // a clickable "stats" pill until redesign v2 removed the pill to make the
    // card compact; About now opens from the kebab menu instead.
    const statsCount = await page.evaluate(
      () => document.querySelectorAll(".task .task-stats:not(.hidden)").length
    );
    if (statsCount < 2) {
      failures.push(`expected 2 task stats lines, got ${statsCount}`);
      return failures;
    }
    // Step label for the completed task: the last step is finalize:user:u1.
    // It must render the resolved prompt name, NOT the raw "finalize:user:<uuid>".
    const stepLabel = await page.evaluate(() =>
      document.querySelector(".task:nth-of-type(1) .step-label")?.textContent || ""
    );
    if (stepLabel.includes("finalize:user:")) {
      failures.push(`step label shows raw finalize name: ${JSON.stringify(stepLabel)}`);
    }
    if (!stepLabel.includes("My memo")) {
      failures.push(`step label missing resolved prompt name: ${JSON.stringify(stepLabel)}`);
    }

    // The stats sit on the SAME line as the source url, which is the whole point
    // of dropping the pill — the card is one line shorter for it.
    const sameLine = await page.evaluate(() => {
      const stats = document.querySelector(".task .task-stats:not(.hidden)");
      const src = stats?.closest(".task-meta-row")?.querySelector(".task-source");
      if (!stats || !src || src.classList.contains("hidden")) return null;
      return Math.abs(stats.getBoundingClientRect().top - src.getBoundingClientRect().top) < 6;
    });
    if (sameLine === false) failures.push("task stats are not on the same line as the source url");

    // --- Completed task (first card) ---
    await openTaskAbout(page, ".task:nth-of-type(1)");
    if (!(await dialogOpen(page, "task-about-dialog"))) {
      failures.push("About-dialog did not open from the kebab menu");
      return failures;
    }

    const info = await page.evaluate(() => {
      const q = (s) => document.querySelector(s)?.textContent || "";
      const titleEl = document.querySelector(".about-source-title");
      const audioEl = document.querySelector(".about-audio-only");
      const transEl = document.querySelector(".about-transcript");
      return {
        language: q(".about-language"),
        prompts: q(".about-prompts"),
        // The label lives in an inner span now (the anchor also holds the
        // player glyph, so textContent on it would delete that glyph).
        titleText: (titleEl?.querySelector(".task-link-text") || titleEl)?.textContent?.trim() || "",
        titleHref: titleEl?.getAttribute("href") || "",
        titleTag: titleEl?.tagName || "",
        playerBtnHidden: !!document.querySelector(".about-player-btn")?.classList.contains("hidden"),
        // The glyph is an <svg> inside the title link now, so the player href
        // is the LINK's — the glyph only marks it as playable.
        playerGlyphInLink: !!titleEl?.contains(document.querySelector(".about-player-btn")),
        sourceUrlHref: document.querySelector(".about-source-url")?.getAttribute("href") || "",
        sourceUrlText: document.querySelector(".about-source-url")?.textContent || "",
        audioIsBool: audioEl?.classList.contains("about-bool") && audioEl.classList.contains("is-no"),
        audioHasSvg: !!audioEl?.querySelector("svg"),
        audioAria: audioEl?.getAttribute("aria-label") || "",
        transIsYes: transEl?.classList.contains("about-bool") && transEl.classList.contains("is-yes"),
        transHasSvg: !!transEl?.querySelector("svg"),
        resultsHidden: document.querySelector(".about-results-section")?.classList.contains("hidden"),
        timingRows: [...document.querySelectorAll(".about-prompt-timings tr")].map(
          (tr) => [...tr.children].map((td) => td.textContent)
        ),
        // Left edge of each result value cell — must be identical (shared grid
        // column) so a long label like "Processed transcript" doesn't shift its
        // value out of alignment with the others.
        resultValueXs: [...document.querySelectorAll(".about-results-section .about-value")].map(
          (v) => Math.round(v.getBoundingClientRect().left)
        ),
      };
    });
    if (info.language !== "russian") failures.push(`language wrong: ${JSON.stringify(info.language)}`);
    if (!info.prompts.includes("My memo")) failures.push(`prompts missing user name: ${JSON.stringify(info.prompts)}`);
    // Title link: <a> to the recording page when media is available (vts-at8,
    // vts-0ze3), not the source URL. The original URL is the separate .about-source-url link.
    if (info.titleTag !== "A") failures.push(`title is not an <a> link (got ${info.titleTag})`);
    if (info.titleText !== "About me") failures.push(`title text wrong: ${JSON.stringify(info.titleText)}`);
    if (!/^\/r\/[^/?]+$/.test(info.titleHref)) failures.push(`title href not the recording page: ${JSON.stringify(info.titleHref)}`);
    // Player glyph in the About dialog, mirroring the card (vts-u6w #1): the
    // title itself carries the /r/ href (asserted above) and the glyph
    // sits inside it as the affordance.
    if (info.playerBtnHidden) failures.push("About player glyph hidden (media is present)");
    if (!info.playerGlyphInLink) failures.push("About player glyph should sit inside the title link, as on the card");
    // Original URL as a real clickable link under the title.
    if (info.sourceUrlHref !== "http://x/v") failures.push(`source-url href wrong: ${JSON.stringify(info.sourceUrlHref)}`);
    if (info.sourceUrlText !== "http://x/v") failures.push(`source-url text wrong: ${JSON.stringify(info.sourceUrlText)}`);
    // Boolean icons: audio_only=false -> is-no + svg + aria; transcript=true -> is-yes + svg.
    if (!info.audioIsBool) failures.push("audio_only not rendered as is-no boolean icon");
    if (!info.audioHasSvg) failures.push("audio_only boolean has no svg icon");
    if (!info.audioAria) failures.push("audio_only boolean missing aria-label");
    if (!info.transIsYes) failures.push("transcript not rendered as is-yes boolean icon");
    if (!info.transHasSvg) failures.push("transcript boolean has no svg icon");
    if (info.resultsHidden) failures.push("results section hidden for a completed task");
    if (info.resultValueXs.length >= 2 && !info.resultValueXs.every((x) => Math.abs(x - info.resultValueXs[0]) <= 1)) {
      failures.push(`result value cells not column-aligned: ${JSON.stringify(info.resultValueXs)}`);
    }
    if (info.timingRows.length !== 2) {
      failures.push(`expected 2 timing rows, got ${info.timingRows.length}: ${JSON.stringify(info.timingRows)}`);
    } else {
      const userRow = info.timingRows.find((r) => r[0] === "My memo");
      if (!userRow) failures.push(`no timing row for "My memo": ${JSON.stringify(info.timingRows)}`);
      else if (userRow[1] !== "01:30") failures.push(`user timing wrong: ${JSON.stringify(userRow)}`);
    }

    await clickReal(page, "#task-about-close-btn");
    await page.waitForTimeout(150);
    if (await dialogOpen(page, "task-about-dialog")) failures.push("About-dialog did not close via X");

    // --- Running task (second card): name resolved from /api/prompts, not GUID ---
    await openTaskAbout(page, ".task:nth-of-type(2)");
    const running = await page.evaluate(() => {
      const q = (s) => document.querySelector(s)?.textContent || "";
      return {
        prompts: q(".about-prompts"),
        resultsHidden: document.querySelector(".about-results-section")?.classList.contains("hidden"),
        audioIsYes: document.querySelector(".about-audio-only")?.classList.contains("is-yes"),
      };
    });
    if (running.prompts.includes("u1")) failures.push(`running task shows prompt GUID instead of name: ${JSON.stringify(running.prompts)}`);
    if (!running.prompts.includes("My memo")) failures.push(`running task missing resolved user name: ${JSON.stringify(running.prompts)}`);
    if (!running.resultsHidden) failures.push("results section shown for a running (non-completed) task");
    if (!running.audioIsYes) failures.push("running task audio_only=true not rendered as is-yes");

    await clickReal(page, "#task-about-close-btn");
    await page.waitForTimeout(150);

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
