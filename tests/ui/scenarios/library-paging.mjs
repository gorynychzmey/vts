// The library pages like the task list (vts-lib5).
//
// It used to fetch everything in one request with limit=200 — which silently
// truncated at the server's own 200-row cap and grew slower with every
// recording. Now it pages, and each view's sentinel speaks only for itself:
// a hidden list must not load pages nobody is looking at.
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { launch, openPage } from "../harness.mjs";

export const name = "library-paging";

const STATIC = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)), "../../../vts/static",
);
const TOTAL = 97;
const NEW_TOTAL = 60;

function recordings() {
  return Array.from({ length: TOTAL }, (_, i) => ({
    id: `aaaaaaaa-0000-0000-0000-${String(i).padStart(12, "0")}`,
    source_task_id: null, title: `Recording ${i}`, title_is_custom: false,
    source_url: `file://rec${i}.m4a`, duration_sec: 600, language: "ru", tags: [],
    has_transcript: true, has_redacted: false, has_summary: false,
    has_media: false, prompt_results: [],
    recorded_at: "2026-08-20T10:00:00Z",
    // One shared listed_at: the id is what orders them, so the cursor's
    // tie-break is what keeps pages from repeating or skipping rows.
    listed_at: "2026-08-20T10:00:00Z",
    created_at: "2026-08-20T10:00:00Z", updated_at: "2026-08-20T11:00:00Z",
  })).reverse(); // newest first by (listed_at, id), as the server orders them
}

export async function run() {
  const failures = [];
  const recs = recordings();
  const requests = [];

  // A paging-aware stub: the shared harness returns a fixed body, which cannot
  // show whether the client asked for one page or all of them.
  const server = http.createServer((req, res) => {
    const [url, qs] = req.url.split("?");
    if (url.startsWith("/api/")) {
      res.setHeader("Content-Type", "application/json");
      if (url === "/api/recordings") {
        const q = new URLSearchParams(qs || "");
        const limit = Number(q.get("limit") || 50);
        requests.push({ limit, params: q });
        // Cursor paging, like the endpoint: rows strictly after (before_ts,
        // before_id) in newest-first order. An offset is ignored on purpose —
        // a client still paging by offset gets page 1 again and fails below.
        // "Only new" matches the newest NEW_TOTAL, more than one page.
        let rows = q.get("only_new") === "true" ? recs.slice(0, NEW_TOTAL) : recs;
        const total = rows.length;
        const ts = q.get("before_ts");
        const id = q.get("before_id");
        if (ts) rows = rows.filter((r) => r.listed_at < ts || (r.listed_at === ts && r.id < id));
        res.end(JSON.stringify({ items: rows.slice(0, limit), total }));
        return;
      }
      res.end(JSON.stringify(url === "/api/tasks" ? [] : {}));
      return;
    }
    const f = url === "/" ? "/index.html" : url.replace("/static/", "/");
    const fp = path.join(STATIC, f);
    if (!fp.startsWith(STATIC) || !fs.existsSync(fp)) { res.statusCode = 404; res.end("nf"); return; }
    const ext = path.extname(fp);
    const ct = ext === ".js" ? "text/javascript" : ext === ".css" ? "text/css"
      : ext === ".json" ? "application/json" : "text/html";
    res.setHeader("Content-Type", `${ct}; charset=utf-8`);
    res.end(fs.readFileSync(fp));
  });
  await new Promise((resolve) => server.listen(0, resolve));

  const browser = await launch();
  try {
    const { page, errors } = await openPage(browser, `http://127.0.0.1:${server.address().port}`);
    await page.waitForSelector("#main-tab-library", { timeout: 8000 });
    await page.click("#main-tab-library");
    await page.waitForFunction(
      () => document.querySelectorAll("#library-list .task").length > 0,
      null, { timeout: 8000 },
    ).catch(() => {});

    const first = await page.evaluate(
      () => document.querySelectorAll("#library-list .task").length);
    if (first === 0) {
      failures.push("the library rendered nothing");
      return failures;
    }
    if (first >= TOTAL) {
      failures.push(
        `the library loaded all ${first} recordings at once — at the server's ` +
        `200-row cap this silently truncates`
      );
    }
    if (requests.length && requests[0].limit > 50) {
      failures.push(`the first page asked for ${requests[0].limit} rows`);
    }

    // The count beside the heading is about the LIBRARY, not about how far you
    // have scrolled. It was showing the number of loaded rows, so it climbed
    // as you scrolled — a paging artefact presented as a fact about your data.
    const countAtFirstPage = await page.evaluate(
      () => document.getElementById("library-count")?.textContent || "");
    if (countAtFirstPage !== String(TOTAL)) {
      failures.push(
        `the library count reads ${JSON.stringify(countAtFirstPage)} after one ` +
        `page, expected the library's size (${TOTAL})`
      );
    }

    // Scrolling brings in the next page.
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await page.waitForFunction(
      (n) => document.querySelectorAll("#library-list .task").length > n,
      first, { timeout: 8000 },
    ).catch(() => {});
    const grown = await page.evaluate(
      () => document.querySelectorAll("#library-list .task").length);
    if (grown <= first) {
      failures.push(`scrolling loaded no further recordings (still ${grown})`);
    }
    // Page 2 is asked for by the cursor of the last card, not by offset: an
    // offset shifts when a recording is inserted on top, and the page then
    // repeats or skips a row (vts-lzad).
    const page2 = requests[1]?.params;
    const lastFirstPage = recs[first - 1];
    if (!page2) {
      failures.push("no second page was requested");
    } else {
      if (page2.get("before_ts") !== lastFirstPage.listed_at || page2.get("before_id") !== lastFirstPage.id) {
        failures.push(
          `page 2 asked for ${page2.toString()}, expected before_ts/before_id of the last card ` +
          `(${lastFirstPage.listed_at}, ${lastFirstPage.id})`
        );
      }
      if (page2.has("offset")) failures.push(`page 2 still sends offset (${page2.get("offset")})`);
    }
    const ids = await page.evaluate(
      () => [...document.querySelectorAll("#library-list .task")].map((el) => el.dataset.recordingId));
    if (new Set(ids).size !== ids.length) failures.push("the list holds duplicate cards after paging");
    if (JSON.stringify(ids) !== JSON.stringify(recs.slice(0, ids.length).map((r) => r.id))) {
      failures.push("the cards are not in the server's order after paging");
    }
    const countAfterScroll = await page.evaluate(
      () => document.getElementById("library-count")?.textContent || "");
    if (countAfterScroll !== countAtFirstPage) {
      failures.push(
        `the count changed from ${countAtFirstPage} to ${countAfterScroll} just ` +
        `by scrolling — it is counting rows on screen, not recordings`
      );
    }

    // A hidden list must stay quiet: its sentinel is in a `hidden` container,
    // and firing there would load pages nobody is looking at.
    const before = requests.length;
    await page.click("#main-tab-tasks");
    await page.waitForTimeout(300);
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await page.waitForTimeout(700);
    if (requests.length > before) {
      failures.push(
        `the hidden library fetched ${requests.length - before} more pages`
      );
    }

    // Under a filter the count is the server's total of matches, which the
    // server filtered — not the rows loaded so far (one page).
    await page.click("#main-tab-library");
    await page.check("#library-only-new");
    const filteredCount = await page.waitForFunction(
      (want) => {
        const rows = document.querySelectorAll("#library-list .task").length;
        return document.getElementById("library-count")?.textContent === String(want) && rows > 0 && rows < want;
      },
      NEW_TOTAL, { timeout: 5000 },
    ).then(() => String(NEW_TOTAL), () => page.evaluate(
      () => `${document.getElementById("library-count")?.textContent} with `
        + `${document.querySelectorAll("#library-list .task").length} rows`,
    ));
    if (filteredCount !== String(NEW_TOTAL)) {
      failures.push(`under "Only new" the count reads ${filteredCount}, expected the server's ${NEW_TOTAL} matches`);
    }

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
