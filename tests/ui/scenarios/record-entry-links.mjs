// Every way into a recording opens the recording page (vts-0ze3, spec "Entry
// points" and "Tabs, not history"):
//
//  1. The task card's title and its menu entry, the task's About title, a
//     library card's title and a library search hit all link to /r/{id}, in a
//     new tab.
//  2. With or without media: a task still running (no media yet) and a library
//     recording with neither media nor a transcript link there too. The page
//     serves finished and still-processing recordings alike (spec, decision 2).
//  3. Those links keep window.opener (rel="opener", never noopener or
//     noreferrer), so "Close tab" on the page can hand focus back to the list.
//  4. Links from the library say so (from=library), so the page's way back
//     names the Library; links from the task list say nothing.
//  5. Clicking the task title really opens a tab whose window.opener is set.
//
// A library card has no "Open recording" menu entry by design (styles.css
// hides .task-player-btn on recording cards); its title is the way in.
import { startStubServer, launch, openPage, openTaskAbout } from "../harness.mjs";

export const name = "record-entry-links";

const TASK_ID = "1e1e1e1e-0000-4000-8000-000000000001";
const RUNNING_ID = "1e1e1e1e-0000-4000-8000-000000000002";
const REC_ID = "1e1e1e1e-0000-4000-8000-0000000000aa";
const BARE_REC_ID = "1e1e1e1e-0000-4000-8000-0000000000ab";

const TASK = {
  id: TASK_ID, source_url: "https://example.com/watch?v=abc", source_title: "Weekly sync",
  status: "completed", awaiting_step: null, queue: null, queue_position: null,
  media_path: "/artifacts/1/media/video.mkv", transcript_path: "/x/t.txt",
  options: { transcript: true, prompts: [], prompt_results: [] },
  steps: [], capabilities: {},
  created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:05:00Z",
  progress: {}, stats: {},
};

// Still downloading: no media and no transcript yet.
const RUNNING = {
  ...TASK, id: RUNNING_ID, source_url: "https://example.com/watch?v=live", source_title: "Live talk",
  status: "running", media_path: null, transcript_path: null,
  created_at: "2026-11-30T10:00:00Z", updated_at: "2026-11-30T10:05:00Z",
};

function recording(id, title, overrides) {
  return {
    id, source_task_id: null, title, title_is_custom: false,
    source_url: `file://${id}.m4a`, duration_sec: 900, language: "en", tags: [],
    has_transcript: true, has_redacted: false, has_summary: false, has_media: false,
    prompt_results: [], state: "complete",
    recorded_at: "2026-11-01T09:00:00Z", listed_at: "2026-11-01T09:00:00Z",
    created_at: "2026-11-01T09:00:00Z", updated_at: "2026-11-01T09:30:00Z",
    ...overrides,
  };
}

const RECORDINGS = {
  items: [
    recording(REC_ID, "Archived interview", {}),
    // Neither media nor a transcript: nothing to play or read yet, and still
    // a page of its own.
    recording(BARE_REC_ID, "Empty recording", { has_transcript: false, state: "incomplete" }),
  ],
  total: 2,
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
    hidden: el.classList.contains("hidden"),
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

// Wait for a condition; false (and the caller says why) when it never holds.
async function waitFor(page, fn, arg, ms = 5000) {
  return page.waitForFunction(fn, arg, { timeout: ms }).then(() => true, () => false);
}

// The link shapes of one card, by its data-task-id.
async function cardLinks(page, view, id) {
  return page.evaluate(([view, id, shape]) => {
    const fn = new Function(`return (${shape})`)();
    const card = document.querySelector(`${view} .task[data-task-id="${id}"]`);
    return card && {
      title: fn(card.querySelector(".task-link")),
      menu: fn(card.querySelector(".task-player-btn")),
      menuLabel: card.querySelector(".task-player-btn span")?.textContent.trim(),
    };
  }, [view, id, linkShape.toString()]);
}

export async function run() {
  const failures = [];
  const { server, baseUrl } = await startStubServer({
    "/api/tasks": [TASK, RUNNING],
    [`/api/tasks/${TASK_ID}`]: TASK,
    [`/api/tasks/${RUNNING_ID}`]: RUNNING,
    "/api/recordings": RECORDINGS,
    "/api/search": HITS,
  });
  const browser = await launch();
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    if (!(await waitFor(page, (n) => document.querySelectorAll("#view-tasks .task").length === n, 2))) {
      failures.push("the task list never showed its 2 cards");
      return failures;
    }

    // ---- 1. Tasks view: title and menu entry, with media and without ----
    for (const [label, id] of [["finished task", TASK_ID], ["running task without media", RUNNING_ID]]) {
      const card = await cardLinks(page, "#view-tasks", id);
      if (!card) {
        failures.push(`${label}: no card`);
        continue;
      }
      checkLink(failures, `${label}: title`, card.title, `/r/${id}`);
      checkLink(failures, `${label}: menu entry`, card.menu, `/r/${id}`);
      if (card.menu?.hidden) failures.push(`${label}: the menu entry is hidden`);
      if (card.menuLabel !== "Open recording") {
        failures.push(`${label}: menu entry reads ${JSON.stringify(card.menuLabel)}, expected "Open recording"`);
      }
    }

    // ---- 2. The About dialog's title, with media and without ----
    for (const [label, id] of [["finished task", TASK_ID], ["running task without media", RUNNING_ID]]) {
      await openTaskAbout(page, `#view-tasks .task[data-task-id="${id}"]`);
      if (!(await waitFor(page, () => document.getElementById("task-about-dialog")?.open, null))) {
        failures.push(`${label}: the About dialog did not open`);
        continue;
      }
      const about = await page.evaluate((shape) => {
        const fn = new Function(`return (${shape})`)();
        return fn(document.querySelector("#task-about-dialog .about-source-title"));
      }, linkShape.toString());
      checkLink(failures, `${label}: About title`, about, `/r/${id}`);
      await page.keyboard.press("Escape");
      await waitFor(page, () => !document.getElementById("task-about-dialog")?.open, null);
    }

    // ---- 3. Clicking the title opens a tab that keeps its opener ----
    const popupPromise = page.waitForEvent("popup", { timeout: 5000 });
    await page.click(`#view-tasks .task[data-task-id="${TASK_ID}"] .task-link`, { timeout: 3000 });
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

    // ---- 4. Library: card titles (with and without a transcript), a hit ----
    await page.click("#main-tab-library");
    if (!(await waitFor(page, (n) => document.querySelectorAll("#view-library .task").length === n, 2))) {
      failures.push("the library never showed its 2 cards");
    } else {
      for (const [label, id] of [["library card", REC_ID], ["library card without media or transcript", BARE_REC_ID]]) {
        const title = await page.evaluate(([title, shape]) => {
          const fn = new Function(`return (${shape})`)();
          const card = [...document.querySelectorAll("#view-library .task")]
            .find((c) => c.querySelector(".task-link-text")?.textContent.trim() === title);
          return card ? fn(card.querySelector(".task-link")) : null;
        }, [label === "library card" ? "Archived interview" : "Empty recording", linkShape.toString()]);
        checkLink(failures, `${label}: title`, title, `/r/${id}?from=library`);
      }
    }

    await page.click("#library-q");
    await page.type("#library-q", "decision");
    await page.keyboard.press("Enter");
    if (!(await waitFor(page, () => !!document.querySelector("#library-hits-list .library-hit-link"), null))) {
      failures.push("the search showed no hit link");
    } else {
      const hit = await page.evaluate((shape) => {
        const fn = new Function(`return (${shape})`)();
        const el = document.querySelector("#library-hits-list .library-hit-link");
        return { ...fn(el), title: el.getAttribute("title") };
      }, linkShape.toString());
      // The hit's own start (120.4), not the second before it: the page
      // marks the last sentence starting at or before ?t= (vts-f7cz).
      checkLink(failures, "search hit", hit, `/r/${REC_ID}?t=120.4&from=library`);
      if (hit.title !== "Open recording") failures.push(`search hit label ${JSON.stringify(hit.title)}, expected "Open recording"`);
    }

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
