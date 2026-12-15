// vts-lib2, vts-6ybt: Processing and Library as two views of the main screen.
//
// Processing holds JOBS still running; the Library holds recordings, what
// those jobs produced. A recording is a two-line row that opens the
// recording page, where its content and actions live — so the row carries
// nothing job-shaped and no menu. Content search stays in the Library and
// links into the page by recording.
import { startStubServer, launch, openPage, isVisible } from "../harness.mjs";

export const name = "main-tabs-library";

const TASK_ID = "55555555-5555-5555-5555-555555555555";
const REC_ID = "66666666-6666-6666-6666-666666666666";

const TASK = {
  id: TASK_ID, source_url: "https://example.com/v", source_title: "A running job",
  status: "running", awaiting_step: null, queue: null, queue_position: null,
  // A live job with speaker matches, so the Library row is checked beside a
  // task that has job-shaped state to leak.
  speaker_matches: { SPEAKER_00: { share: 0.6, seconds: 120, noise: false } },
  transcript_path: null, summary_path: null, media_path: null,
  options: { transcript: true, prompts: [], prompt_results: [] },
  steps: [], capabilities: {},
  created_at: "2026-08-30T10:00:00Z", updated_at: "2026-08-30T10:05:00Z",
  progress: {}, stats: {},
};

const RECORDINGS = {
  items: [
    {
      id: REC_ID, source_task_id: TASK_ID, title: "Team sync",
      title_is_custom: false, source_url: "file://sync.m4a",
      duration_sec: 3725, language: "ru", tags: [],
      has_transcript: true, has_redacted: true, has_summary: true, has_media: false,
      prompt_results: [{ source: "user", id: "u1", name: "Memo", status: "completed" }],
      recorded_at: "2026-08-20T10:00:00Z",
      created_at: "2026-08-20T10:00:00Z", updated_at: "2026-08-20T11:00:00Z",
    },
  ],
  total: 1,
};

const HITS = {
  query: "найм", threshold: 0.45,
  hits: [{
    chunk_id: "77777777-7777-7777-7777-777777777777",
    recording_id: REC_ID, source_task_id: TASK_ID, title: "Team sync",
    text: "про найм говорили в самом начале", start_sec: 754.0, end_sec: 800.0,
    speakers: ["SPEAKER_00"], score: 0.556,
  }],
};

export async function run() {
  const failures = [];
  const { server, baseUrl } = await startStubServer({
    "/api/tasks": [TASK],
    "/api/recordings": RECORDINGS,
    "/api/search": HITS,
    // Addressed by RECORDING, not by task — that is what keeps a citation
    // working after the job is deleted.
    [`/api/recordings/${REC_ID}/transcript`]: {
      recording_id: REC_ID, title: "Team sync", variant: "raw",
      content: "", around_sec: 754.0,
      entries: [
        { start_sec: 740.0, end_sec: 752.0, text: "до этого обсуждали план", speaker: "SPEAKER_00" },
        { start_sec: 754.0, end_sec: 800.0, text: "про найм говорили в самом начале", speaker: "SPEAKER_00" },
        { start_sec: 800.0, end_sec: 812.0, text: "и дальше про сроки", speaker: "SPEAKER_01" },
      ],
    },
  });
  const browser = await launch();
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    await page.waitForSelector("#main-tab-library", { timeout: 5000 });

    // 0. The tabs are named for what they hold.
    const labels = await page.$$eval(".main-tab", (els) => els.map((e) => e.textContent.trim()));
    if (JSON.stringify(labels) !== JSON.stringify(["Processing", "Library"])) {
      failures.push(`the main tabs read ${JSON.stringify(labels)}, expected ["Processing","Library"]`);
    }

    // 1. Processing is the default view, and the New Task panel lives in it.
    if (!(await isVisible(page, "#task-form"))) {
      failures.push("the New Task form is not visible in the default view");
    }
    if (await isVisible(page, "#library-list")) {
      failures.push("the library is visible before its tab was selected");
    }

    // 2. Switching hides the task view entirely, New Task panel included.
    await page.click("#main-tab-library");
    await page.waitForTimeout(400);
    if (await isVisible(page, "#task-form")) {
      failures.push("the New Task form is still shown in the Library view");
    }
    if (!(await isVisible(page, "#library-list"))) {
      failures.push("the library list did not appear");
    }

    // 2b. The search box must actually look like a search box. Every
    //     .filter-search rule is scoped to .task-filters, so reusing the markup
    //     under .library-filters left the icon with NO width or height — an
    //     unconstrained SVG fills its container, which rendered as a huge black
    //     circle over the list.
    const icon = await page.evaluate(() => {
      const el = document.querySelector("#view-library .filter-search > svg");
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { w: Math.round(r.width), h: Math.round(r.height) };
    });
    if (!icon) {
      failures.push("the library search box has no icon at all");
    } else if (icon.w > 24 || icon.h > 24 || icon.w < 8) {
      // It renders at 15x15, the same as the one in the Tasks filters. The
      // bound is tight on purpose: the bug was 1068x1068, but anything that
      // drifts far from the sibling icon is already wrong.
      failures.push(
        `the library search icon is ${icon.w}x${icon.h}px, expected about 15x15`
      );
    }
    // Reported: the filter row was one short text field with no date range.
    const filters = await page.evaluate(() => ({
      from: Boolean(document.querySelector("#library-from")),
      to: Boolean(document.querySelector("#library-to")),
      searchBtn: Boolean(document.querySelector("#library-search-btn")),
    }));
    if (!filters.from || !filters.to) {
      failures.push("the library has no date-range filter, unlike the task list");
    }
    if (!filters.searchBtn) {
      failures.push("no search button — nothing hints that Enter searches content");
    }

    const box = await page.evaluate(() => {
      const el = document.querySelector("#view-library .filter-search");
      const r = el.getBoundingClientRect();
      return { h: Math.round(r.height), display: getComputedStyle(el).display };
    });
    if (box.h > 80) {
      failures.push(`the library search box is ${box.h}px tall — it is not laid out`);
    }

    const listed = await page.waitForFunction(
      () => document.querySelectorAll("#library-list .task").length > 0,
      null, { timeout: 5000 },
    ).then(() => true, () => false);
    const cards = await page.$$eval("#library-list .task", (els) => els.length);
    if (!listed || cards !== 1) {
      failures.push(`expected 1 recording row, got ${cards}`);
      return failures;
    }

    // 3. A row, not a card: it opens the recording page and carries nothing
    //    that belongs to a job, nor a menu.
    const shape = await page.evaluate(() => {
      const row = document.querySelector("#library-list .task");
      return {
        row: row.classList.contains("list-row"),
        body: Boolean(row.querySelector(".task-body")),
        buttons: row.querySelectorAll("button").length,
        dot: Boolean(row.querySelector(".task-dot")),
        taskId: row.getAttribute("data-task-id"),
        href: row.querySelector(".list-row-link")?.getAttribute("href") || "",
        meta: row.querySelector(".list-row-meta")?.textContent || "",
      };
    });
    if (!shape.row || shape.body) failures.push(`the library shows a card, not a row (${JSON.stringify(shape)})`);
    if (shape.buttons) failures.push(`a library row holds ${shape.buttons} button(s); its actions live on the page`);
    if (shape.dot) failures.push("a library row shows a status dot, which belongs to a job");
    if (shape.taskId !== null) failures.push(`a library row answers to data-task-id=${shape.taskId}`);
    if (shape.href !== `/r/${REC_ID}?from=library`) {
      failures.push(`the row links to ${JSON.stringify(shape.href)}, expected /r/${REC_ID}?from=library`);
    }

    // 4. Line 2: what a library row is scanned by.
    if (!/1:02:05/.test(shape.meta)) {
      failures.push(`the library meta line is missing the duration: ${JSON.stringify(shape.meta)}`);
    }

    // 6. Content search: Enter runs it, and a hit offers a deep link.
    await page.click("#library-q");
    await page.type("#library-q", "найм");
    await page.keyboard.press("Enter");
    // A miss is reported below ("did not run a content search").
    await page.waitForFunction(
      () => document.querySelectorAll("#library-hits-list .library-hit").length > 0,
      null, { timeout: 5000 },
    ).then(() => true, () => false);
    const hit = await page.evaluate(() => {
      const el = document.querySelector("#library-hits-list .library-hit");
      if (!el) return null;
      return {
        text: el.querySelector(".library-hit-text")?.textContent || "",
        // A citation must not depend on the TASK: a task-addressed link dies
        // once the task is deleted, and a library result is about the recording.
        playerLink: Boolean(el.querySelector(".library-hit-link")),
        playerHref: el.querySelector(".library-hit-link")?.getAttribute("href") || "",
        hasExpand: Boolean(el.querySelector(".library-hit-expand")),
        // Two ways to follow one hit, so they read as a pair of equals.
        bothAreIcons: Boolean(el.querySelector(".library-hit-actions .icon-btn.library-hit-expand"))
          && Boolean(el.querySelector(".library-hit-actions a.icon-btn")),
        // Following a citation must not throw away the search that found it.
        opensInNewTab: el.querySelector(".library-hit-link")?.getAttribute("target") === "_blank",
        tooltips: Boolean(el.querySelector(".library-hit-expand")?.getAttribute("title"))
          && Boolean(el.querySelector(".library-hit-link")?.getAttribute("title")),
      };
    });
    if (!hit) {
      failures.push("pressing Enter did not run a content search");
    } else {
      if (!hit.text.includes("найм")) failures.push("the hit does not show the passage");
      // Both ways to follow a hit, because they serve different needs: the
      // player is for a person to watch, the expander is for reading the
      // passage — and only the second survives the task's deletion.
      if (!hit.playerLink) {
        failures.push("no player link on a hit whose task is alive");
      } else if (hit.playerHref !== `/r/${REC_ID}?t=754&from=library`) {
        // By recording even while the task is alive (vts-lzad): the link
        // must not change meaning, or die, when the task is deleted.
        failures.push(`the player link is ${JSON.stringify(hit.playerHref)}, expected /r/${REC_ID}?t=754&from=library`);
      }
      if (!hit.hasExpand) failures.push("no way to see the passage in its transcript");
      if (!hit.bothAreIcons) {
        failures.push("the two hit actions are not a matching pair of icon buttons");
      }
      if (!hit.opensInNewTab) {
        failures.push("the player link replaces the page, losing the search behind it");
      }
      if (!hit.tooltips) failures.push("an icon button with no tooltip says nothing");
    }

    // 7. Expanding reads the passage from the RECORDING, and marks the quoted
    //    line inside its context.
    await page.click("#library-hits-list .library-hit-expand");
    await page.waitForFunction(
      () => document.querySelectorAll("#library-hits-list .library-context-line").length > 0,
      null, { timeout: 5000 },
    ).then(() => true, () => false); // a miss is reported below
    const context = await page.evaluate(() => {
      const lines = [...document.querySelectorAll("#library-hits-list .library-context-line")];
      return {
        count: lines.length,
        marked: lines.filter((l) => l.classList.contains("is-hit")).length,
        text: lines.map((l) => l.textContent).join(" | "),
      };
    });
    if (!context.count) {
      failures.push("expanding a hit showed no transcript context");
    } else {
      if (!context.marked) {
        failures.push("the quoted line is not marked inside its context");
      }
      if (!context.text.includes("найм")) {
        failures.push(`the context does not contain the quoted passage: ${context.text}`);
      }
    }

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
