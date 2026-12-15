// Every way into a recording opens the recording page (vts-0ze3, spec "Entry
// points" and "Tabs, not history"):
//
//  1. A library card's title and a library search hit link to /r/{id}, in a
//     new tab. (The Processing row's title link — the task card's title and
//     menu entry before it — is asserted in processing-rows.mjs, which also
//     clicks it and checks the tab keeps window.opener; the task About dialog's
//     title went with the dialog to the recording page, vts-6ybt.)
//  2. With or without media: a task still running (no media yet) and a library
//     recording with neither media nor a transcript link there too. The page
//     serves finished and still-processing recordings alike (spec, decision 2).
//  3. Those links keep window.opener (rel="opener", never noopener or
//     noreferrer), so "Close tab" on the page can hand focus back to the list.
//  4. Links from the library say so (from=library), so the page's way back
//     names the Library; links from the task list say nothing.
//
// A library card has no "Open recording" menu entry by design (styles.css
// hides .task-player-btn on recording cards); its title is the way in.
import { startStubServer, launch, openPage } from "../harness.mjs";

export const name = "record-entry-links";

const REC_ID = "1e1e1e1e-0000-4000-8000-0000000000aa";
const BARE_REC_ID = "1e1e1e1e-0000-4000-8000-0000000000ab";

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

export async function run() {
  const failures = [];
  const { server, baseUrl } = await startStubServer({
    "/api/recordings": RECORDINGS,
    "/api/search": HITS,
  });
  const browser = await launch();
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    // ---- Library: card titles (with and without a transcript), a hit ----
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
