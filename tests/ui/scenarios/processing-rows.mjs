// The Processing tab (vts-6ybt, spec "Lists" 1-4, mock-up "B"): the task list
// shows only runs still being processed, as two-line rows that never expand.
// Line 1: status dot, the title (a link to the recording page stretched over
// the row) and at most ONE action — Pause / Resume / "Resolve voices (N)" /
// Retry. Line 2: the step and progress, the queue, the error or the wait.
// Rows enter and leave live.
//
// The stub serves the list like the endpoint: `view=processing` answers the
// Processing set; any list request WITHOUT it also gets finished runs, so a
// request that forgot the view puts a completed row on screen.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

export const name = "processing-rows";

const PAGE = 4;
const OPTIONS = { transcript: true, diarize: true, prompts: [{ source: "system", id: "summary" }] };

function id(n) {
  return `${String(n).padStart(8, "0")}-6666-4000-8000-000000000000`;
}

function ts(sec) {
  return `2026-12-14T12:00:${String(sec).padStart(2, "0")}.000000+00:00`;
}

function task(n, sec, status, extra = {}) {
  return {
    id: id(n), recording_id: `rec-${n}`, source_url: `https://example.com/v${n}`,
    source_title: `Run ${n}`, status, awaiting_step: null, unresolved_voices: null,
    queue: null, queue_position: null, transcript_path: null, summary_path: null,
    media_path: null, error_message: null, failure_code: null,
    options: OPTIONS, steps: [], tags: [],
    capabilities: { can_restart_summary: false, can_restart_final_summary: false, can_resolve_speakers: false },
    created_at: ts(sec), updated_at: ts(sec),
    progress: { transcribe: { current: 0, total: 0 }, summary: { current: 0, total: 0 } },
    stats: {}, ...extra,
  };
}

const STARTED = { name: "download", status: "completed", attempt: 1, started_at: ts(1), finished_at: ts(2), message: null };

function dataset() {
  return [
    task(99, 59, "completed"), // finished: never on the Processing list
    task(0, 50, "running", { steps: [STARTED, { name: "transcribe", status: "running", attempt: 1, started_at: ts(3), finished_at: null, message: null }] }),
    task(1, 48, "paused", { steps: [STARTED] }),
    task(2, 46, "awaiting_input", { awaiting_step: "match_speakers", unresolved_voices: 2 }),
    task(3, 44, "failed", { error_message: "ffmpeg exited with 1", steps: [{ ...STARTED, status: "failed" }] }),
    task(4, 40, "queued", { queue_position: 2 }),
    task(5, 38, "running", { steps: [STARTED] }),
    task(6, 36, "waiting", { queue: "llm", steps: [STARTED] }),
    task(98, 30, "completed"),
  ];
}

// Newest first by (created_at, id), with the endpoint's cursors.
function listAnswer(rows, q) {
  const processing = q.get("view") === "processing";
  let pool = rows.filter((r) => !processing || STATUS_FLAGS[r.status].in_processing);
  pool = pool.slice().sort((a, b) => (a.created_at === b.created_at ? (a.id < b.id ? 1 : -1) : a.created_at < b.created_at ? 1 : -1));
  const key = (r) => [r.created_at, r.id];
  const lt = (a, b) => a[0] < b[0] || (a[0] === b[0] && a[1] < b[1]);
  if (q.get("before_ts")) pool = pool.filter((r) => lt(key(r), [q.get("before_ts"), q.get("before_id")]));
  if (q.get("after_ts")) {
    pool = pool.filter((r) => lt([q.get("after_ts"), q.get("after_id")], key(r)));
    if (q.get("order") === "asc") pool.reverse();
  }
  return pool.slice(0, Number(q.get("limit") || PAGE));
}

// hook(req, res, ctx): answers a request itself when it returns true (may
// be async, e.g. to delay one read).
async function startServer(rows, extraTasks = {}, hook = null) {
  const lists = [];
  const posts = [];
  const reads = [];
  const stub = await startRecordServer({
    api: {
      "/api/status-config": { status_flags: STATUS_FLAGS, tasks_page_size: PAGE },
      "/api/speakers": [],
      "/api/delivery-adapters": { adapters: [] },
      "/api/delivery-credentials": [],
      "/api/delivery-targets": [],
      "/api/presets": [],
      "/api/me/default_preset": {},
    },
    async onRequest(req, res, ctx) {
      if (hook && (await hook(req, res, ctx))) return true;
      const { path, query } = ctx;
      const q = new URLSearchParams(query);
      const json = (body) => { res.setHeader("Content-Type", "application/json"); res.end(JSON.stringify(body)); return true; };
      if (req.method !== "GET" && path.startsWith("/api/tasks")) {
        posts.push(path);
        return json(path.endsWith("/speakers") ? { status: "ok" } : { results: {} });
      }
      if (path === "/api/tasks") {
        lists.push(q);
        return json(listAnswer(rows, q));
      }
      if (path === "/api/tasks/count") {
        return json({ total: listAnswer(rows, new URLSearchParams({ view: q.get("view") || "", limit: "999" })).length });
      }
      if (path === "/api/tasks/queue-positions") return json({});
      const m = /^\/api\/tasks\/([^/]+)(\/speaker-matches)?$/.exec(path);
      if (m) {
        if (m[2]) {
          const voice = (label, share) => ({
            outcome: "grey", speaker_id: null, distance: 0.4, share, seconds: 60, noise: false,
            display_label: label, decided_speaker_id: null, decided_name: null, decided_is_noise: null,
            candidates: [],
          });
          return json({ SPEAKER_00: voice("Voice 1", 0.6), SPEAKER_01: voice("Voice 2", 0.4) });
        }
        const found = extraTasks[m[1]] || rows.find((r) => r.id === m[1]);
        if (found) {
          reads.push(path);
          return json(found);
        }
      }
      return false;
    },
  });
  return { ...stub, lists, posts, reads };
}

async function openList(browser, baseUrl, { viewport = { width: 1100, height: 900 }, init } = {}) {
  // UTC: line 2 of a running row shows its start time, asserted literally.
  const page = await browser.newPage({ viewport, timezoneId: "UTC" });
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  page.on("console", (m) => {
    if (m.type() === "error" && !m.text().includes("EventSource") && !m.text().startsWith("Failed to load resource")) {
      errors.push("console.error: " + m.text());
    }
  });
  if (init) await page.addInitScript(init);
  await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
  await page.waitForSelector(`#task-list [data-task-id="${id(0)}"]`, { timeout: 8000 });
  return { page, errors };
}

const rowIds = (page) => page.$$eval("#task-list > .task", (els) => els.map((el) => el.dataset.taskId));
const row = (n) => `#task-list [data-task-id="${id(n)}"]`;
const actionText = (page, n) => page.evaluate((sel) => {
  const btn = document.querySelector(`${sel} .list-row-action`);
  return btn && !btn.hidden ? btn.textContent.trim() : null;
}, row(n));

function contrastScript(sel) {
  const parse = (c) => { const m = c.match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(",").map(Number); return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 }; };
  const lum = ({ r, g, b }) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const bgOf = (el) => { for (let e = el; e; e = e.parentElement) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c.a >= 0.99) return c; } return parse(getComputedStyle(document.body).backgroundColor); };
  const el = document.querySelector(sel);
  if (!el || !el.textContent.trim()) return null;
  const [a, b] = [lum(parse(getComputedStyle(el).color)), lum(bgOf(el))].sort((x, y) => y - x);
  return Math.round(((a + 0.05) / (b + 0.05)) * 100) / 100;
}

export async function run() {
  const failures = [];
  const browser = await launch();
  const servers = [];
  try {
    // ---- (a)-(d), (e), (f), (h3): one list, events pushed into it ----------
    const rows = dataset();
    const older = task(7, 47, "queued", { queue_position: 1 }); // between run 1 and run 2
    const s1 = await startServer(rows, { [older.id]: older });
    servers.push(s1);
    const { page, errors } = await openList(browser, s1.baseUrl);

    // The tab is called Processing.
    const tabLabel = await page.$eval("#main-tab-tasks", (b) => b.textContent.trim());
    if (tabLabel !== "Processing") failures.push(`the list's tab reads ${JSON.stringify(tabLabel)}, expected "Processing"`);

    // (a) every list request asks for the Processing view
    const noView = s1.lists.filter((q) => q.get("view") !== "processing");
    if (!s1.lists.length) failures.push("(a) the page never asked for /api/tasks");
    if (noView.length) failures.push(`(a) ${noView.length} list request(s) without view=processing: ${noView.map(String).join(" | ")}`);
    // The list is short, so the sentinel pulls page 2 in on its own.
    const paged0 = await page.waitForFunction((sel) => !!document.querySelector(sel), row(6), { timeout: 4000 })
      .then(() => true, () => false);
    if (!paged0) failures.push("(a) page 2 never loaded on its own");
    const first = await rowIds(page);
    const want = [0, 1, 2, 3, 4, 5, 6].map(id);
    if (JSON.stringify(first) !== JSON.stringify(want)) {
      failures.push(`(a) the list shows ${JSON.stringify(first)}, expected runs 0-6 newest first (no completed run)`);
    }

    // (b) two-line rows, never expanding
    const shape = await page.evaluate(() => Array.from(document.querySelectorAll("#task-list > .task")).map((el) => ({
      row: el.classList.contains("list-row"), body: !!el.querySelector(".task-body"),
      height: Math.round(el.getBoundingClientRect().height),
    })));
    shape.forEach((s, i) => {
      if (!s.row) failures.push(`(b) row ${i} is not a .list-row`);
      if (s.body) failures.push(`(b) row ${i} has a .task-body (an expanding card)`);
      if (s.height > 72) failures.push(`(b) row ${i} is ${s.height}px tall at 1100px, expected at most 72`);
    });

    // (c) one action per status
    const actions = {};
    for (const n of [0, 1, 2, 3]) actions[n] = await actionText(page, n);
    const expected = { 0: "Pause", 1: "Resume", 2: "Resolve voices (2)", 3: "Retry" };
    for (const [n, label] of Object.entries(expected)) {
      if (actions[n] !== label) failures.push(`(c) run ${n} (${rows.find((r) => r.id === id(n)).status}) action reads ${JSON.stringify(actions[n])}, expected "${label}"`);
    }
    const buttons = await page.$$eval(`${row(0)} button`, (els) => els.filter((b) => !b.hidden).length);
    if (buttons !== 1) failures.push(`(c) a running row shows ${buttons} buttons, expected exactly one`);
    const line2 = await page.evaluate((sels) => sels.map((s) => document.querySelector(`${s} .list-row-state`)?.textContent.trim()), [row(0), row(1), row(2), row(3)]);
    // A running run says when it started (its first step, 12:00:01 UTC): the
    // card's work-time timer moved to About processing, the row keeps the start.
    if (!/^Step \d+ of \d+: .+ · started 12:00$/.test(line2[0] || "")) failures.push(`(c) running line 2 reads ${JSON.stringify(line2[0])}, expected "Step N of M: … · started 12:00"`);
    if (!/^Paused · Step \d+ of \d+: /.test(line2[1] || "")) failures.push(`(c) paused line 2 reads ${JSON.stringify(line2[1])}`);
    const waitingLine = await page.$eval(`${row(6)} .list-row-state`, (el) => el.textContent.trim());
    if (!/^Step \d+ of \d+: /.test(waitingLine)) failures.push(`(c) waiting line 2 reads ${JSON.stringify(waitingLine)}, expected "Step N of M: …"`);
    if (line2[2] !== "Waiting for voice labels") failures.push(`(c) awaiting line 2 reads ${JSON.stringify(line2[2])}`);
    if (!line2[3]) failures.push("(c) the failed row says nothing on line 2");
    const bar = await page.evaluate((sel) => {
      const p = document.querySelector(`${sel} .list-row-progress`);
      return p && !p.hidden ? p.querySelector(".list-row-progress-text").textContent.trim() : null;
    }, row(0));
    if (!/^\d+%$/.test(bar || "")) failures.push(`(c) the running row's progress reads ${JSON.stringify(bar)}, expected "N%"`);

    // (d) the title is the recording page link; the row opens it, the button does not
    const link = await page.$eval(`${row(1)} .list-row-link`, (a) => ({ href: a.getAttribute("href"), target: a.target, rel: a.rel }));
    if (link.href !== `/r/${id(1)}`) failures.push(`(d) title href is ${JSON.stringify(link.href)}, expected "/r/${id(1)}"`);
    if (link.target !== "_blank") failures.push(`(d) title target is ${JSON.stringify(link.target)}`);
    if (link.rel !== "opener") failures.push(`(d) title rel is ${JSON.stringify(link.rel)}`);
    const box = await page.$eval(`${row(1)} .list-row-sub`, (el) => { const r = el.getBoundingClientRect(); return { x: r.x + 4, y: r.y + r.height / 2 }; });
    const popupWait = page.waitForEvent("popup", { timeout: 4000 }).then((p) => p).catch(() => null);
    await page.mouse.click(box.x, box.y);
    const popup = await popupWait;
    if (!popup) failures.push("(d) a click on the row body (line 2) opened nothing");
    else {
      const path = new URL(popup.url()).pathname;
      if (path !== `/r/${id(1)}`) failures.push(`(d) the row opened ${path}, expected /r/${id(1)}`);
      // "Close tab" on the page hands focus back through window.opener.
      const opener = await popup.evaluate(() => window.opener !== null).catch((e) => `unreadable: ${e.message}`);
      if (opener !== true) failures.push(`(d) the recording tab lost window.opener (${opener})`);
      await popup.close();
    }
    const popups = [];
    page.on("popup", (p) => { popups.push(p); void p.close(); });
    const resumes = s1.posts.length;
    const listsBefore = s1.lists.length;
    const readsBefore = s1.reads.length;
    await page.click(`${row(1)} .list-row-action`);
    const posted = await waitUntil(() => s1.posts.length > resumes, 3000);
    if (!posted) failures.push("(d) the Resume button sent nothing");
    else if (s1.posts[resumes] !== "/api/tasks/resume") failures.push(`(d) the Resume button posted ${s1.posts[resumes]}`);
    // The row is re-read in place; the list is not rebuilt from page 1.
    const reread = await waitUntil(() => s1.reads.slice(readsBefore).includes(`/api/tasks/${id(1)}`), 3000);
    if (!reread) failures.push("(d) after Resume the row was not re-read");
    await page.waitForTimeout(300); // a stray popup or reload would land within this
    if (popups.length) failures.push("(d) a click on the action button also opened the recording page");
    if (s1.lists.length !== listsBefore) failures.push(`(d) Resume reloaded the list (${s1.lists.length - listsBefore} list request(s))`);
    if (!(await page.$(row(6)))) failures.push("(d) Resume threw away page 2");

    // (e) a run that completes leaves the list; nothing is announced as new
    await waitUntil(() => s1.eventConnections() > 0, 3000);
    rows.find((r) => r.id === id(0)).status = "completed";
    s1.push("task_status", { task_id: id(0), data: { status: "completed" } });
    const gone = await page.waitForFunction((sel) => !document.querySelector(sel), row(0), { timeout: 4000 }).then(() => true, () => false);
    if (!gone) failures.push("(e) a completed run's row is still on the Processing list");
    await page.waitForTimeout(400);
    if (await page.$eval("#new-tasks-banner", (b) => !b.hidden)) failures.push("(e) the completed run raised the 'New runs' banner");

    // (f) page 2 loaded, the first page's last row completes → the rows below stay
    const paged = await page.waitForFunction((sel) => !!document.querySelector(sel), row(6), { timeout: 4000 }).then(() => true, () => false);
    if (!paged) failures.push("(f) page 2 did not load; the rest of (f) proves nothing");
    else {
      rows.find((r) => r.id === id(3)).status = "completed";
      s1.push("task_status", { task_id: id(3), data: { status: "completed" } });
      const left3 = await page.waitForFunction((sel) => !document.querySelector(sel), row(3), { timeout: 4000 })
        .then(() => true, () => false);
      if (!left3) failures.push("(f) run 3's row stayed after it completed");
      const after = await rowIds(page);
      const left = [1, 2, 4, 5, 6].map(id);
      if (JSON.stringify(after) !== JSON.stringify(left)) failures.push(`(f) after run 3 completed the list is ${JSON.stringify(after)}, expected runs 1,2,4,5,6`);
      if (await page.$eval("#task-empty", (el) => !el.hidden)) failures.push("(f) #task-empty shows under a list that still has rows");
    }

    // (h3) an older run sent back to the queue is inserted in its place
    rows.push(older);
    s1.push("task_status", { task_id: older.id, data: { status: "queued" } });
    const inserted = await page.waitForFunction((sel) => !!document.querySelector(sel), `#task-list [data-task-id="${older.id}"]`, { timeout: 4000 }).then(() => true, () => false);
    if (!inserted) failures.push("(h3) a run re-queued inside the loaded range did not appear");
    else {
      const order = await rowIds(page);
      const at = order.indexOf(older.id);
      if (order[at - 1] !== id(1) || order[at + 1] !== id(2)) {
        failures.push(`(h3) the re-queued run sits at ${at} in ${JSON.stringify(order)}, expected between runs 1 and 2`);
      }
    }
    if (await page.$eval("#new-tasks-banner", (b) => !b.hidden)) failures.push("(h3) the re-queued older run raised the 'New runs' banner");

    // (h) an SSE reconnect keeps the rows and their order. Run 2 (inside the
    // first page) completes while the stream is down: its event is lost, so
    // the reconnect's re-read is what takes it off.
    const beforeDrop = (await rowIds(page)).filter((tid) => tid !== id(2));
    const conns = s1.eventConnections();
    s1.dropEvents();
    rows.find((r) => r.id === id(2)).status = "completed";
    await waitUntil(() => s1.eventConnections() > conns, 6000);
    const gone2 = await page.waitForFunction((sel) => !document.querySelector(sel), row(2), { timeout: 4000 })
      .then(() => true, () => false);
    if (!gone2) failures.push("(h) run 2, finished while the stream was down, kept its row after the reconnect");
    const afterDrop = await rowIds(page);
    if (JSON.stringify(afterDrop) !== JSON.stringify(beforeDrop)) failures.push(`(h) after a reconnect the list is ${JSON.stringify(afterDrop)}, expected ${JSON.stringify(beforeDrop)} (run 2 completed while the stream was down)`);
    const noViewNow = s1.lists.filter((q) => q.get("view") !== "processing");
    if (noViewNow.length) failures.push(`(h) the reconnect asked for the list without view=processing (${noViewNow.length})`);
    if (errors.length) failures.push(`list page errors: ${errors.join(" | ")}`);

    // ---- (k) failed stays with Retry, canceled leaves, the pill follows ----
    // A run that fails is still the user's to handle (Retry); one that is
    // cancelled is gone. Either event arrives over the stream, with no reload.
    const rowsK = dataset();
    const sK = await startServer(rowsK);
    servers.push(sK);
    const k = await openList(browser, sK.baseUrl);
    // Page 2 holds run 4: the push below must find its row.
    await k.page.waitForSelector(row(6), { timeout: 8000 });
    if (!(await k.page.$(row(4)))) failures.push("(k) setup: run 4's row is not on screen before its event");
    const pillOf = () => k.page.$eval("#tasks-count", (el) => el.textContent.trim());
    const pillIs = (want) => k.page
      .waitForFunction((w) => document.getElementById("tasks-count")?.textContent.trim() === w, want, { timeout: 4000 })
      .then(() => true, () => false);
    if (!(await pillIs("7"))) failures.push(`(k) setup: the pill reads ${JSON.stringify(await pillOf())} before any event, expected "7"`);
    await waitUntil(() => sK.eventConnections() > 0, 3000);

    Object.assign(rowsK.find((r) => r.id === id(0)), { status: "failed", error_message: "boom" });
    sK.push("task_status", { task_id: id(0), data: { status: "failed", error_message: "boom" } });
    const retry = await k.page
      .waitForFunction((sel) => document.querySelector(`${sel} .list-row-action`)?.textContent.trim() === "Retry", row(0), { timeout: 4000 })
      .then(() => true, () => false);
    if (!retry) failures.push(`(k) a run pushed as failed does not offer Retry (action ${JSON.stringify(await actionText(k.page, 0))})`);
    if (!(await k.page.$(row(0)))) failures.push("(k) a run pushed as failed lost its row");
    if (!(await pillIs("7"))) failures.push(`(k) the pill reads ${JSON.stringify(await pillOf())} after a run failed, expected "7" (it is still listed)`);

    rowsK.find((r) => r.id === id(4)).status = "canceled";
    sK.push("task_status", { task_id: id(4), data: { status: "canceled" } });
    const left4 = await k.page.waitForFunction((sel) => !document.querySelector(sel), row(4), { timeout: 4000 }).then(() => true, () => false);
    if (!left4) failures.push("(k) a run pushed as canceled kept its row");
    if (!(await pillIs("6"))) failures.push(`(k) the pill reads ${JSON.stringify(await pillOf())} after a row left, expected "6"`);
    if (k.errors.length) failures.push(`(k) page errors: ${k.errors.join(" | ")}`);
    await k.page.close();

    // ---- (n) the pill follows a run that left before its row was loaded ----
    // Page 2 is held back, so run 4 has no row when its `canceled` event
    // arrives: there is nothing to drop, yet the count still changes.
    const rowsN = dataset();
    let releaseN;
    const gateN = new Promise((resolve) => { releaseN = resolve; });
    const sN = await startServer(rowsN, {}, async (req, res, { path, query }) => {
      if (path === "/api/tasks" && new URLSearchParams(query).get("before_ts")) await gateN;
      return false;
    });
    servers.push(sN);
    try {
      const n = await openList(browser, sN.baseUrl);
      const pillN = () => n.page.$eval("#tasks-count", (el) => el.textContent.trim());
      const pillNIs = (want) => n.page
        .waitForFunction((w) => document.getElementById("tasks-count")?.textContent.trim() === w, want, { timeout: 4000 })
        .then(() => true, () => false);
      if (!(await pillNIs("7"))) failures.push(`(n) setup: the pill reads ${JSON.stringify(await pillN())}, expected "7"`);
      if (await n.page.$(row(4))) failures.push("(n) setup: run 4's row is already on screen");
      await waitUntil(() => sN.eventConnections() > 0, 3000);
      rowsN.find((r) => r.id === id(4)).status = "canceled";
      sN.push("task_status", { task_id: id(4), data: { status: "canceled" } });
      if (!(await pillNIs("6"))) failures.push(`(n) the pill reads ${JSON.stringify(await pillN())} after a run with no row left, expected "6"`);
      await n.page.close();
    } finally {
      releaseN();
    }

    // ---- (o) one count request when a shown run leaves Processing ----------
    const rowsO = dataset();
    let countsO = 0;
    const sO = await startServer(rowsO, {}, async (req, res, { path }) => {
      if (path === "/api/tasks/count") countsO += 1;
      return false;
    });
    servers.push(sO);
    {
      const o = await openList(browser, sO.baseUrl);
      await o.page.waitForSelector(row(6), { timeout: 8000 });
      await o.page.waitForFunction(() => document.getElementById("tasks-count")?.textContent.trim() === "7", null, { timeout: 4000 });
      await waitUntil(() => sO.eventConnections() > 0, 3000);
      const before = countsO;
      rowsO.find((r) => r.id === id(0)).status = "completed";
      sO.push("task_status", { task_id: id(0), data: { status: "completed" } });
      await o.page.waitForFunction(() => document.getElementById("tasks-count")?.textContent.trim() === "6", null, { timeout: 4000 });
      // Nothing more is coming: a request still on its way would show as a second one.
      await o.page.waitForTimeout(400);
      if (countsO - before !== 1) failures.push(`(o) a shown run leaving Processing made ${countsO - before} count request(s), expected 1`);
      await o.page.close();
    }

    // ---- (p) an older count answer arriving last does not win ---------------
    let countsP = 0;
    let holdNextP = false;
    let releaseP;
    const gateP = new Promise((resolve) => { releaseP = resolve; });
    const sP = await startServer(dataset(), {}, async (req, res, { path }) => {
      if (path !== "/api/tasks/count") return false;
      countsP += 1;
      if (holdNextP) {
        // the count the test asks for first: slow, and stale
        holdNextP = false;
        await gateP;
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify({ total: 99 }));
        return true;
      }
      return false;
    });
    servers.push(sP);
    try {
      const pp = await openList(browser, sP.baseUrl);
      await pp.page.waitForFunction(() => document.getElementById("tasks-count")?.textContent.trim() === "7", null, { timeout: 4000 });
      await pp.page.waitForTimeout(300); // the initial load's own requests are done
      const askedP = countsP;
      holdNextP = true;
      await pp.page.evaluate(() => { void refreshTasksCount(state.taskPaging.epoch); }); // slow, stale
      if (!(await waitUntil(() => countsP > askedP, 3000))) failures.push("(p) setup: the held count request never arrived");
      // A different URL (the browser would otherwise queue an identical GET behind the held one).
      await pp.page.evaluate(() => { filterInputs.q.value = "x"; void refreshTasksCount(state.taskPaging.epoch); }); // fast, current
      if (!(await waitUntil(() => countsP > askedP + 1, 3000))) failures.push("(p) setup: the second count request never arrived");
      await pp.page.waitForTimeout(150);
      releaseP();
      await pp.page.waitForTimeout(300);
      const pill = await pp.page.$eval("#tasks-count", (el) => el.textContent.trim());
      if (pill !== "7") failures.push(`(p) the pill reads ${JSON.stringify(pill)} after a stale count answered last, expected "7"`);
      await pp.page.close();
    } finally {
      releaseP();
    }

    // ---- (l) a burst of clicks on the action is one action -----------------
    // The answer is held back, so the second click lands while the first POST
    // is in flight; once it settles the button works again.
    const rowsL = dataset();
    let resumePosts = 0;
    const sL = await startServer(rowsL, {}, async (req, res, { path }) => {
      if (req.method !== "POST" || path !== "/api/tasks/resume") return false;
      resumePosts += 1;
      await new Promise((r) => setTimeout(r, 600));
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ results: {} }));
      return true;
    });
    servers.push(sL);
    const l = await openList(browser, sL.baseUrl);
    await l.page.dblclick(`${row(1)} .list-row-action`);
    await l.page.waitForTimeout(1000); // the held answer lands, the row is re-read
    if (resumePosts !== 1) failures.push(`(l) a double click on Resume sent ${resumePosts} request(s), expected 1`);
    await l.page.click(`${row(1)} .list-row-action`);
    const second = await waitUntil(() => resumePosts === 2, 3000);
    if (!second) failures.push(`(l) after the first action settled, a click sent nothing more (${resumePosts} request(s) in all)`);
    if (l.errors.length) failures.push(`(l) page errors: ${l.errors.join(" | ")}`);
    await l.page.close();

    // ---- (m) a run gone without its event: the action's re-read drops it ----
    // Deleted (or cancelled) on its page while this tab missed the event: the
    // row still offers its action. The click's re-read is what learns it —
    // a 404 for a deleted run, a status outside Processing for a cancelled
    // one — and the row must leave instead of staying stale.
    const rowsM = dataset();
    const sM = await startServer(rowsM);
    servers.push(sM);
    const m = await openList(browser, sM.baseUrl);
    await m.page.waitForSelector(row(6), { timeout: 8000 });
    if (!(await m.page.$(row(4)))) failures.push("(m) setup: run 4's row is not on screen before its event");
    const pillM = () => m.page.$eval("#tasks-count", (el) => el.textContent.trim());
    const pillMIs = (want) => m.page
      .waitForFunction((w) => document.getElementById("tasks-count")?.textContent.trim() === w, want, { timeout: 4000 })
      .then(() => true, () => false);
    if (!(await pillMIs("7"))) failures.push(`(m) setup: the pill reads ${JSON.stringify(await pillM())}, expected "7"`);
    rowsM.splice(rowsM.findIndex((r) => r.id === id(1)), 1); // deleted elsewhere: reads 404
    const readsM = sM.reads.length;
    await m.page.click(`${row(1)} .list-row-action`); // Resume
    const left1 = await m.page.waitForFunction((sel) => !document.querySelector(sel), row(1), { timeout: 4000 }).then(() => true, () => false);
    if (!left1) failures.push("(m) a run whose re-read answered 404 kept its row");
    rowsM.find((r) => r.id === id(5)).status = "canceled"; // cancelled elsewhere
    await m.page.click(`${row(5)} .list-row-action`); // Pause
    const reread5 = await waitUntil(() => sM.reads.slice(readsM).includes(`/api/tasks/${id(5)}`), 3000);
    if (!reread5) failures.push("(m) setup: Pause on run 5 did not re-read it");
    const left5 = await m.page.waitForFunction((sel) => !document.querySelector(sel), row(5), { timeout: 4000 }).then(() => true, () => false);
    if (!left5) failures.push("(m) a run whose re-read says canceled kept its row");
    if (!(await pillMIs("5"))) failures.push(`(m) the pill reads ${JSON.stringify(await pillM())} after two rows left, expected "5"`);
    // Deleted on its page while this tab holds the stream: the delete's
    // `deleted` event takes the row off, and the run now reads 404.
    await waitUntil(() => sM.eventConnections() > 0, 3000);
    rowsM.splice(rowsM.findIndex((r) => r.id === id(4)), 1);
    sM.push("task_status", { task_id: id(4), data: { status: "deleted" } });
    const left4m = await m.page.waitForFunction((sel) => !document.querySelector(sel), row(4), { timeout: 4000 }).then(() => true, () => false);
    if (!left4m) failures.push("(m) a run deleted elsewhere kept its row after the delete's event");
    if (!(await pillMIs("4"))) failures.push(`(m) the pill reads ${JSON.stringify(await pillM())} after the deleted run left, expected "4"`);
    if (m.errors.length) failures.push(`(m) page errors: ${m.errors.join(" | ")}`);
    await m.page.close();

    // ---- (g) locale switch: labels follow, the icon stays ------------------
    const s2 = await startServer(dataset());
    servers.push(s2);
    const g = await openList(browser, s2.baseUrl);
    // en → ru → de; the menu stays open between the two clicks.
    await g.page.click("#header-menu-btn");
    await g.page.click("#locale-toggle-btn");
    await g.page.click("#locale-toggle-btn");
    const switched = await g.page.waitForFunction(() => document.documentElement.lang === "de", null, { timeout: 4000 })
      .then(() => true, () => false);
    if (!switched) failures.push("(g) setup: the locale never switched to de");
    const de = await g.page.evaluate((sels) => sels.map((s) => {
      const btn = document.querySelector(`${s} .list-row-action`);
      return btn ? { text: btn.textContent.trim(), svg: !!btn.querySelector("svg") } : null;
    }), [row(1), row(2)]);
    if (de[0]?.text !== "Fortsetzen") failures.push(`(g) in de the paused row's action reads ${JSON.stringify(de[0]?.text)}, expected "Fortsetzen"`);
    if (!de[0]?.svg) failures.push("(g) after the locale switch the action button lost its <svg>");
    if (de[1]?.text !== "Stimmen zuordnen (2)") failures.push(`(g) in de the awaiting row's action reads ${JSON.stringify(de[1]?.text)}, expected "Stimmen zuordnen (2)"`);
    if (g.errors.length) failures.push(`(g) page errors: ${g.errors.join(" | ")}`);
    await g.page.close();

    // ---- (h2) card-only events and the voice dialog on a row ---------------
    const rows3 = dataset();
    const s3 = await startServer(rows3);
    servers.push(s3);
    const h = await openList(browser, s3.baseUrl);
    // Events pushed before the page holds the stream are lost.
    if (!(await waitUntil(() => s3.eventConnections() > 0, 5000))) failures.push("(h2) setup: the event stream never opened");
    const t0 = id(0);
    s3.push("transcript_segment_text", { task_id: t0, data: { text: "hello there" } });
    s3.push("segment_summary_text", { task_id: t0, data: { text: "a note" } });
    s3.push("step", { task_id: t0, data: { name: "transcribe", status: "completed" } });
    s3.push("transcript_updated", { task_id: t0, data: {} });
    const r0 = rows3.find((r) => r.id === t0);
    Object.assign(r0, { status: "awaiting_input", awaiting_step: "match_speakers", unresolved_voices: 3 });
    s3.push("task_status", { task_id: t0, data: { status: "awaiting_input", awaiting_step: "match_speakers" } });
    const voices = await h.page.waitForFunction((sel) => document.querySelector(`${sel} .list-row-action`)?.textContent.trim() === "Resolve voices (3)", row(0), { timeout: 4000 }).then(() => true, () => false);
    if (!voices) failures.push(`(h2) after awaiting_input the action reads ${JSON.stringify(await actionText(h.page, 0))}, expected "Resolve voices (3)"`);
    if (h.errors.length) failures.push(`(h2) events on a row raised: ${h.errors.join(" | ")}`);
    const errCount = h.errors.length;
    await h.page.click(`${row(0)} .list-row-action`);
    const open = await h.page.waitForFunction(() => document.getElementById("voice-resolution-dialog")?.open, null, { timeout: 4000 }).then(() => true, () => false);
    if (!open) failures.push("(h2) 'Resolve voices' on a row did not open the voice dialog");
    else {
      await h.page.click("#voice-save");
      await waitUntil(() => s3.posts.includes(`/api/tasks/${t0}/speakers`), 3000);
      await h.page.waitForTimeout(500);
      if (!s3.posts.includes(`/api/tasks/${t0}/speakers`)) failures.push("(h2) saving the voice dialog sent nothing");
      if (h.errors.length > errCount) failures.push(`(h2) saving the voice dialog from a row raised: ${h.errors.slice(errCount).join(" | ")}`);
    }
    await h.page.close();

    // ---- empty list: a run started elsewhere appears ------------------------
    const rows4 = [task(99, 59, "completed")];
    const s4 = await startServer(rows4);
    servers.push(s4);
    const e = await browser.newPage({ viewport: { width: 1100, height: 800 } });
    await e.goto(s4.baseUrl, { waitUntil: "domcontentloaded" });
    const emptyText = await e.waitForFunction(() => { const el = document.getElementById("task-empty"); return el && !el.hidden ? el.textContent.trim() : ""; }, null, { timeout: 6000 }).then((v) => v.jsonValue(), () => "");
    if (emptyText !== "Nothing is being processed. Finished recordings are in the Library.") {
      failures.push(`(empty) the empty Processing list reads ${JSON.stringify(emptyText)}`);
    }
    await waitUntil(() => s4.eventConnections() > 0, 3000);
    const fresh = task(50, 58, "queued", { queue_position: 1 });
    rows4.push(fresh);
    s4.push("task_status", { task_id: fresh.id, data: { status: "queued" } });
    const appeared = await e.waitForFunction((sel) => !!document.querySelector(sel), `#task-list [data-task-id="${fresh.id}"]`, { timeout: 4000 }).then(() => true, () => false);
    if (!appeared) failures.push("(empty) a run queued from elsewhere did not appear on the empty list");
    if (await e.$eval("#task-empty", (el) => !el.hidden)) failures.push("(empty) #task-empty still shows next to the new row");
    const pill = await e.waitForFunction(() => document.getElementById("tasks-count")?.textContent.trim() === "1", null, { timeout: 3000 })
      .then(() => "1", async () => e.$eval("#tasks-count", (el) => el.textContent.trim()).catch(() => null));
    if (pill !== "1") failures.push(`(empty) the count pill reads ${JSON.stringify(pill)} after the row came in, expected "1"`);
    await e.close();

    // ---- (h4) a run that enters and moves on at once ------------------------
    // `queued` then `running` arrive back to back; each starts a read of the
    // task. The first read (taken while it was queued) answers first and puts
    // the row in; the second finds the row there and is dropped; the
    // `running` event already passed with no row to patch. The row must still
    // end up running.
    const rows7 = [task(98, 30, "completed")];
    const quick = task(51, 58, "queued", { queue_position: 1 });
    let quickReads = 0;
    const s7 = await startServer(rows7, {}, async (req, res, { path }) => {
      if (req.method !== "GET" || path !== `/api/tasks/${quick.id}`) return false;
      quickReads += 1;
      const snapshot = JSON.stringify(quick);
      const delay = quickReads === 1 ? 300 : quickReads === 2 ? 900 : 0;
      await new Promise((r) => setTimeout(r, delay));
      res.setHeader("Content-Type", "application/json");
      res.end(snapshot);
      return true;
    });
    servers.push(s7);
    const q7 = await browser.newPage({ viewport: { width: 1100, height: 800 } });
    await q7.goto(s7.baseUrl, { waitUntil: "domcontentloaded" });
    await q7.waitForFunction(() => document.getElementById("task-empty")?.hidden === false, null, { timeout: 6000 })
      .then(() => true, () => failures.push("(h4) setup: the empty list never showed"));
    await waitUntil(() => s7.eventConnections() > 0, 3000);
    rows7.push(quick);
    s7.push("task_status", { task_id: quick.id, data: { status: "queued" } });
    await waitUntil(() => quickReads >= 1, 2000);
    quick.status = "running";
    quick.queue_position = null;
    s7.push("task_status", { task_id: quick.id, data: { status: "running" } });
    const running = await q7.waitForFunction(
      (sel) => document.querySelector(sel)?.classList.contains("status-running"),
      `#task-list [data-task-id="${quick.id}"]`, { timeout: 5000 },
    ).then(() => true, () => false);
    if (!running) {
      const cls = await q7.$eval(`#task-list [data-task-id="${quick.id}"]`, (el) => el.className).catch(() => "no row");
      failures.push(`(h4) a run that went queued → running at once is stuck at ${JSON.stringify(cls)}`);
    }
    await q7.close();

    // ---- (i) phone width, (j) dark theme ------------------------------------
    const s5 = await startServer(dataset());
    servers.push(s5);
    const phone = await openList(browser, s5.baseUrl, { viewport: { width: 375, height: 800 } });
    const sw = await phone.page.evaluate(() => document.documentElement.scrollWidth);
    if (sw > 375) failures.push(`(i) at 375px the page scrolls sideways (scrollWidth ${sw})`);
    await phone.page.close();
    const dark = await openList(browser, s5.baseUrl, { init: () => localStorage.setItem("vts_theme", "dark") });
    const theme = await dark.page.evaluate(() => document.documentElement.dataset.theme || "");
    if (theme !== "dark") failures.push(`(j) setup: data-theme is ${JSON.stringify(theme)}, expected "dark"`);
    for (const n of [0, 2]) {
      const ratio = await dark.page.evaluate(contrastScript, `${row(n)} .list-row-state`);
      if (ratio === null) failures.push(`(j) run ${n} has no line-2 text to measure`);
      else if (ratio < 4.5) failures.push(`(j) dark theme: run ${n}'s line 2 contrast is ${ratio}, expected at least 4.5`);
    }
    await dark.page.close();
  } finally {
    await browser.close();
    servers.forEach((s) => s.close());
  }
  return failures;
}
