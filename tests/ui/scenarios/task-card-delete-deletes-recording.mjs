// A task card's Delete deletes the recording, not just the run (vts-6ybt).
//
// A task is one processing run of a recording. DELETE /api/tasks now forgets
// that one run and KEEPS the recording; deleting everything is
// DELETE /api/recordings/{id}. The card's Delete has always meant "delete
// everything", so until the Library takes that action over, a card whose task
// has a recording must call the recording's delete.
//
//  A. Two runs of one recording are on screen. Deleting one card sends exactly
//     one DELETE /api/recordings/<rec> and no DELETE /api/tasks, and both
//     cards go: the recording took every run with it. The recording's Library
//     card goes too, although its source_task_id is the OTHER run.
//  B. A legacy task without a recording still goes through DELETE /api/tasks,
//     with its own id.
//  C. deleteTaskConfirmed(id, recordingId) resolves false on a 404 (nothing was
//     deleted) instead of throwing, as the task endpoint's "not_found" does.
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { launch, clickReal } from "../harness.mjs";

const STATIC = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)), "../../../vts/static",
);

export const name = "task-card-delete-deletes-recording";

const FLAGS = {
  queued:    { is_active:false, is_pending:true,  is_finished:false, shows_progress:false, can_pause:true,  can_resume:false, can_archive:false },
  running:   { is_active:true,  is_pending:false, is_finished:false, shows_progress:true,  can_pause:true,  can_resume:false, can_archive:false },
  completed: { is_active:false, is_pending:false, is_finished:true,  shows_progress:true,  can_pause:false, can_resume:false, can_archive:true  },
  failed:    { is_active:false, is_pending:false, is_finished:true,  shows_progress:true,  can_pause:false, can_resume:false, can_archive:true  },
};

const REC = "rrrrrrrr-0000-0000-0000-000000000001";
const GONE_REC = "rrrrrrrr-0000-0000-0000-000000000404";
const RUN_OLD = "a0000001-1111-1111-1111-111111111111";
const RUN_NEW = "a0000002-1111-1111-1111-111111111111";
const LEGACY = "a0000003-1111-1111-1111-111111111111";

function task(id, i, recordingId) {
  const ts = new Date(Date.UTC(2026, 11, 13, 12, 0, 0) - i * 1000).toISOString()
    .replace("Z", "000+00:00");
  return {
    id, source_url: "http://x/" + i, source_title: `Task ${i}`, status: "completed",
    queue: null, queue_position: null, transcript_path: null, summary_path: null,
    options: { transcript: true, prompts: [{ source: "system", id: "summary" }] },
    steps: [], capabilities: { can_restart_summary: false, can_restart_final_summary: false },
    created_at: ts, updated_at: ts,
    progress: { transcribe: { current: 0, total: 0 }, summary: { current: 0, total: 0 } },
    stats: {},
    ...(recordingId ? { recording_id: recordingId } : {}),
  };
}

async function deleteCard(page, taskId) {
  page.once("dialog", (d) => d.accept());
  await clickReal(page, `[data-task-id="${taskId}"] .task-menu-btn`);
  await clickReal(page, `[data-task-id="${taskId}"] .delete-btn`);
  return page.waitForFunction(
    (tid) => !document.querySelector(`#task-list [data-task-id="${tid}"]`),
    taskId, { timeout: 8000 },
  ).then(() => true).catch(() => false);
}

export async function run() {
  const failures = [];
  // The newer run first: the list is newest first.
  let rows = [task(RUN_NEW, 0, REC), task(RUN_OLD, 1, REC), task(LEGACY, 2, null)];
  const deletes = []; // [path, body] of every DELETE
  // The Library shows REC under its CURRENT run, RUN_NEW; the card deleted
  // below is RUN_OLD's, so matching by the clicked task id cannot find it.
  const libraryRows = () => (rows.some((t) => t.recording_id === REC) ? [{
    id: REC, source_task_id: RUN_NEW, title: "Recorded talk", source_url: "http://x/0",
    created_at: "2026-12-13T10:00:00Z", updated_at: "2026-12-13T10:00:00Z",
    listed_at: "2026-12-13T10:00:00Z", duration_sec: 600, language: "ru", state: "ready",
    has_transcript: true, has_summary: false, has_redacted: false, prompt_results: [],
  }] : []);
  const streams = [];

  const server = http.createServer((req, res) => {
    const [rawPath] = req.url.split("?");
    if (rawPath.startsWith("/api/")) {
      if (rawPath === "/api/events") {
        // Held open, like the real endpoint (see task-delete-empties-list).
        res.writeHead(200, {
          "Content-Type": "text/event-stream",
          "Cache-Control": "no-cache",
          Connection: "keep-alive",
        });
        res.write(": hello\n\n");
        streams.push(res);
        return;
      }
      res.setHeader("Content-Type", "application/json");
      if (rawPath === "/api/status-config") {
        res.end(JSON.stringify({ status_flags: FLAGS, tasks_page_size: 20 }));
        return;
      }
      if (req.method === "DELETE") {
        let body = "";
        req.on("data", (c) => { body += c; });
        req.on("end", () => {
          deletes.push([rawPath, body]);
          if (rawPath === `/api/recordings/${REC}`) {
            rows = rows.filter((t) => t.recording_id !== REC);
            res.end(JSON.stringify({ status: "deleted" }));
            return;
          }
          if (rawPath === "/api/tasks") {
            const ids = JSON.parse(body || "{}").task_ids || [];
            rows = rows.filter((t) => !ids.includes(t.id));
            res.end(JSON.stringify({ results: Object.fromEntries(ids.map((i) => [i, "deleted"])) }));
            return;
          }
          res.statusCode = 404;
          res.end(JSON.stringify({ detail: "Recording not found" }));
        });
        return;
      }
      if (rawPath === "/api/recordings" && req.method === "GET") {
        const items = libraryRows();
        res.end(JSON.stringify({ items, total: items.length }));
        return;
      }
      if (rawPath === "/api/tasks" && req.method === "GET") {
        res.end(JSON.stringify(rows));
        return;
      }
      if (rawPath === "/api/tasks/count") {
        res.end(JSON.stringify({ count: rows.length }));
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
    const page = await browser.newPage({ viewport: { width: 1100, height: 900 } });
    const errors = [];
    page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
    await page.waitForSelector(`[data-task-id="${LEGACY}"]`, { timeout: 8000 });
    await page.waitForTimeout(500);

    // Load the Library once, then come back: its card must follow the delete.
    await clickReal(page, '.main-tab[data-view="library"]');
    const libraryLoaded = await page.waitForSelector(
      `#library-list [data-recording-id="${REC}"]`, { timeout: 5000 },
    ).then(() => true).catch(() => false);
    if (!libraryLoaded) {
      failures.push("setup: the Library never showed the recording; the Library check proves nothing");
    }
    await clickReal(page, '.main-tab[data-view="tasks"]');
    await page.waitForTimeout(200);

    // --- A. a run of a recording: the recording's delete -------------------
    if (!await deleteCard(page, RUN_OLD)) {
      failures.push("the older run's card is still on screen after deleting it");
    }
    // The recording took every run with it, so the other run's card goes too.
    const siblingGone = await page.waitForFunction(
      (tid) => !document.querySelector(`#task-list [data-task-id="${tid}"]`),
      RUN_NEW, { timeout: 4000 },
    ).then(() => true).catch(() => false);
    if (!siblingGone) failures.push("A: the other run of the deleted recording is still on screen");
    const libraryCard = await page.evaluate(
      (rid) => Boolean(document.querySelector(`#library-list [data-recording-id="${rid}"]`)), REC,
    );
    if (libraryCard) failures.push("A: the deleted recording's Library card is still there");
    const a = deletes.splice(0);
    const wantA = [[`/api/recordings/${REC}`, ""]];
    if (JSON.stringify(a) !== JSON.stringify(wantA)) {
      failures.push(`A: expected exactly ${JSON.stringify(wantA)}, got ${JSON.stringify(a)}`);
    }

    // --- B. a legacy task: the task delete, with its own id ---------------
    if (!await deleteCard(page, LEGACY)) {
      failures.push("the legacy task's card is still on screen after deleting it");
    }
    const b = deletes.splice(0);
    const wantB = [["/api/tasks", JSON.stringify({ task_ids: [LEGACY] })]];
    if (JSON.stringify(b) !== JSON.stringify(wantB)) {
      failures.push(`B: expected exactly ${JSON.stringify(wantB)}, got ${JSON.stringify(b)}`);
    }

    // --- C. a recording that is already gone: false, not a throw ----------
    page.once("dialog", (d) => d.accept());
    const outcome = await page
      .evaluate(([tid, rid]) => deleteTaskConfirmed(tid, rid), [RUN_NEW, GONE_REC])
      .catch((e) => "threw: " + e.message);
    if (outcome !== false) failures.push(`C: expected false on a 404, got ${JSON.stringify(outcome)}`);

    failures.push(...errors);
  } finally {
    await browser.close();
    streams.forEach((res) => res.end());
    server.closeAllConnections?.();
    server.close();
  }
  return failures;
}
