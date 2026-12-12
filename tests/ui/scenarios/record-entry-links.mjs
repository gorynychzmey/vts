// Every way into a recording opens the recording page (vts-0ze3, spec "Entry
// points" and "Tabs, not history"):
//
//  1. The task card's title and its menu entry, the task's About title, a
//     library card's title and a library search hit all link to /r/{id}, in a
//     new tab.
//  2. Those links keep window.opener (rel="opener", never noopener or
//     noreferrer), so "Close tab" on the page can hand focus back to the list.
//  3. Links from the library say so (from=library), so the page's way back
//     names the Library; links from the task list say nothing.
//  4. Clicking the task title really opens a tab whose window.opener is set.
import { startStubServer, launch, openPage, openTaskAbout } from "../harness.mjs";

export const name = "record-entry-links";

const TASK_ID = "1e1e1e1e-0000-4000-8000-000000000001";
const REC_ID = "1e1e1e1e-0000-4000-8000-0000000000aa";

const TASK = {
  id: TASK_ID, source_url: "https://example.com/watch?v=abc", source_title: "Weekly sync",
  status: "completed", awaiting_step: null, queue: null, queue_position: null,
  media_path: "/artifacts/1/media/video.mkv", transcript_path: "/x/t.txt",
  options: { transcript: true, prompts: [], prompt_results: [] },
  steps: [], capabilities: {},
  created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:05:00Z",
  progress: {}, stats: {},
};

const RECORDINGS = {
  items: [{
    id: REC_ID, source_task_id: null, title: "Archived interview",
    title_is_custom: false, source_url: "file://interview.m4a",
    duration_sec: 900, language: "en", tags: [],
    has_transcript: true, has_redacted: false, has_summary: false, has_media: false,
    prompt_results: [], state: "complete",
    recorded_at: "2026-11-01T09:00:00Z", listed_at: "2026-11-01T09:00:00Z",
    created_at: "2026-11-01T09:00:00Z", updated_at: "2026-11-01T09:30:00Z",
  }],
  total: 1,
};

const HITS = {
  query: "decision", threshold: 0.45,
  hits: [{
    chunk_id: "1e1e1e1e-0000-4000-8000-0000000000bb",
    recording_id: REC_ID, source_task_id: null, title: "Archived interview",
    text: "that is when we made the decision", start_sec: 120.4, end_sec: 150.0,
    speakers: [], score: 0.61,
  }],
};

// What a link to the recording page must look like, read off the element.
function linkShape(el) {
  if (!el) return null;
  return {
    href: el.getAttribute("href"),
    target: el.getAttribute("target"),
    rel: el.getAttribute("rel"),
  };
}

function checkLink(failures, label, got, href) {
  if (!got) {
    failures.push(`${label}: no link at all`);
    return;
  }
  if (got.href !== href) failures.push(`${label}: href ${JSON.stringify(got.href)}, expected ${JSON.stringify(href)}`);
  if (got.target !== "_blank") failures.push(`${label}: target ${JSON.stringify(got.target)}, expected "_blank"`);
  const rel = String(got.rel || "").split(/\s+/);
  if (!rel.includes("opener") || rel.includes("noopener") || rel.includes("noreferrer")) {
    failures.push(`${label}: rel ${JSON.stringify(got.rel)} must contain "opener" and neither "noopener" nor "noreferrer"`);
  }
}

export async function run() {
  const failures = [];
  const { server, baseUrl } = await startStubServer({
    "/api/tasks": [TASK],
    [`/api/tasks/${TASK_ID}`]: TASK,
    "/api/recordings": RECORDINGS,
    "/api/search": HITS,
  });
  const browser = await launch();
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    await page.waitForSelector(".task .task-link[href]", { timeout: 5000 }).catch(() => {});

    // ---- 1. Tasks view: the card title and its menu entry ----
    const card = await page.evaluate((shape) => {
      const fn = new Function(`return (${shape})`)();
      const task = document.querySelector("#view-tasks .task");
      return {
        title: fn(task?.querySelector(".task-link")),
        menu: fn(task?.querySelector(".task-player-btn")),
        menuLabel: task?.querySelector(".task-player-btn span")?.textContent.trim(),
      };
    }, linkShape.toString());
    checkLink(failures, "task card title", card.title, `/r/${TASK_ID}`);
    checkLink(failures, "task card menu entry", card.menu, `/r/${TASK_ID}`);
    if (card.menuLabel !== "Open recording") {
      failures.push(`task card menu entry reads ${JSON.stringify(card.menuLabel)}, expected "Open recording"`);
    }

    // ---- 2. The task's About dialog: its title ----
    await openTaskAbout(page, "#view-tasks .task");
    const about = await page.evaluate((shape) => {
      const fn = new Function(`return (${shape})`)();
      return fn(document.querySelector("#task-about-dialog .about-source-title"));
    }, linkShape.toString());
    checkLink(failures, "About title", about, `/r/${TASK_ID}`);
    await page.keyboard.press("Escape");

    // ---- 3. Clicking the title opens a tab that keeps its opener ----
    const popupPromise = page.waitForEvent("popup", { timeout: 5000 });
    await page.click("#view-tasks .task .task-link", { timeout: 3000 });
    const popup = await popupPromise.catch(() => null);
    if (!popup) {
      failures.push("clicking the task title opened no tab");
    } else {
      await popup.waitForLoadState("domcontentloaded").catch(() => {});
      const opened = await popup.evaluate(() => ({ path: location.pathname, opener: window.opener !== null }));
      if (opened.path !== `/r/${TASK_ID}`) failures.push(`the tab opened ${JSON.stringify(opened.path)}, expected /r/${TASK_ID}`);
      if (!opened.opener) failures.push("the recording tab lost window.opener");
      await popup.close();
    }

    // ---- 4. Library: the card title and a search hit ----
    await page.click("#main-tab-library");
    await page.waitForSelector("#view-library .task .task-link[href]", { timeout: 5000 }).catch(() => {});
    const libCard = await page.evaluate((shape) => {
      const fn = new Function(`return (${shape})`)();
      return fn(document.querySelector("#view-library .task .task-link"));
    }, linkShape.toString());
    checkLink(failures, "library card title", libCard, `/r/${REC_ID}?from=library`);

    await page.click("#library-q");
    await page.type("#library-q", "decision");
    await page.keyboard.press("Enter");
    await page.waitForSelector("#library-hits-list .library-hit-link", { timeout: 5000 }).catch(() => {});
    const hit = await page.evaluate((shape) => {
      const fn = new Function(`return (${shape})`)();
      return fn(document.querySelector("#library-hits-list .library-hit-link"));
    }, linkShape.toString());
    checkLink(failures, "search hit", hit, `/r/${REC_ID}?t=120&from=library`);

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
