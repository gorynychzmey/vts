// vts-at8 / VOS-111: the task title opens the recording page (uploads AND link
// tasks); a non-http source_url (javascript:) must NOT become a clickable href
// (vts-dcc self-XSS guard). On the Processing list (vts-6ybt) the row's title
// is its only link; the ▶ menu entry and the original-URL line went with the
// card (the recording page shows the source).
//
// Since vts-0ze3 the title and the menu entry link to /r/{id} whether or not
// the media is still there: the recording page shows a recording without
// media too. The media-gone card used to assert the OPPOSITE (no href,
// .expired, ▶ hidden); that gate is gone on purpose, and the card now asserts
// the link stays, while its original link and the "media deleted" note
// (checked in card-and-form-compaction) still say the media is gone.
import { startStubServer, launch, openPage } from "../harness.mjs";

export const name = "task-player-link-affordance";

// Link task, media present -> name + ▶ icon -> /r/; source URL is a link.
const LINK_READY = {
  id: "10000000-0000-0000-0000-000000000001",
  source_url: "https://example.com/watch?v=abc",
  source_title: "", status: "completed",
  media_path: "/artifacts/1/media/video.mkv",
  transcript_path: "/x/t.txt",
  options: { transcript: true },
  steps: [], created_at: "2026-07-01T10:00:00Z", updated_at: "2026-07-01T10:00:00Z",
  progress: {}, stats: {},
};

// Link task, media gone -> name and ▶ still open the recording page; source link stays.
const LINK_EXPIRED = {
  id: "20000000-0000-0000-0000-000000000002",
  source_url: "https://example.com/watch?v=gone",
  source_title: "", status: "completed",
  media_path: null,
  transcript_path: "/x/t.txt",
  options: { transcript: true },
  steps: [], created_at: "2026-07-01T10:00:00Z", updated_at: "2026-07-01T10:00:00Z",
  progress: {}, stats: {},
};

// Malicious source_url: title/source must never get a javascript: href.
const LINK_XSS = {
  id: "30000000-0000-0000-0000-000000000003",
  source_url: "javascript:alert(document.cookie)",
  source_title: "", status: "completed",
  media_path: null,
  options: { transcript: true },
  steps: [], created_at: "2026-07-01T10:00:00Z", updated_at: "2026-07-01T10:00:00Z",
  progress: {}, stats: {},
};

// Upload with media: name -> player, ▶ visible, no original-url link (file://).
const UPLOAD_READY = {
  id: "40000000-0000-0000-0000-000000000004",
  source_url: "file://clip.mp3", source_title: "", status: "completed",
  media_path: "/artifacts/4/media/audio.original.mp3",
  transcript_path: "/x/t.txt",
  options: { transcript: true },
  steps: [], created_at: "2026-07-01T10:00:00Z", updated_at: "2026-07-01T10:00:00Z",
  progress: {}, stats: {},
};

export async function run() {
  const { server, baseUrl } = await startStubServer({
    "/api/tasks": [LINK_READY, LINK_EXPIRED, LINK_XSS, UPLOAD_READY],
  });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    await page.waitForTimeout(200);

    // A Processing row (vts-6ybt): the title is the only link, and it is
    // always our own recording page. The original URL is on that page, not on
    // the row, so a hostile source_url has no anchor to land in.
    const rows = await page.evaluate(() =>
      [...document.querySelectorAll("#task-list .task")].map((row) => ({
        id: row.dataset.taskId,
        linkHref: row.querySelector(".list-row-link")?.getAttribute("href") || "",
        linkTarget: row.querySelector(".list-row-link")?.getAttribute("target") || "",
        title: row.querySelector(".list-row-title")?.textContent || "",
        hrefs: [...row.querySelectorAll("[href]")].map((a) => a.getAttribute("href")),
      })),
    );

    if (rows.length !== 4) {
      failures.push(`expected 4 rows, got ${rows.length}`);
      return failures;
    }
    const byId = Object.fromEntries(rows.map((r) => [r.id, r]));
    for (const [label, task] of [["link-ready", LINK_READY], ["media-gone", LINK_EXPIRED], ["xss", LINK_XSS], ["upload", UPLOAD_READY]]) {
      const r = byId[task.id];
      if (!r) { failures.push(`${label}: no row`); continue; }
      // The recording page with or without media (vts-0ze3).
      if (r.linkHref !== `/r/${task.id}`) failures.push(`${label} title href is not the recording page: ${JSON.stringify(r.linkHref)}`);
      if (r.linkTarget !== "_blank") failures.push(`${label} title does not open a new tab: ${JSON.stringify(r.linkTarget)}`);
      if (JSON.stringify(r.hrefs) !== JSON.stringify([`/r/${task.id}`])) {
        failures.push(`${label} row carries links other than its recording page: ${JSON.stringify(r.hrefs)}`);
      }
    }
    // A non-http source_url is never a link (vts-dcc): shown as text at most.
    if (byId[LINK_XSS.id]?.hrefs.some((h) => /^javascript:/i.test(h))) failures.push("xss row has a javascript: href (vts-dcc)");
    // An upload is named by its file.
    if (byId[UPLOAD_READY.id]?.title !== "clip.mp3") failures.push(`upload row title is ${JSON.stringify(byId[UPLOAD_READY.id]?.title)}, expected "clip.mp3"`);

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
