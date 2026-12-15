// A recording whose task has been deleted, as a row in the Library (vts-0bey,
// vts-6ybt).
//
// The row must not carry the job's identity: `data-task-id` on a library row
// is what made the task list render empty once (7497036) — the row answered
// lookups meant for a task. And it no longer says "task deleted": the row
// offers no task actions, a recording with runs is not detached, and the
// spec forbids the note. Archive and delete moved to the recording page,
// which the row opens like any other. The attached recording is checked
// beside it: the two rows must look alike, differing only in
// data-source-task-id.
//
// `library-hit-orphan` covers the same state reached through SEARCH.
import { startStubServer, launch, openPage } from "../harness.mjs";

export const name = "library-detached-recording";

const ATTACHED_ID = "bbbbbbbb-0000-0000-0000-000000000001";
const DETACHED_ID = "bbbbbbbb-0000-0000-0000-000000000002";
const SOURCE_TASK_ID = "cccccccc-0000-0000-0000-000000000001";

function recording(id, sourceTaskId, title) {
  return {
    id,
    source_task_id: sourceTaskId,
    title,
    title_is_custom: false,
    source_url: "file://" + title + ".m4a",
    duration_sec: 630,
    language: "ru",
    tags: [],
    has_transcript: true,
    has_redacted: false,
    has_summary: true,
    has_media: false,
    prompt_results: [],
    state: "complete",
    seen_at: "2026-08-20T12:00:00Z",
    speaker_names: [],
    recorded_at: "2026-08-20T10:00:00Z",
    created_at: "2026-08-20T10:00:00Z",
    updated_at: "2026-08-20T11:00:00Z",
  };
}

export async function run() {
  const failures = [];
  const { server, baseUrl } = await startStubServer({
    "/api/status-config": { status_flags: {}, tasks_page_size: 20 },
    "/api/recordings": {
      items: [
        recording(ATTACHED_ID, SOURCE_TASK_ID, "Attached"),
        recording(DETACHED_ID, null, "Detached"),
      ],
      total: 2,
    },
  });
  const browser = await launch();
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    await page.waitForSelector("#main-tab-library", { timeout: 8000 });
    await page.click("#main-tab-library");
    await page.waitForSelector(`#library-list [data-recording-id="${DETACHED_ID}"]`, {
      timeout: 8000,
    });

    const rows = await page.evaluate((ids) => {
      const read = (id) => {
        const el = document.querySelector(`#library-list [data-recording-id="${id}"]`);
        if (!el) return { present: false };
        return {
          present: true,
          taskIdAttr: el.getAttribute("data-task-id"),
          sourceTaskIdAttr: el.getAttribute("data-source-task-id"),
          buttons: el.querySelectorAll("button").length,
          href: el.querySelector(".list-row-link")?.getAttribute("href") || "",
          meta: (el.querySelector(".list-row-meta")?.textContent || "").trim(),
          text: el.textContent,
        };
      };
      return { attached: read(ids[0]), detached: read(ids[1]) };
    }, [ATTACHED_ID, DETACHED_ID]);

    for (const [which, row] of Object.entries(rows)) {
      if (!row.present) {
        failures.push(`${which}: the row did not render — nothing below proves anything`);
        continue;
      }
      if (row.taskIdAttr !== null) {
        failures.push(`${which}: the row carries data-task-id=${row.taskIdAttr} — task-list lookups will find it`);
      }
      if (row.buttons) failures.push(`${which}: the row holds ${row.buttons} button(s); its actions are on the page`);
      const id = which === "attached" ? ATTACHED_ID : DETACHED_ID;
      if (row.href !== `/r/${id}?from=library`) {
        failures.push(`${which}: the row links to ${JSON.stringify(row.href)}, expected /r/${id}?from=library`);
      }
      if (/task deleted/i.test(row.text)) failures.push(`${which}: the row says "task deleted"`);
      // Setup guard: line 2 is where the note used to be; empty, the check
      // above proves nothing.
      if (!row.meta) failures.push(`${which}: line 2 is empty — the note check proves nothing`);
    }
    if (rows.detached.present && rows.detached.sourceTaskIdAttr !== null) {
      failures.push(`detached: data-source-task-id=${rows.detached.sourceTaskIdAttr} on a recording whose task is gone`);
    }
    if (rows.attached.present && rows.attached.sourceTaskIdAttr !== SOURCE_TASK_ID) {
      failures.push(`attached: data-source-task-id is ${rows.attached.sourceTaskIdAttr}, expected the source task`);
    }
    if (rows.attached.present && rows.detached.present && rows.attached.meta !== rows.detached.meta) {
      failures.push(`the two rows' line 2 differ (${JSON.stringify(rows.attached.meta)} vs ${JSON.stringify(rows.detached.meta)}) — the detached one is marked somehow`);
    }

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
