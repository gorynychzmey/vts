// The Processing and Library lists treat a recording's runs as one (vts-6ybt,
// spec decisions 1, 2, 7 and 19). A rerun is a new task of the same
// recording; every task_status event names the run's recording
// (data.recording_id).
//
// Library (one row per recording, repainted in place, never a second row and
// never the "new recordings" banner for a run of a shown recording):
//  a. A rerun started elsewhere: the row says "processing"; it completes: the
//     row is New again and the note goes.
//  a2. A rerun cancelled (its run deleted, the previous version restored):
//     the row repaints from the recording the event names, although the run
//     itself can no longer be looked up.
//  a3. A rerun that fails is parked: the content is the previous version, the
//     note says the reprocessing failed — not "incomplete". Retry from its
//     Processing row: the server announces the run queued at once (the
//     worker has not picked it up), and the Library row says "processing"
//     again without waiting for the worker.
//  a4. An event without recording_id, for a run on neither of the row's
//     attributes (an older run): the lookup by run repaints that row.
// Processing (one row per recording):
//  b. A new run's row replaces the old failed row of the same recording,
//     even though the new run is newer than the top row (no banner).
// New:
//  c. Opening a row whose newest run failed (parked) leaves New: the page
//     does not mark it seen while that run waits in Processing.
//  d. At 375 px, in en, ru and de, the failed note is shown whole, the page
//     does not scroll sideways, and the lead (cut, the note never is) still
//     shows the date and the duration.
//
// The stub plays the server's rules: a lookup by task_id finds the recording
// of ANY of its runs; a lookup by recording_id finds the recording.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";
import { recording } from "../library-live-stub.mjs";

export const name = "lists-follow-rerun";

const id = (prefix, n) => `${prefix}-7777-4000-8000-${String(n).padStart(12, "0")}`;
const RA = id("aaaaaaaa", 1);
const RB = id("aaaaaaaa", 2);
const RC = id("aaaaaaaa", 3);
const RUN = (n) => id("bbbbbbbb", n);
const RF = id("cccccccc", 1);
const RO = id("cccccccc", 2);
const FAILED_F = id("dddddddd", 1);
const NEW_F = id("dddddddd", 2);
const OTHER = id("dddddddd", 3);

const FAILED_NOTE = "reprocessing failed";

function rec(recId, sourceRun, listedAt, title, extra = {}) {
  return {
    ...recording(recId, sourceRun, listedAt, title),
    speaker_names: [], seen_at: "2026-12-01T00:00:00Z",
    newest_run: { id: sourceRun, status: "completed" },
    ...extra,
  };
}

const ts = (sec) => `2026-12-14T12:00:${String(sec).padStart(2, "0")}.000000+00:00`;

function task(taskId, recId, sec, status, extra = {}) {
  return {
    id: taskId, recording_id: recId, source_url: `https://example.com/${taskId}`,
    source_title: `Run ${taskId.slice(0, 4)}`, status, awaiting_step: null, unresolved_voices: null,
    queue: null, queue_position: null, transcript_path: null, summary_path: null,
    media_path: null, error_message: status === "failed" ? "boom" : null, failure_code: null,
    options: { transcript: true }, steps: [], tags: [],
    capabilities: { can_restart_summary: false, can_restart_final_summary: false, can_resolve_speakers: false },
    created_at: ts(sec), updated_at: ts(sec),
    progress: { transcribe: { current: 0, total: 0 }, summary: { current: 0, total: 0 } },
    stats: {}, ...extra,
  };
}

function newestFirst(a, b, key) {
  if (a[key] !== b[key]) return a[key] < b[key] ? 1 : -1;
  return a.id < b.id ? 1 : -1;
}

async function startServer(s) {
  const lookups = [];
  const lists = [];
  const stub = await startRecordServer({
    api: {
      "/api/status-config": { status_flags: STATUS_FLAGS, tasks_page_size: 10 },
      "/api/speakers": [],
      "/api/delivery-adapters": { adapters: [] },
      "/api/delivery-credentials": [],
      "/api/delivery-targets": [],
      "/api/presets": [],
      "/api/me/default_preset": {},
    },
    onRequest(req, res, { path, query }) {
      const q = new URLSearchParams(query);
      const json = (body) => { res.setHeader("Content-Type", "application/json"); res.end(JSON.stringify(body)); return true; };
      if (req.method === "POST" && path === "/api/tasks/resume" && s.onResume) {
        let body = "";
        req.on("data", (chunk) => { body += chunk; });
        req.on("end", () => json(s.onResume(JSON.parse(body || "{}").task_ids || [], stub)));
        return true;
      }
      if (req.method !== "GET") return false;
      if (path === "/api/recordings") {
        const taskIds = q.getAll("task_id");
        const recIds = q.getAll("recording_id");
        let items = s.library.slice().sort((a, b) => newestFirst(a, b, "listed_at"));
        if (taskIds.length || recIds.length) {
          lookups.push(q);
          items = items.filter((r) => recIds.includes(r.id) || (s.runsOf[r.id] || []).some((t) => taskIds.includes(t)));
        } else {
          lists.push(q);
        }
        if (q.get("only_new") === "true") items = items.filter((r) => !r.seen_at);
        return json({ items: items.slice(0, Number(q.get("limit") || 50)), total: items.length });
      }
      const one = /^\/api\/recordings\/([^/]+)$/.exec(path);
      if (one) {
        const found = s.library.find((r) => r.id === one[1]);
        if (found) return json(found);
      }
      if (path === "/api/tasks") {
        const pool = s.tasks.filter((t) => q.get("view") !== "processing" || STATUS_FLAGS[t.status].in_processing)
          .sort((a, b) => newestFirst(a, b, "created_at"));
        return json(pool.slice(0, Number(q.get("limit") || 10)));
      }
      if (path === "/api/tasks/count") return json({ total: s.tasks.filter((t) => STATUS_FLAGS[t.status].in_processing).length });
      if (path === "/api/tasks/queue-positions") return json({});
      const m = /^\/api\/tasks\/([^/]+)$/.exec(path);
      if (m) {
        const found = s.tasks.find((t) => t.id === m[1]);
        if (found) return json(found);
      }
      return false;
    },
  });
  return { ...stub, lookups, lists };
}

async function openPage(browser, baseUrl) {
  const page = await browser.newPage({ viewport: { width: 1100, height: 800 }, timezoneId: "UTC" });
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  page.on("console", (m) => {
    if (m.type() === "error" && !m.text().includes("EventSource") && !m.text().startsWith("Failed to load resource")) {
      errors.push("console.error: " + m.text());
    }
  });
  page.on("popup", (p) => { void p.close(); });
  await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
  return { page, errors };
}

const libRow = (recId) => `#library-list [data-recording-id="${recId}"]`;

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const browser = await launch();
  const servers = [];
  try {
    // ---- Library ------------------------------------------------------------
    const s = {
      library: [
        rec(RA, RUN(1), "2026-12-10T10:00:00Z", "Talk A"),
        // A rerun of B failed and is parked: B shows run 1's version.
        rec(RB, RUN(11), "2026-12-09T10:00:00Z", "Talk B", {
          seen_at: null, newest_run: { id: RUN(12), status: "failed", parked: true },
          speaker_names: ["Anna Petrovna", "Boris Nikolaevich", "Clara"],
          tags: [{ id: 1, name: "meeting" }, { id: 2, name: "quarterly" }],
        }),
        rec(RC, RUN(21), "2026-12-08T10:00:00Z", "Talk C", { seen_at: null }),
      ],
      runsOf: { [RA]: [RUN(1)], [RB]: [RUN(11), RUN(12)], [RC]: [RUN(21)] },
      tasks: [],
    };
    const setA = (fields) => { s.library[0] = { ...s.library[0], ...fields }; };
    const srv = await startServer(s);
    servers.push(srv);
    const { page, errors } = await openPage(browser, srv.baseUrl);
    await page.waitForSelector("#main-tab-library", { timeout: 8000 });
    await page.click("#main-tab-library");
    if (!(await page.waitForSelector(libRow(RC), { timeout: 8000 }).then(() => true, () => false))) {
      throw new Error("setup: the library never showed its three recordings");
    }
    if (!(await waitUntil(() => srv.eventConnections() > 0, 5000))) throw new Error("setup: no event stream");
    const push = (type, payload) => waitUntil(() => srv.push(type, payload), 5000);
    const status = (taskId, st, recId) => push("task_status", {
      task_id: taskId, data: recId === undefined ? { status: st } : { status: st, recording_id: recId },
    });
    const rowState = (recId) => page.evaluate((sel) => {
      const rows = document.querySelectorAll(sel);
      const el = rows[0];
      const chip = el?.querySelector(".list-row-new");
      return {
        count: rows.length,
        marker: el?.dataset.marker || null,
        source: el?.dataset.sourceTaskId || null,
        newest: el?.dataset.newestRunId || null,
        title: el?.querySelector(".list-row-title")?.textContent || null,
        note: el?.querySelector(".list-row-meta-note")?.textContent.replace(/^ · /, "") || null,
        isNew: Boolean(chip && !chip.hidden),
        banner: document.getElementById("new-recordings-banner")?.hidden === false,
        rows: document.querySelectorAll("#library-list > .task").length,
      };
    }, libRow(recId));
    const until = (pred, arg, ms = 5000) => page.waitForFunction(pred, arg, { timeout: ms }).then(() => true, () => false);
    const noteIs = (recId, want) => until(([sel, w]) => {
      const note = document.querySelector(sel)?.querySelector(".list-row-meta-note");
      const text = note ? note.textContent.replace(/^ · /, "") : null;
      return text === w;
    }, [libRow(recId), want]);
    const describe = async (recId) => JSON.stringify(await rowState(recId));

    // The parked failed rerun of B, as loaded: the previous version's row,
    // the failed run on data-newest-run-id, the note says what happened.
    {
      const b = await rowState(RB);
      if (b.note !== FAILED_NOTE) fail(`a3: B's note reads ${JSON.stringify(b.note)}, expected ${JSON.stringify(FAILED_NOTE)}`);
      if (b.newest !== RUN(12)) fail(`a3: B carries data-newest-run-id=${b.newest}, expected ${RUN(12)}`);
      if (b.source !== RUN(11)) fail(`a3: B carries data-source-task-id=${b.source}, expected ${RUN(11)}`);
    }
    await page.evaluate((sel) => { document.querySelector(sel).dataset.marker = "kept"; }, libRow(RA));
    const loadsBefore = srv.lists.length;

    // a. A rerun of A starts elsewhere, runs, completes.
    s.runsOf[RA].push(RUN(2));
    setA({ source_task_id: RUN(2), state: "processing", newest_run: { id: RUN(2), status: "queued" } });
    await status(RUN(2), "queued", RA);
    if (!(await noteIs(RA, "processing"))) fail(`a: the row does not say "processing" for the rerun: ${await describe(RA)}`);
    {
      const a = await rowState(RA);
      if (a.newest !== RUN(2)) fail(`a: data-newest-run-id=${a.newest}, expected ${RUN(2)}`);
      if (a.count !== 1 || a.rows !== 3) fail(`a: ${a.count} rows for A, ${a.rows} rows in all; expected 1 and 3`);
      if (a.marker !== "kept") fail("a: A's row was rebuilt instead of repainted");
      if (a.banner) fail("a: a run of a shown recording raised the new-recordings banner");
    }
    setA({ newest_run: { id: RUN(2), status: "running" } });
    await status(RUN(2), "running", RA);
    setA({ state: "complete", seen_at: null, newest_run: { id: RUN(2), status: "completed" } });
    await status(RUN(2), "completed", RA);
    if (!(await until((sel) => {
      const el = document.querySelector(sel);
      const chip = el?.querySelector(".list-row-new");
      return Boolean(chip && !chip.hidden) && !el.querySelector(".list-row-meta-note");
    }, libRow(RA)))) fail(`a: after the rerun completed the row is not New without a note: ${await describe(RA)}`);
    {
      const a = await rowState(RA);
      if (a.count !== 1 || a.rows !== 3 || a.banner || a.marker !== "kept") fail(`a: after completion: ${JSON.stringify(a)}`);
    }

    // a2. A rerun of A starts and is cancelled: its run is gone, the previous
    // version is back.
    s.runsOf[RA].push(RUN(3));
    setA({ source_task_id: RUN(3), state: "processing", newest_run: { id: RUN(3), status: "queued" } });
    await status(RUN(3), "queued", RA);
    if (!(await noteIs(RA, "processing"))) fail(`a2: the row does not say "processing" for the rerun: ${await describe(RA)}`);
    s.runsOf[RA] = s.runsOf[RA].filter((r) => r !== RUN(3));
    setA({ source_task_id: RUN(2), state: "complete", newest_run: { id: RUN(2), status: "completed" } });
    await status(RUN(3), "deleted", RA);
    if (!(await until((sel) => {
      const el = document.querySelector(sel);
      return Boolean(el) && !el.querySelector(".list-row-meta-note");
    }, libRow(RA)))) {
      fail(`a2: the cancelled rerun's row still says ${await describe(RA)}`);
    }

    // a3. A rerun of A fails and is parked.
    s.runsOf[RA].push(RUN(4));
    s.tasks = [task(RUN(4), RA, 40, "queued")];
    setA({ source_task_id: RUN(4), state: "processing", newest_run: { id: RUN(4), status: "queued" } });
    await status(RUN(4), "queued", RA);
    if (!(await noteIs(RA, "processing"))) fail(`a3: the row does not say "processing" for the rerun: ${await describe(RA)}`);
    s.tasks = [task(RUN(4), RA, 40, "failed")];
    setA({ source_task_id: RUN(2), state: "complete", newest_run: { id: RUN(4), status: "failed", parked: true } });
    await status(RUN(4), "failed", RA);
    if (!(await noteIs(RA, FAILED_NOTE))) fail(`a3: the parked rerun's row reads ${await describe(RA)}, expected the note ${JSON.stringify(FAILED_NOTE)}`);
    {
      const a = await rowState(RA);
      if (a.source !== RUN(2) || a.newest !== RUN(4)) fail(`a3: source/newest = ${a.source}/${a.newest}, expected ${RUN(2)}/${RUN(4)}`);
    }
    // Retry, from the parked run's Processing row in this tab. The server
    // (POST /api/tasks/resume) puts the partial version back, points the
    // recording at the run and announces it queued; no worker event follows.
    s.onResume = (ids, stub) => {
      s.tasks = [task(RUN(4), RA, 40, "queued")];
      setA({ source_task_id: RUN(4), state: "processing", newest_run: { id: RUN(4), status: "queued" } });
      stub.push("task_status", { task_id: RUN(4), data: { status: "queued", recording_id: RA } });
      return { results: Object.fromEntries(ids.map((i) => [i, "queued"])) };
    };
    await page.click("#main-tab-tasks");
    const retry = `#task-list [data-task-id="${RUN(4)}"] .list-row-action`;
    if (!(await page.waitForSelector(retry, { state: "visible", timeout: 5000 }).then(() => true, () => false))) {
      fail(`a3: the parked run has no Retry in Processing: ${JSON.stringify(await page.$$eval("#task-list > .task", (els) => els.map((e) => e.dataset.taskId)))}`);
    } else {
      await page.click(retry);
    }
    await page.click("#main-tab-library");
    if (!(await noteIs(RA, "processing"))) fail(`a3: after Retry the row still reads ${await describe(RA)}, expected "processing"`);
    {
      const a = await rowState(RA);
      if (a.source !== RUN(4) || a.newest !== RUN(4) || a.count !== 1 || a.marker !== "kept") fail(`a3: after Retry: ${JSON.stringify(a)}`);
    }

    // a4. An older payload (no recording_id) for run 1 of A, which is on
    // neither attribute: looked up by the run, and A's row repaints.
    setA({ title: "Talk A renamed" });
    const lookupsBefore = srv.lookups.length;
    await status(RUN(1), "completed");
    if (!(await until((sel) => document.querySelector(sel)?.querySelector(".list-row-title")?.textContent === "Talk A renamed", libRow(RA)))) {
      fail(`a4: an event for an older run of A did not repaint A's row: ${await describe(RA)}`);
    }
    if (!srv.lookups.slice(lookupsBefore).some((q) => q.getAll("task_id").includes(RUN(1)))) fail("a4: no lookup by the run");
    {
      const a = await rowState(RA);
      if (a.count !== 1 || a.rows !== 3 || a.banner) fail(`a4: ${JSON.stringify(a)}`);
    }
    if (srv.lists.length !== loadsBefore) fail(`the library list was loaded ${srv.lists.length - loadsBefore} more times; rows repaint in place`);

    // a5. A failed run that parked nothing (a first run, the recording's
    // pointer lost) is newest and is not the pointer: the server says it is
    // not parked, and the row reads incomplete, not a failed reprocessing.
    s.tasks = [task(RUN(4), RA, 40, "failed")];
    setA({ source_task_id: null, state: "incomplete", newest_run: { id: RUN(4), status: "failed", parked: false } });
    await status(RUN(4), "failed", RA);
    if (!(await noteIs(RA, "incomplete"))) fail(`a5: a failed run that is no parked rerun reads ${await describe(RA)}, expected "incomplete"`);

    // c. Open B (its newest run failed, parked), then C (an ordinary New
    // row): C's New goes once its click is handled; B's stays.
    await page.click(`${libRow(RB)} .list-row-link`);
    await page.click(`${libRow(RC)} .list-row-link`);
    if (!(await until((sel) => document.querySelector(sel)?.querySelector(".list-row-new")?.hidden === true, libRow(RC)))) {
      fail(`c: opening an ordinary New row kept its chip — c proves nothing: ${await describe(RC)}`);
    }
    if (!(await rowState(RB)).isNew) fail(`c: opening a recording whose newest run failed dropped its New: ${await describe(RB)}`);

    if (errors.length) fail(`library page errors: ${errors.join(" | ")}`);
    await page.close();

    // d. Phone width, every locale.
    const NOTES = { en: FAILED_NOTE, ru: "ошибка повторной обработки", de: "Neuverarbeitung fehlgeschlagen" };
    for (const [locale, want] of Object.entries(NOTES)) {
      const phone = await browser.newPage({ viewport: { width: 375, height: 800 } });
      await phone.addInitScript((l) => { try { localStorage.setItem("vts_locale", l); } catch {} }, locale);
      await phone.goto(srv.baseUrl, { waitUntil: "domcontentloaded" });
      await phone.waitForSelector("#main-tab-library", { timeout: 8000 });
      await phone.click("#main-tab-library");
      await phone.waitForSelector(`${libRow(RB)} .list-row-meta-note`, { timeout: 8000 });
      const m = await phone.evaluate((sel) => {
        const row = document.querySelector(sel);
        const note = row.querySelector(".list-row-meta-note");
        const meta = row.querySelector(".list-row-meta");
        return {
          text: note.textContent.replace(/^ · /, ""),
          overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          leadWidth: Math.round(row.querySelector(".list-row-meta-lead").getBoundingClientRect().width),
          leadNeeds: Math.round(row.querySelector(".list-row-meta-lead").scrollWidth),
          leadText: row.querySelector(".list-row-meta-lead").textContent,
          // What a glance needs from the lead: the date and the duration.
          leadMin: (() => {
            const lead = row.querySelector(".list-row-meta-lead");
            const probe = lead.cloneNode(false);
            probe.textContent = lead.textContent.split(" · ").slice(0, 2).join(" · ");
            Object.assign(probe.style, { position: "absolute", visibility: "hidden", width: "auto", maxWidth: "none", overflow: "visible" });
            lead.parentElement.appendChild(probe);
            const w = Math.ceil(probe.getBoundingClientRect().width);
            probe.remove();
            return w;
          })(),
          noteLeft: Math.round(note.getBoundingClientRect().left),
          metaLeft: Math.round(meta.getBoundingClientRect().left),
          noteRight: Math.round(note.getBoundingClientRect().right),
          metaRight: Math.round(meta.getBoundingClientRect().right),
          rowRight: Math.round(row.getBoundingClientRect().right),
        };
      }, libRow(RB));
      if (m.text !== want) fail(`d (${locale}): the note reads ${JSON.stringify(m.text)}, expected ${JSON.stringify(want)}`);
      if (m.overflow > 0) fail(`d (${locale}): at 375 px the page scrolls ${m.overflow}px sideways`);
      // The note never shrinks; the lead does, but the restored version's
      // date and duration stay readable.
      if (m.leadWidth < m.leadMin) fail(`d (${locale}): the note leaves the lead ${m.leadWidth}px, the date and duration need ${m.leadMin}px: ${JSON.stringify(m.leadText)}`);
      if (m.noteLeft < m.metaLeft || m.noteRight > m.metaRight || m.noteRight > m.rowRight) fail(`d (${locale}): the note is cut: ${JSON.stringify(m)}`);
      await phone.close();
    }

    // ---- Processing ---------------------------------------------------------
    const p = {
      library: [], runsOf: {},
      tasks: [task(OTHER, RO, 20, "running"), task(FAILED_F, RF, 10, "failed")],
    };
    const srv2 = await startServer(p);
    servers.push(srv2);
    const proc = await openPage(browser, srv2.baseUrl);
    const rowIds = () => proc.page.$$eval("#task-list > .task", (els) => els.map((el) => [el.dataset.taskId, el.dataset.recordingId]));
    if (!(await proc.page.waitForSelector(`#task-list [data-task-id="${FAILED_F}"]`, { timeout: 8000 }).then(() => true, () => false))) {
      throw new Error("setup: the Processing list never showed the failed run");
    }
    if (!(await waitUntil(() => srv2.eventConnections() > 0, 5000))) throw new Error("setup: no event stream on Processing");
    {
      const ids = await rowIds();
      if (JSON.stringify(ids) !== JSON.stringify([[OTHER, RO], [FAILED_F, RF]])) fail(`b: rows carry ${JSON.stringify(ids)}, expected run and recording ids`);
    }
    // A new run of F, newer than every row; the failed run's own removal was
    // never heard (no event for it).
    p.tasks = [task(NEW_F, RF, 30, "queued"), task(OTHER, RO, 20, "running")];
    await waitUntil(() => srv2.push("task_status", { task_id: NEW_F, data: { status: "queued", recording_id: RF } }), 5000);
    const replaced = await proc.page.waitForFunction(([newId, oldId]) => Boolean(document.querySelector(`#task-list [data-task-id="${newId}"]`))
      && !document.querySelector(`#task-list [data-task-id="${oldId}"]`), [NEW_F, FAILED_F], { timeout: 5000 }).then(() => true, () => false);
    const after = await rowIds();
    if (!replaced) fail(`b: the new run's row did not replace the failed one: ${JSON.stringify(after)}`);
    if (JSON.stringify(after) !== JSON.stringify([[NEW_F, RF], [OTHER, RO]])) fail(`b: rows are ${JSON.stringify(after)}, expected the new run on top and one row per recording`);
    const banner = await proc.page.evaluate(() => document.getElementById("new-tasks-banner")?.hidden === false);
    if (banner) fail("b: a new run of a shown recording raised the new-tasks banner");
    if (proc.errors.length) fail(`processing page errors: ${proc.errors.join(" | ")}`);
    await proc.page.close();
  } catch (err) {
    fail(String(err && err.message ? err.message : err));
  } finally {
    await browser.close();
    for (const srv of servers) srv.close();
  }
  return failures;
}
