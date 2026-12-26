// The Processing list when answers and events cross (vts-6ybt, the night
// review's findings). Every list request pages by cursor as the endpoint
// does, and an answer can be held until the scenario releases it.
//
//  a. (vts-zswz) After Resume the row is re-read; the worker's "running"
//     arrives while that read is on its way. The older answer ("queued")
//     does not put the row back.
//  b. (vts-6tlj) A run counted in the "New runs" banner that leaves
//     Processing, or is deleted, is taken out of the count; at 0 the banner
//     goes. So is one that leaves while it is being looked up. One announced
//     while the banner's own load is under way stays announced.
//  c. (vts-0234) A rerun of a recording on screen, while a newer run waits in
//     the banner: the recording's old row goes and the rerun joins the
//     banner, whose click brings both. When that row was the only one, the
//     list loads again and shows both. With pages still to load, the rerun
//     goes to the banner too.
//  d. (vts-0pcz) Without /api/status-config no status event takes a row off;
//     the load is tried again, and then the row's action shows and the runs
//     that finished meanwhile go.
//  e. (vts-0pcz) A re-read after a reconnect that comes back after the
//     filter changed is dropped; so is one older than a status event.
//  f. A Resume or Retry the server did not carry out says why, in en, ru and
//     de, and fits a 375 px screen; a queued one says nothing.
//  g. (vts-li5u) A run created here goes on top while the banner announces
//     runs from elsewhere: its click still brings every one of them, page by
//     page, in the list's order.
//  h. (vts-li5u) More new runs than a page came while the stream was down:
//     all of them are shown after the reconnect. When a page of them cannot
//     be read, the banner offers them instead.
//  i. (vts-i340) Under a filter the banner announces only runs its click
//     will bring: name, source, tags and days are judged as the server does.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

export const name = "processing-list-races";

const id = (n) => `${String(n).padStart(8, "0")}-8888-4000-8000-000000000000`;
const recId = (n) => `${String(n).padStart(8, "0")}-9999-4000-8000-000000000000`;
const ts = (sec) => `2026-12-14T12:${String(Math.floor(sec / 60)).padStart(2, "0")}:${String(sec % 60).padStart(2, "0")}.000000+00:00`;

function task(n, sec, status, rec = n) {
  return {
    id: id(n), recording_id: recId(rec), source_url: `https://example.com/v${n}`,
    source_title: `Run ${n}`, status, awaiting_step: null, unresolved_voices: null,
    queue: null, queue_position: null, transcript_path: null, summary_path: null,
    media_path: null, error_message: status === "failed" ? "boom" : null, failure_code: null,
    options: { transcript: true }, steps: [], tags: [],
    capabilities: { can_resolve_speakers: false },
    created_at: ts(sec), updated_at: ts(sec),
    progress: { transcribe: { current: 0, total: 0 }, summary: { current: 0, total: 0 } }, stats: {},
  };
}

function listAnswer(rows, q, page) {
  let pool = rows.filter((r) => STATUS_FLAGS[r.status].in_processing);
  const has = (text) => text.toLowerCase().includes(q.get("q").toLowerCase());
  if (q.get("q")) pool = pool.filter((r) => has(r.source_title) || has(r.source_url));
  if (q.get("source_type")) pool = pool.filter((r) => r.source_url.startsWith("file://") === (q.get("source_type") === "file"));
  for (const tag of q.getAll("tag")) pool = pool.filter((r) => r.tags.some((one) => one.name === tag));
  // A time without a zone is UTC to the server.
  const at = (text) => Date.parse(/(Z|[+-]\d\d:\d\d)$/.test(text) ? text : `${text}Z`);
  if (q.get("created_from")) pool = pool.filter((r) => at(r.created_at) >= at(q.get("created_from")));
  if (q.get("created_to")) pool = pool.filter((r) => at(r.created_at) <= at(q.get("created_to")));
  const older = (a, b) => a[0] < b[0] || (a[0] === b[0] && a[1] < b[1]);
  const key = (r) => [r.created_at, r.id];
  pool = pool.slice().sort((a, b) => (older(key(a), key(b)) ? 1 : -1));
  if (q.get("before_ts")) pool = pool.filter((r) => older(key(r), [q.get("before_ts"), q.get("before_id")]));
  if (q.get("after_ts")) {
    pool = pool.filter((r) => older([q.get("after_ts"), q.get("after_id")], key(r)));
    if (q.get("order") === "asc") pool.reverse();
  }
  return pool.slice(0, Number(q.get("limit") || page));
}

// s: {rows, page, config: () => [status, body], resume: (ids) => [status, body],
//     create: () => task, broken: (query) => the list request fails}
async function startServer(s) {
  const page = s.page || 10;
  const held = []; // {path, release()}: requests `s.hold(path, q)` stopped
  const stub = await startRecordServer({
    api: {
      "/api/speakers": [], "/api/delivery-adapters": { adapters: [] }, "/api/delivery-credentials": [],
      "/api/delivery-targets": [], "/api/presets": [], "/api/me/default_preset": {}, "/api/tags": [],
    },
    async onRequest(req, res, { path, query }) {
      const q = new URLSearchParams(query);
      const json = (body, status = 200) => {
        res.statusCode = status;
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify(body));
        return true;
      };
      // The answer is worked out when the request arrives, as a server that
      // read its rows and was slow to answer.
      const answer = (body, status) => {
        if (s.hold && s.hold(path, q)) {
          const text = JSON.parse(JSON.stringify(body));
          held.push({ path, release: () => json(text, status) });
          return true;
        }
        return json(body, status);
      };
      if (path === "/api/status-config") {
        const [status, body] = s.config ? s.config() : [200, { status_flags: STATUS_FLAGS, tasks_page_size: page }];
        return json(body, status);
      }
      if (req.method === "POST" && path === "/api/tasks/resume") {
        let text = "";
        for await (const chunk of req) text += chunk;
        const [status, body] = s.resume(JSON.parse(text).task_ids);
        return json(body, status);
      }
      if (req.method === "POST" && path === "/api/tasks" && s.create) return json(s.create());
      if (req.method !== "GET") return false;
      if (path === "/api/tags" && s.tags) return json(s.tags);
      if (path === "/api/tasks" && s.broken && s.broken(q)) return json({ detail: "boom" }, 500);
      if (path === "/api/tasks") return answer(listAnswer(s.rows, q, page));
      if (path === "/api/tasks/count") return json({ total: listAnswer(s.rows, new URLSearchParams({ limit: "999" }), page).length });
      if (path === "/api/tasks/queue-positions") return json({});
      const one = /^\/api\/tasks\/([^/]+)$/.exec(path);
      if (one) {
        const found = s.rows.find((r) => r.id === one[1]);
        if (found) return answer(found);
      }
      return false;
    },
  });
  return { ...stub, held };
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const browser = await launch();
  const servers = [];

  async function open(s, { rows, viewport = { width: 1100, height: 900 }, locale = "en", clock = false, filters = null, timezoneId = "UTC" } = {}) {
    const srv = await startServer(s);
    servers.push(srv);
    const page = await browser.newPage({ viewport, timezoneId });
    page.setDefaultTimeout(5000);
    if (clock) await page.clock.install();
    const errors = [];
    page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    await page.addInitScript((l) => { try { localStorage.setItem("vts_locale", l); } catch {} }, locale);
    if (filters) await page.addInitScript((f) => { try { sessionStorage.setItem("vts.taskFilters", JSON.stringify(f)); } catch {} }, filters);
    await page.goto(srv.baseUrl, { waitUntil: "domcontentloaded" });
    if (!(await until(page, (n) => document.querySelectorAll("#task-list > .task").length === n, rows))) {
      throw new Error(`the list never showed ${rows} rows`);
    }
    if (!(await waitUntil(() => srv.eventConnections() > 0, 5000))) throw new Error("no event stream");
    const push = (n, status, rec = n) => srv.push("task_status", { task_id: id(n), data: { status, recording_id: recId(rec) } });
    return { srv, page, errors, push };
  }
  const until = (page, pred, arg, ms = 5000) => page.waitForFunction(pred, arg, { timeout: ms, polling: 50 }).then(() => true, () => false);
  const rowIds = (page) => page.$$eval("#task-list > .task", (els) => els.map((el) => el.dataset.taskId));
  const rowsAre = async (page, label, want) => {
    const ids = want.map(id);
    if (!(await until(page, (w) => JSON.stringify([...document.querySelectorAll("#task-list > .task")].map((el) => el.dataset.taskId)) === JSON.stringify(w), ids, 3000))) {
      fail(`${label}: the list shows ${JSON.stringify((await rowIds(page)).map((x) => Number(x.slice(0, 8))))}, expected ${JSON.stringify(want)}`);
    }
  };
  // The banner's count text, null when it is hidden.
  const bannerIs = async (page, label, want) => {
    const read = () => {
      const b = document.getElementById("new-tasks-banner");
      return b.hidden ? null : document.getElementById("new-tasks-count").textContent.trim();
    };
    if (!(await until(page, (w) => {
      const b = document.getElementById("new-tasks-banner");
      return (b.hidden ? null : document.getElementById("new-tasks-count").textContent.trim()) === w;
    }, want, 3000))) fail(`${label}: the banner reads ${JSON.stringify(await page.evaluate(read))}, expected ${JSON.stringify(want)}`);
  };
  const statusOf = (page, n) => page.evaluate((t) => [...document.querySelector(`#task-list [data-task-id="${t}"]`)?.classList || []].find((c) => c.startsWith("status-")) || null, id(n));
  // A round trip of the page's own: an event or answer sent before it is in.
  const flush = (page) => page.evaluate(() => fetch("/api/me").then((r) => r.text()).then(() => new Promise((r) => setTimeout(r, 0))));

  // A "nothing happened" check follows an event the page answers visibly:
  // `push` carries row `n` to `status`, and this waits until the row shows it.
  // Events arrive in order, so what was sent before it has been handled too.
  const marked = async (page, push, label, n, status) => {
    push(n, status);
    if (!(await until(page, ([t, c]) => document.querySelector(`#task-list [data-task-id="${t}"]`)?.classList.contains(c), [id(n), `status-${status}`], 3000))) {
      fail(`${label}: the marker event (row ${n} to ${status}) did not reach the row`);
    }
  };

  async function step(label, fn) {
    try {
      await fn();
    } catch (err) {
      fail(`${label}: threw: ${err.message.split("\n")[0]}`);
    }
  }

  try {
    await step("a", async () => {
      const s = { rows: [task(1, 10, "paused"), task(2, 5, "running")] };
      s.resume = (ids) => {
        s.rows[0].status = "queued";
        return [200, { results: Object.fromEntries(ids.map((i) => [i, "queued"])) }];
      };
      s.hold = (path) => path === `/api/tasks/${id(1)}`;
      const { srv, page, errors, push } = await open(s, { rows: 2 });
      await page.click(`#task-list [data-task-id="${id(1)}"] .list-row-action`);
      if (!(await waitUntil(() => srv.held.length === 1, 3000))) fail("a: Resume did not re-read the row");
      push(1, "running");
      if (!(await until(page, (t) => document.querySelector(`#task-list [data-task-id="${t}"]`)?.classList.contains("status-running"), id(1)))) fail("a: the running event did not reach the row");
      srv.held[0]?.release();
      await flush(page);
      await marked(page, push, "a", 2, "paused");
      const st = await statusOf(page, 1);
      if (st !== "status-running") fail(`a: the older answer put the row back to ${st}`);
      if (errors.length) fail(`a: ${errors.join("; ")}`);
      await page.close();
    });

    await step("b", async () => {
      const s = { rows: [task(1, 10, "running")] };
      const { srv, page, errors, push } = await open(s, { rows: 1 });
      s.rows.push(task(2, 20, "queued"), task(3, 21, "queued"));
      push(2, "queued");
      push(3, "queued");
      await bannerIs(page, "b two announced", "(2)");
      s.rows = s.rows.filter((r) => r.id !== id(2));
      push(2, "deleted");
      await bannerIs(page, "b one deleted", "(1)");
      s.rows.find((r) => r.id === id(3)).status = "completed";
      push(3, "completed");
      await bannerIs(page, "b one completed", null);
      // Left while it was being looked up.
      s.rows.push(task(4, 22, "queued"));
      s.hold = (path) => path === `/api/tasks/${id(4)}`;
      push(4, "queued");
      if (!(await waitUntil(() => srv.held.length === 1, 3000))) fail("b: run 4 was not looked up");
      push(4, "canceled");
      await flush(page);
      srv.held[0]?.release();
      await flush(page);
      await bannerIs(page, "b left during its lookup", null);
      // Announced while the banner's click is loading. This announcement is
      // also the marker for the check above: had run 4's late answer been
      // counted, the banner would read (2).
      s.rows = [task(1, 10, "running"), task(5, 30, "queued")];
      s.hold = null;
      push(5, "queued");
      await bannerIs(page, "b run 5", "(1)");
      srv.held.length = 0;
      s.hold = (path, q) => path === "/api/tasks" && Boolean(q.get("after_ts"));
      await page.click("#new-tasks-banner");
      if (!(await waitUntil(() => srv.held.length === 1, 3000))) fail("b: the banner's click loaded nothing");
      s.rows.push(task(6, 31, "queued"));
      push(6, "queued");
      await bannerIs(page, "b run 6 during the load", "(2)");
      s.hold = null;
      srv.held[0]?.release();
      await rowsAre(page, "b after the load", [5, 1]);
      await bannerIs(page, "b after the load", "(1)");
      await page.click("#new-tasks-banner");
      await rowsAre(page, "b after the second click", [6, 5, 1]);
      await bannerIs(page, "b after the second click", null);
      if (errors.length) fail(`b: ${errors.join("; ")}`);
      await page.close();
    });

    await step("c", async () => {
      const s = { rows: [task(1, 10, "running"), task(2, 5, "failed"), task(3, 4, "running")] };
      const { page, errors, push } = await open(s, { rows: 3 });
      s.rows.push(task(4, 20, "queued"));
      push(4, "queued");
      await bannerIs(page, "c run 4 from elsewhere", "(1)");
      // Recording 2 again, newer than run 4; its failed run is gone.
      s.rows = [...s.rows.filter((r) => r.id !== id(2)), task(5, 30, "queued", 2)];
      push(5, "queued", 2);
      await bannerIs(page, "c after the rerun", "(2)");
      await rowsAre(page, "c after the rerun", [1, 3]);
      await page.click("#new-tasks-banner");
      await rowsAre(page, "c after the click", [5, 4, 1, 3]);
      await bannerIs(page, "c after the click", null);
      if (errors.length) fail(`c: ${errors.join("; ")}`);
      await page.close();
    });

    await step("c only row", async () => {
      const s = { rows: [task(2, 5, "failed")] };
      const { page, errors, push } = await open(s, { rows: 1 });
      s.rows.push(task(4, 20, "queued"));
      push(4, "queued");
      await bannerIs(page, "c only row: run 4", "(1)");
      s.rows = [task(4, 20, "queued"), task(5, 30, "queued", 2)];
      push(5, "queued", 2);
      await rowsAre(page, "c only row", [5, 4]);
      await bannerIs(page, "c only row", null);
      if (errors.length) fail(`c only row: ${errors.join("; ")}`);
      await page.close();
    });

    await step("c more pages", async () => {
      const s = { page: 20, rows: Array.from({ length: 30 }, (_, i) => task(i + 1, 100 - i, "running")) };
      const { page, errors, push } = await open(s, { rows: 20, viewport: { width: 1100, height: 400 } });
      s.rows = [...s.rows.filter((r) => r.id !== id(3)), task(40, 200, "queued", 3)];
      push(40, "queued", 3);
      await bannerIs(page, "c more pages", "(1)");
      if ((await rowIds(page)).includes(id(3))) fail("c more pages: the recording's old row stayed");
      await page.click("#new-tasks-banner");
      if (!(await until(page, (w) => document.querySelector("#task-list > .task")?.dataset.taskId === w, id(40)))) fail("c more pages: the banner did not bring the rerun");
      if (errors.length) fail(`c more pages: ${errors.join("; ")}`);
      await page.close();
    });

    await step("d", async () => {
      const s = { rows: [task(1, 10, "running"), task(2, 5, "running")], up: false };
      s.config = () => (s.up ? [200, { status_flags: STATUS_FLAGS, tasks_page_size: 10 }] : [500, { detail: "boom" }]);
      const { page, errors, push } = await open(s, { rows: 2, clock: true });
      s.rows[0].status = "paused";
      push(1, "paused");
      if (!(await until(page, (t) => document.querySelector(`#task-list [data-task-id="${t}"]`)?.classList.contains("status-paused"), id(1)))) fail("d: a paused event took the row off, or did not reach it");
      s.rows[1].status = "completed";
      push(2, "completed");
      await marked(page, push, "d", 1, "running");
      await rowsAre(page, "d without the flags", [1, 2]);
      s.rows[0].status = "paused";
      await marked(page, push, "d", 1, "paused");
      s.up = true;
      await page.clock.runFor(2000);
      await rowsAre(page, "d with the flags", [1]);
      const action = await page.evaluate((t) => {
        const b = document.querySelector(`#task-list [data-task-id="${t}"] .list-row-action`);
        return b && !b.hidden ? b.textContent.trim() : null;
      }, id(1));
      if (action !== "Resume") fail(`d: with the flags loaded the paused row offers ${JSON.stringify(action)}, expected "Resume"`);
      if (errors.length) fail(`d: ${errors.join("; ")}`);
      await page.close();
    });

    await step("e", async () => {
      const s = { rows: [task(1, 10, "running"), task(2, 5, "running")] };
      const { srv, page, errors, push } = await open(s, { rows: 2 });
      const drop = async (label) => {
        const conns = srv.eventConnections();
        srv.held.length = 0;
        s.hold = (path, q) => path === "/api/tasks" && !q.get("q");
        srv.dropEvents();
        if (!(await waitUntil(() => srv.held.length === 1 && srv.eventConnections() > conns, 6000))) fail(`${label}: no re-read after the reconnect`);
        s.hold = null;
      };
      // An event newer than the re-read.
      await drop("e event");
      s.rows[0].status = "paused";
      push(1, "paused");
      if (!(await until(page, (t) => document.querySelector(`#task-list [data-task-id="${t}"]`)?.classList.contains("status-paused"), id(1)))) fail("e: the paused event did not reach the row");
      srv.held[0]?.release();
      await flush(page);
      s.rows[1].status = "paused";
      await marked(page, push, "e", 2, "paused");
      const st = await statusOf(page, 1);
      if (st !== "status-paused") fail(`e: the re-read put the row back to ${st}`);
      // The filter changes meanwhile; the re-read holds a run it leaves out.
      s.rows.push(task(3, 20, "running"));
      await drop("e filter");
      await page.evaluate(() => {
        document.getElementById("filter-q").value = "Run 2";
        document.getElementById("filter-q").dispatchEvent(new Event("input", { bubbles: true }));
      });
      await rowsAre(page, "e filtered", [2]);
      srv.held[0]?.release();
      await flush(page);
      s.rows.find((r) => r.id === id(2)).status = "queued";
      await marked(page, push, "e late", 2, "queued");
      await rowsAre(page, "e after the late re-read", [2]);
      if (errors.length) fail(`e: ${errors.join("; ")}`);
      await page.close();
    });

    // The new-task form, sent with a link: the server makes `made`.
    const createHere = async (s, page, made) => {
      s.create = () => {
        s.rows.push(made);
        return made;
      };
      await page.fill("#url", "https://example.com/mine");
      await page.press("#url", "Enter");
    };
    await step("g", async () => {
      const s = { rows: [task(1, 10, "running"), task(2, 5, "running")] };
      const { page, errors, push } = await open(s, { rows: 2 });
      s.rows.push(task(3, 20, "queued"), task(4, 21, "queued"));
      push(3, "queued");
      push(4, "queued");
      await bannerIs(page, "g two from elsewhere", "(2)");
      await createHere(s, page, task(5, 30, "queued"));
      await rowsAre(page, "g after the own run", [5, 1, 2]);
      await bannerIs(page, "g after the own run", "(2)");
      await page.click("#new-tasks-banner");
      await rowsAre(page, "g after the click", [5, 4, 3, 1, 2]);
      await bannerIs(page, "g after the click", null);
      if (errors.length) fail(`g: ${errors.join("; ")}`);
      await page.close();
    });

    await step("g more than a page", async () => {
      const s = { page: 2, rows: [task(1, 10, "running")] };
      const { page, errors, push } = await open(s, { rows: 1 });
      const others = [3, 4, 6].map((n, i) => task(n, 20 + i, "queued"));
      s.rows.push(...others);
      for (const n of [3, 4, 6]) push(n, "queued");
      await bannerIs(page, "g more than a page", "(3)");
      await createHere(s, page, task(5, 30, "queued"));
      await rowsAre(page, "g more than a page, the own run", [5, 1]);
      await page.click("#new-tasks-banner");
      await rowsAre(page, "g more than a page, one click", [5, 4, 3, 1]);
      await bannerIs(page, "g more than a page, one click", "(1)");
      await page.click("#new-tasks-banner");
      await rowsAre(page, "g more than a page, two clicks", [5, 6, 4, 3, 1]);
      await bannerIs(page, "g more than a page, two clicks", null);
      if (errors.length) fail(`g more than a page: ${errors.join("; ")}`);
      await page.close();
    });

    // The rows below the announced runs went meanwhile: only the own one is
    // left, and it is newer than they are.
    await step("g only the own run", async () => {
      const s = { rows: [task(1, 10, "running")] };
      const { page, errors, push } = await open(s, { rows: 1 });
      s.rows.push(task(3, 20, "queued"));
      push(3, "queued");
      await bannerIs(page, "g only the own run", "(1)");
      await createHere(s, page, task(5, 30, "queued"));
      await rowsAre(page, "g only the own run, created", [5, 1]);
      s.rows.find((r) => r.id === id(1)).status = "completed";
      push(1, "completed");
      await rowsAre(page, "g only the own run, the rest gone", [5]);
      await page.click("#new-tasks-banner");
      await rowsAre(page, "g only the own run, clicked", [5, 3]);
      await bannerIs(page, "g only the own run, clicked", null);
      if (errors.length) fail(`g only the own run: ${errors.join("; ")}`);
      await page.close();
    });

    await step("h", async () => {
      const s = { page: 3, rows: [task(1, 10, "running"), task(2, 5, "running")] };
      const { srv, page, errors } = await open(s, { rows: 2 });
      s.rows.push(...[11, 12, 13, 14, 15, 16, 17].map((n) => task(n, n + 10, "queued")));
      srv.dropEvents();
      await until(page, () => document.querySelectorAll("#task-list > .task").length > 2, null, 6000);
      await rowsAre(page, "h after the reconnect", [17, 16, 15, 14, 13, 12, 11, 1, 2]);
      await bannerIs(page, "h after the reconnect", null);
      if (errors.length) fail(`h: ${errors.join("; ")}`);
      await page.close();
    });

    await step("h a page fails", async () => {
      const s = { page: 3, rows: [task(1, 10, "running"), task(2, 5, "running")] };
      const { srv, page, errors } = await open(s, { rows: 2 });
      s.rows.push(...[11, 12, 13, 14, 15].map((n) => task(n, n + 10, "queued")));
      s.broken = (q) => Boolean(q.get("before_ts"));
      srv.dropEvents();
      if (!(await waitUntil(() => srv.requests.some((u) => u.startsWith("/api/tasks?") && u.includes("before_ts")), 6000))) fail("h a page fails: the second page was not asked for");
      await bannerIs(page, "h a page fails", "(3)");
      await rowsAre(page, "h a page fails", [1, 2]);
      await page.click("#new-tasks-banner");
      await rowsAre(page, "h a page fails, one click", [13, 12, 11, 1, 2]);
      await page.click("#new-tasks-banner");
      await rowsAre(page, "h a page fails, two clicks", [15, 14, 13, 12, 11, 1, 2]);
      await bannerIs(page, "h a page fails, two clicks", null);
      if (errors.length) fail(`h a page fails: ${errors.join("; ")}`);
      await page.close();
    });

    // Run 1 is on screen; 2, which the filter leaves out, and then 3 arrive.
    const work = { id: "0c0c0c0c-0000-4000-8000-000000000001", name: "Work" };
    const on = (n, created, more = {}) => ({ ...task(n, 10 + n, "queued"), created_at: created || ts(10 + n), ...more });
    const FILTERED = {
      name: [{ q: "talk" }, { source_title: "Talk" }],
      "name across title and link": [{ q: "talk https" }, { source_title: "Talk https" }, { source_title: "Talk" }],
      source: [{ source_type: "file" }, { source_url: "file://talk.m4a" }],
      tag: [{ tags: ["Work"], tag_match: "all" }, { tags: [work] }],
      // The evening of the 14th in New York is the 15th in UTC.
      day: [{ created_to: "2026-12-14" }, {}, { created_at: "2026-12-15T01:00:00.000000+00:00" }, "America/New_York"],
      // The first hour of the 15th in Berlin is still the 14th in UTC.
      "day, east of UTC": [{ created_to: "2026-12-14" }, { created_at: "2026-12-14T23:30:00.000000+00:00" }, { created_at: "2026-12-15T00:30:00.000000+00:00" }, "Europe/Berlin"],
    };
    for (const [what, [filters, matching, other = {}, timezoneId = "UTC"]] of Object.entries(FILTERED)) {
      await step(`i ${what}`, async () => {
        const first = { ...matching };
        delete first.created_at;
        const s = { tags: [work], rows: [on(1, "", first)] };
        const { page, errors, push } = await open(s, { rows: 1, filters, timezoneId });
        s.rows.push(on(2, "", other), on(3, "", matching));
        push(2, "queued");
        push(3, "queued");
        await bannerIs(page, `i ${what}`, "(1)");
        await flush(page);
        await bannerIs(page, `i ${what}, both looked up`, "(1)");
        await page.click("#new-tasks-banner");
        await rowsAre(page, `i ${what}, clicked`, [3, 1]);
        await bannerIs(page, `i ${what}, clicked`, null);
        if (errors.length) fail(`i ${what}: ${errors.join("; ")}`);
        await page.close();
      });
    }

    const SAYS = {
      en: [
        [200, "error", "Could not continue the task: internal error"],
        [200, "cannot_resume:being_deleted", "Could not continue the task: The task is being deleted."],
        [200, "cannot_resume:running", "Could not continue the task: its status is now “running”"],
        [200, "not_found", "Could not continue the task: it no longer exists"],
        [500, "", "Could not continue the task: Server error (500). Please try again later."],
        [200, "queued", null],
      ],
      ru: [[200, "error", "Не удалось продолжить задачу: внутренняя ошибка"], [200, "cannot_resume:running", "Не удалось продолжить задачу: сейчас её статус — «выполняется»"]],
      de: [[200, "error", "Die Aufgabe konnte nicht fortgesetzt werden: interner Fehler"], [200, "cannot_resume:running", "Die Aufgabe konnte nicht fortgesetzt werden: ihr Status ist jetzt „läuft“"]],
    };
    for (const [locale, cases] of Object.entries(SAYS)) {
      for (const [status, result, want] of cases) {
        await step(`f ${locale} ${status} ${result}`, async () => {
          const at = `f ${locale} ${status} ${result}`;
          const s = { rows: [task(1, 10, "failed")] };
          s.resume = (ids) => [status, status === 200 ? { results: Object.fromEntries(ids.map((i) => [i, result])) } : { detail: "boom" }];
          const { srv, page, errors } = await open(s, { rows: 1, viewport: { width: 375, height: 700 }, locale });
          const reads = srv.requests.filter((u) => u === `/api/tasks/${id(1)}`).length;
          await page.click(`#task-list [data-task-id="${id(1)}"] .list-row-action`);
          if (want === null) {
            if (!(await waitUntil(() => srv.requests.filter((u) => u === `/api/tasks/${id(1)}`).length > reads, 3000))) fail(`${at}: the row was not re-read`);
            await flush(page);
            if (await page.evaluate(() => !document.getElementById("app-toast").hidden)) fail(`${at}: a toast shows`);
          } else {
            const shown = await until(page, () => !document.getElementById("app-toast").hidden, null, 3000);
            const m = await page.evaluate(() => {
              const el = document.getElementById("app-toast");
              const r = el.getBoundingClientRect();
              return { text: el.textContent, left: r.left, right: r.right, bottom: r.bottom, wide: document.documentElement.scrollWidth };
            });
            if (!shown || m.text !== want) fail(`${at}: the toast reads ${JSON.stringify(shown ? m.text : null)}, expected ${JSON.stringify(want)}`);
            else if (m.left < 0 || m.right > 375 || m.bottom > 700 || m.wide > 375) fail(`${at}: the toast does not fit 375 px: ${JSON.stringify(m)}`);
          }
          if (errors.length) fail(`${at}: ${errors.join("; ")}`);
          await page.close();
        });
      }
    }
  } finally {
    await browser.close();
    for (const srv of servers) srv.close();
  }
  return failures;
}
