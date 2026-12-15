// A row changing state, or leaving the list, must not throw away the pages
// below the first.
//
// Rewritten for the Processing list (vts-6ybt): archive and delete moved to
// the recording page, and a row now changes by live events — a status that
// keeps it in Processing repaints the row in place; a run that completes
// leaves the list through the path delete used. The invariants are the same:
// no rebuild, the position and the neighbourhood are kept.
//
// Reported 2026-09-10: standing somewhere in the SECOND twenty, archive or
// delete a task — the list reloads and the card you were looking at is no
// longer loaded at all, because both handlers called loadTasks(), which is
// loadFirstPage(): it blanks taskList and re-fetches ONE page.
//
// Archiving is the clearer of the two: the task stays in the list (there is no
// default status filter, and prod carries 6 archived rows among 123), so the
// only thing that has to change is one card's status. Rebuilding the list to
// repaint one badge is what loses the position.
//
// Deletion genuinely removes a row, so the neighbours have to survive instead:
// drop the card, keep the rest.
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { launch } from "../harness.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

const STATIC = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)), "../../../vts/static",
);

export const name = "task-list-position-kept";

// The server's flags (status-flags.mjs): a partial map reads every
// missing flag as false, which takes rows off the Processing list.
const FLAGS = STATUS_FLAGS;

const PAGE = 20;
const TOTAL = 45;

function id(i) {
  return `a${String(i).padStart(7, "0")}-1111-1111-1111-111111111111`;
}

function task(i, status = "running") {
  // Descending timestamps so the cursor is unambiguous, one second apart.
  const ts = new Date(Date.UTC(2026, 6, 30, 12, 0, 0) - i * 1000).toISOString()
    .replace("Z", "000+00:00");
  return {
    id: id(i), source_url: "http://x/" + i, source_title: `Task ${i}`, status,
    queue: null, queue_position: null, transcript_path: null, summary_path: null,
    options: { transcript: true, prompts: [{ source: "system", id: "summary" }] },
    steps: [], capabilities: { can_restart_summary: false, can_restart_final_summary: false },
    created_at: ts, updated_at: ts,
    progress: { transcribe: { current: 0, total: 0 }, summary: { current: 0, total: 0 } },
    stats: {},
  };
}

export async function run() {
  const failures = [];
  // Mutable server state so archive/delete actually change what /api/tasks
  // returns — a stub that ignores the write cannot show the bug.
  let rows = Array.from({ length: TOTAL }, (_, i) => task(i));
  const streams = [];
  // A run changes status: the server lists what it now lists, and says so on
  // the stream.
  const setStatus = (taskId, status) => {
    rows = rows.map((t) => (t.id === taskId ? { ...t, status } : t));
    const frame = `event: task_status\ndata: ${JSON.stringify({ task_id: taskId, data: { status } })}\n\n`;
    streams.forEach((r) => r.write(frame));
  };

  const server = http.createServer((req, res) => {
    const [rawPath, qs] = req.url.split("?");
    const q = new URLSearchParams(qs || "");
    if (rawPath === "/api/events") {
      // Held open, like the real endpoint: a JSON answer makes the page
      // reconnect and re-read the list every 2 s.
      res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache", Connection: "keep-alive" });
      res.write(": hello\n\n");
      streams.push(res);
      return;
    }
    if (rawPath.startsWith("/api/")) {
      res.setHeader("Content-Type", "application/json");

      if (rawPath === "/api/status-config") {
        res.end(JSON.stringify({ status_flags: FLAGS, tasks_page_size: PAGE }));
        return;
      }
      if (rawPath === "/api/tasks" && req.method === "GET") {
        // Cursor paging, the same shape the server implements: everything
        // strictly after the row named by before_id.
        const beforeId = q.get("before_id");
        let slice = q.get("view") === "processing" ? rows.filter((t) => FLAGS[t.status].in_processing) : rows;
        if (beforeId) {
          const at = slice.findIndex((t) => t.id === beforeId);
          slice = at >= 0 ? slice.slice(at + 1) : [];
        }
        res.end(JSON.stringify(slice.slice(0, PAGE)));
        return;
      }
      if (rawPath === "/api/tasks/count") {
        res.end(JSON.stringify({ count: rows.length }));
        return;
      }
      if (rawPath === "/api/tasks" && req.method === "DELETE") {
        let body = "";
        req.on("data", (c) => { body += c; });
        req.on("end", () => {
          const ids = JSON.parse(body || "{}").task_ids || [];
          rows = rows.filter((t) => !ids.includes(t.id));
          res.end(JSON.stringify({ deleted: ids.length }));
        });
        return;
      }
      if (rawPath === "/api/tasks/archive") {
        let body = "";
        req.on("data", (c) => { body += c; });
        req.on("end", () => {
          const ids = JSON.parse(body || "{}").task_ids || [];
          rows = rows.map((t) => (ids.includes(t.id) ? { ...t, status: "archived" } : t));
          res.end(JSON.stringify({ archived: ids.length }));
        });
        return;
      }
      if (rawPath.startsWith("/api/tasks/") && req.method === "GET") {
        const wanted = rawPath.split("/").pop();
        res.end(JSON.stringify(rows.find((t) => t.id === wanted) || {}));
        return;
      }
      res.end(JSON.stringify(rawPath === "/api/tasks" ? [] : {}));
      return;
    }
    const f = rawPath === "/" ? "/index.html" : rawPath.replace("/static/", "/");
    const fp = path.join(STATIC, f);
    if (!fp.startsWith(STATIC) || !fs.existsSync(fp)) { res.statusCode = 404; res.end("nf"); return; }
    const ext = path.extname(fp);
    if (ext === ".woff2" || ext === ".woff" || ext === ".png") {
      res.end(fs.readFileSync(fp));
      return;
    }
    const ct = ext === ".js" ? "text/javascript" : ext === ".css" ? "text/css"
      : ext === ".json" ? "application/json" : "text/html";
    res.setHeader("Content-Type", `${ct}; charset=utf-8`);
    res.end(fs.readFileSync(fp).toString().replaceAll("__VTS_VERSION__", "verify"));
  });
  await new Promise((r) => server.listen(0, r));
  const baseUrl = `http://127.0.0.1:${server.address().port}`;

  const browser = await launch();
  try {
    // Not openPage(): it waits for networkidle, which never comes while the
    // event stream is held open.
    const page = await browser.newPage({ viewport: { width: 1100, height: 700 } });
    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
    await page.waitForSelector(`[data-task-id="${id(0)}"]`, { timeout: 8000 });

    // Load the second page the way the user does.
    await page.evaluate(() => document.getElementById("task-sentinel")
      ?.scrollIntoView({ block: "end" }));
    const loadedTwoPages = await page.waitForFunction(
      (n) => document.querySelectorAll("#task-list .task").length > n,
      PAGE, { timeout: 8000 },
    ).then(() => true).catch(() => false);
    if (!loadedTwoPages) {
      failures.push("the second page never loaded; the rest of the scenario cannot run");
      return failures;
    }

    const target = id(25);       // squarely in the second twenty
    const neighbour = id(26);
    const before = await page.$$eval("#task-list .task", (els) => els.length);
    // Scroll to the target so the situation matches the report: the user is
    // LOOKING at a card in the second twenty, not sitting at the top.
    await page.evaluate((tid) => document
      .querySelector(`[data-task-id="${tid}"]`)?.scrollIntoView({ block: "center" }), target);
    const scrollBefore = await page.evaluate(() => Math.round(window.scrollY));
    const topBefore = await page.evaluate((tid) => Math.round(
      document.querySelector(`[data-task-id="${tid}"]`).getBoundingClientRect().top), target);

    // --- A STATUS THAT KEEPS THE ROW -----------------------------------------
    // The run is paused: the row repaints in place.
    setStatus(target, "paused");
    const archived = await page.waitForFunction(
      (tid) => document.querySelector(`#task-list [data-task-id="${tid}"]`)?.classList.contains("status-paused"),
      target, { timeout: 8000 },
    ).then(() => true).catch(() => false);

    const afterArchive = await page.$$eval("#task-list .task", (els) => els.length);
    const scrollAfter = await page.evaluate(() => Math.round(window.scrollY));
    if (!archived) {
      failures.push(
        `after the pause event, the row is gone or not paused (list has ${afterArchive} cards, had ${before})`,
      );
    }
    // EXACT count, not ">= something": a rebuild leaves the first page intact,
    // so a loose check passes straight through the bug. The list must not
    // change size at all — archiving moves no row.
    if (afterArchive !== before) {
      failures.push(
        `the pause event changed the list from ${before} to ${afterArchive} cards; it should change none`,
      );
    }
    // And the card must still sit where it was: a rebuild that happened to
    // re-fetch the same rows would satisfy a count check alone.
    const posAfterArchive = await page.$$eval(
      "#task-list .task", (els, tid) => els.findIndex((e) => e.dataset.taskId === tid), target,
    );
    if (posAfterArchive !== 25) {
      failures.push(
        `the paused row moved to index ${posAfterArchive}, expected 25 — the list was rebuilt`,
      );
    }
    if (Math.abs(scrollAfter - scrollBefore) > 4) {
      failures.push(
        `the viewport jumped from ${scrollBefore} to ${scrollAfter} on the pause event`,
      );
    }

    // --- A RUN THAT LEAVES -------------------------------------------------
    setStatus(id(30), "completed");

    const deleted = await page.waitForFunction(
      (tid) => !document.querySelector(`#task-list [data-task-id="${tid}"]`),
      id(30), { timeout: 8000 },
    ).then(() => true).catch(() => false);
    if (!deleted) failures.push("the completed run's row is still on screen");

    const neighbourAlive = await page.$(`#task-list [data-task-id="${neighbour}"]`);
    if (!neighbourAlive) {
      failures.push(
        "a row leaving dropped the neighbourhood: a row from the second page is no longer loaded",
      );
    }
    const afterDelete = await page.$$eval("#task-list .task", (els) => els.length);
    // EXACT, for the same reason the archive branch above spells out. `<` is
    // one-sided: it catches a rebuild that leaves FEWER cards (20 instead of
    // 39) but passes through anything that leaves more — a deletion that also
    // pulled a page in would satisfy it while the list is no longer the list
    // the user was looking at.
    if (afterDelete !== afterArchive - 1) {
      failures.push(
        `a row leaving left ${afterDelete} rows, expected ${afterArchive - 1} — the list was rebuilt`,
      );
    }
  } finally {
    await browser.close();
    streams.forEach((r) => r.end());
    server.closeAllConnections?.();
    server.close();
  }
  return failures;
}
