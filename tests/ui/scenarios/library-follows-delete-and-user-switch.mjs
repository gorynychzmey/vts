// The library must reflect a deletion and an impersonation switch, as the task
// list already does (reported 2026-10-11).
//
// Two separate gaps, one symptom — the library showing what is no longer so:
//
//  * Delete. Library rows carry no actions (vts-6ybt): a recording is deleted
//    on its page, in another tab, or over MCP. The Library learns of it
//    through the task events it already follows: a task_status for a shown
//    row asks the server for that task's recording, and when the list no
//    longer has it, the recording's own read (404) confirms it is gone.
//  * User switch. refreshAll() is the impersonation path and reloads tasks,
//    prompts and presets — but the library was loaded once, lazily, behind a
//    `libraryLoaded` flag that nothing reset. Switching user kept showing the
//    previous user's recordings.
//
// Plus the guard that keeps the delete honest: when only the RUN went (the
// task lookup finds nothing) but the recording still reads, the row stays —
// removing it would misreport the user's data.
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { launch, clickReal } from "../harness.mjs";
import { waitUntil } from "../library-live-stub.mjs";

const STATIC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../vts/static");

export const name = "library-follows-delete-and-user-switch";

function rec(id, taskId, title) {
  return {
    id, source_task_id: taskId, title, source_url: `http://x/${id}`,
    created_at: "2026-10-01T10:00:00Z", updated_at: "2026-10-01T10:00:00Z",
    duration_sec: 600, language: "ru",
    has_transcript: true, has_summary: false, has_redacted: false, prompt_results: [],
  };
}

export async function run() {
  const failures = [];
  const deletes = []; // path of every DELETE
  let sse = null;
  const push = (event, payload) => {
    if (!sse) return false;
    sse.write(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`);
    return true;
  };
  // Runs deleted while their recording stays: a task lookup finds nothing.
  const goneRuns = new Set();
  const recordingReads = []; // id of every GET /api/recordings/{id}
  // Per-user server state, keyed by as_user (empty = the admin themself).
  const libraries = {
    "": [
      rec("r-keep", "t-keep", "Admin keeps"),
      rec("r-gone", "t-gone", "Admin deletes"),
      rec("r-stuck", "t-stuck", "Server refuses"),
      rec("r-runless", null, "No run left"),
    ],
    "diana@schlachtenja.de": [rec("r-diana", "t-diana", "Diana only")],
  };

  const server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://x");
    const asUser = url.searchParams.get("as_user") || "";
    if (url.pathname === "/api/events") {
      res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache", Connection: "keep-alive" });
      res.write(": connected\n\n");
      sse = res;
      req.on("close", () => { if (sse === res) sse = null; });
      return;
    }
    if (url.pathname.startsWith("/api/")) {
      res.setHeader("Content-Type", "application/json");
      if (req.method === "DELETE") deletes.push(url.pathname);
      if (url.pathname === "/api/recordings") {
        let items = libraries[asUser] || [];
        const taskIds = url.searchParams.getAll("task_id");
        if (taskIds.length) {
          items = items.filter((r) => taskIds.includes(r.source_task_id) && !goneRuns.has(r.source_task_id));
        }
        const recIds = url.searchParams.getAll("recording_id");
        if (recIds.length) items = items.filter((r) => recIds.includes(r.id));
        res.end(JSON.stringify({ items, total: (libraries[asUser] || []).length }));
        return;
      }
      const recRead = url.pathname.match(/^\/api\/recordings\/([^/]+)$/);
      if (recRead && req.method === "GET") {
        recordingReads.push(decodeURIComponent(recRead[1]));
        const found = (libraries[asUser] || []).find((r) => r.id === decodeURIComponent(recRead[1]));
        if (!found) {
          res.statusCode = 404;
          res.end(JSON.stringify({ detail: "Recording not found" }));
          return;
        }
        res.end(JSON.stringify(found));
        return;
      }
      const table = {
        "/api/me": { requested_by: "admin", acting_as: asUser || "admin", is_admin: true },
        "/api/admin/users": { users: ["admin", "diana@schlachtenja.de"] },
        "/api/status-config": { status_flags: {} },
        "/api/tasks": [],
        "/api/version": { version: "verify" },
        "/api/push/config": { enabled: false },
        "/api/prompts": [],
      };
      res.end(JSON.stringify(url.pathname in table ? table[url.pathname] : {}));
      return;
    }
    const f = url.pathname === "/" ? "/index.html" : url.pathname.replace("/static/", "/");
    const fp = path.join(STATIC, f);
    if (!fp.startsWith(STATIC) || !fs.existsSync(fp)) { res.statusCode = 404; res.end("nf"); return; }
    const ext = path.extname(fp);
    if (ext === ".woff2" || ext === ".woff" || ext === ".png") { res.end(fs.readFileSync(fp)); return; }
    const ct = ext === ".js" ? "text/javascript" : ext === ".css" ? "text/css" : "text/html";
    res.setHeader("Content-Type", `${ct}; charset=utf-8`);
    res.end(fs.readFileSync(fp).toString().replaceAll("__VTS_VERSION__", "verify"));
  });
  await new Promise((r) => server.listen(0, r));
  const baseUrl = `http://127.0.0.1:${server.address().port}`;
  const browser = await launch();

  const titles = (page) => page.$$eval("#library-list [data-recording-id]", (els) =>
    els.map((e) => e.dataset.recordingId).sort());

  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 1000 } });
    page.on("dialog", (d) => d.accept());
    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
    await page.waitForSelector(".main-tab[data-view=\"library\"]", { timeout: 8000 });
    await clickReal(page, ".main-tab[data-view=\"library\"]");

    // --- SETUP GUARD ------------------------------------------------------
    const loaded = await page.waitForFunction(
      () => document.querySelectorAll("#library-list [data-recording-id]").length === 4,
      null, { timeout: 5000 },
    ).then(() => true).catch(() => false);
    if (!loaded) {
      failures.push(`the library never showed the admin's 4 recordings (saw ${JSON.stringify(await titles(page))})`);
      return failures;
    }

    if (!(await waitUntil(() => Boolean(sse), 5000))) {
      failures.push("setup: the page never opened the event stream");
      return failures;
    }

    // --- A. DELETED ELSEWHERE -> GONE FROM THE LIBRARY ---------------------
    // The recording page deleted r-gone; its run's cancel arrives as a status.
    libraries[""] = libraries[""].filter((r) => r.id !== "r-gone");
    push("task_status", { task_id: "t-gone", data: { status: "canceled" } });
    const gone = await page.waitForFunction(
      () => !document.querySelector('#library-list [data-recording-id="r-gone"]'),
      null, { timeout: 5000 },
    ).then(() => true, () => false);
    if (!gone) failures.push("a recording deleted elsewhere stayed in the library after its task's event");
    const afterDelete = await titles(page);
    if (JSON.stringify(afterDelete) !== JSON.stringify(["r-keep", "r-runless", "r-stuck"])) {
      failures.push(`after the delete the library shows ${JSON.stringify(afterDelete)}, expected ["r-keep","r-runless","r-stuck"]`);
    }
    const count = await page.$eval("#library-count", (e) => e.textContent.trim()).catch(() => "");
    if (count !== "3") failures.push(`the library count reads ${JSON.stringify(count)} after a deletion, expected "3"`);

    // --- A2. THE SAME FOR A RECORDING WITHOUT RUNS (vts-dzin) --------------
    // No run is left whose task_status would name it: only its own event does.
    libraries[""] = libraries[""].filter((r) => r.id !== "r-runless");
    push("recording_deleted", { task_id: "", data: { recording_id: "r-runless" } });
    const runlessGone = await page.waitForFunction(
      () => !document.querySelector('#library-list [data-recording-id="r-runless"]')
        && document.getElementById("library-count")?.textContent.trim() === "2",
      null, { timeout: 5000 },
    ).then(() => true, () => false);
    if (!runlessGone) failures.push(`a deleted recording without runs stayed in the library: ${JSON.stringify(await titles(page))}`);
    if (deletes.length) failures.push(`the library itself sent ${JSON.stringify(deletes)}; it deletes nothing`);

    // --- B. ONLY THE RUN WENT -> THE RECORDING STAYS -----------------------
    goneRuns.add("t-stuck");
    push("task_status", { task_id: "t-stuck", data: { status: "canceled" } });
    // The lookup is debounced; the row's fate is decided by the read.
    if (!(await waitUntil(() => recordingReads.includes("r-stuck"), 5000))) {
      failures.push("B: the library never read r-stuck after its run's lookup came back empty");
    }
    await page.waitForTimeout(200); // the drop, if any, lands right after the read
    if (!(await titles(page)).includes("r-stuck")) {
      failures.push("a recording whose run alone was deleted (it still reads) vanished from the library");
    }

    // --- C. USER SWITCH -> THE OTHER USER'S LIBRARY -----------------------
    await page.selectOption("#admin-user-select", "diana@schlachtenja.de");
    await clickReal(page, "#admin-apply-btn");
    const switched = await page.waitForFunction(
      () => {
        const ids = [...document.querySelectorAll("#library-list [data-recording-id]")].map((e) => e.dataset.recordingId);
        return ids.length === 1 && ids[0] === "r-diana";
      },
      null, { timeout: 5000 },
    ).then(() => true).catch(() => false);
    if (!switched) {
      failures.push(`after switching to diana the library shows ${JSON.stringify(await titles(page))}, expected ["r-diana"]`);
    }
  } finally {
    await browser.close();
    server.closeAllConnections?.();
    server.close();
  }
  return failures;
}
