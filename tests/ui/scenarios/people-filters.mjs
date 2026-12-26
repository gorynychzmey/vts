// People filter in the task list and the library (vts-tjn4).
//
// Each filter bar gets a picker over the voice registry (the tag field with a
// vocabulary of person ids) and the same all/any toggle. The chosen ids go to
// the server as repeated `person` params with `person_match` — on the first
// page, the next page, the count and the library's per-task lookup. The task
// payload does not say whom a recording features, so a run reported by a live
// event is announced only when the server says its recording passes.
//
// The task filter survives a reload; a person deleted or merged away in the
// registry leaves the filter. At 375px, in en, de and ru, neither bar scrolls
// the page sideways.
import fs from "node:fs";
import http from "node:http";
import path from "node:path";

import { launch, STATIC_DIR } from "../harness.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

export const name = "people-filters";

const CT = {
  ".html": "text/html", ".js": "application/javascript", ".css": "text/css",
  ".json": "application/json", ".svg": "image/svg+xml",
  ".webmanifest": "application/manifest+json",
};

const LONG = "Оченьдлинноеимябезпробеловкотороедолжнопереноситьсявнутричипа".repeat(2);
const ANNA = "aaaaaaaa-1111-0000-0000-000000000001";
const BORIS = "aaaaaaaa-1111-0000-0000-000000000002";
const LONGID = "aaaaaaaa-1111-0000-0000-000000000003";
const GONE = "aaaaaaaa-1111-0000-0000-000000000009";

const tid = (n) => `eeeeeeee-8888-0000-0000-00000000000${n}`;
const rid = (n) => `ffffffff-8888-0000-0000-00000000000${n}`;
// Newest first: 5, 4, 3, 2, 1. Runs 6 and 7 turn up only through live events.
let PEOPLE_OF;
const peopleAtStart = () => ({
  7: [BORIS], 6: [ANNA], 5: [ANNA, BORIS], 4: [ANNA], 3: [BORIS], 2: [ANNA, BORIS], 1: [LONGID],
});
const LISTED = [5, 4, 3, 2, 1];

function taskRow(n) {
  return {
    id: tid(n), recording_id: rid(n),
    source_url: `https://example.com/${n}`, source_title: `Task ${n}`,
    status: "running", awaiting_step: null, queue: null, queue_position: null,
    transcript_path: "present", summary_path: null, redacted_path: null, media_path: null,
    options: { transcript: true, prompts: [], prompt_results: [] },
    steps: [], capabilities: {}, tags: [],
    created_at: `2026-11-22T10:00:0${n}.000000`, updated_at: `2026-11-22T10:00:0${n}.000000`,
    progress: {}, stats: {},
  };
}

function recordingRow(n) {
  return {
    id: rid(n), source_task_id: tid(n), title: `Rec ${n}`, title_is_custom: false,
    source_url: `https://example.com/${n}`, duration_sec: 60, language: "ru", tags: [],
    has_transcript: true, has_redacted: false, has_summary: false, has_media: false,
    prompt_results: [], state: "complete",
    recorded_at: `2026-11-22T10:00:0${n}Z`, listed_at: `2026-11-22T10:00:0${n}Z`,
    created_at: `2026-11-22T10:00:0${n}Z`, updated_at: `2026-11-22T10:00:0${n}Z`,
  };
}

async function startServer() {
  const requests = [];
  const registry = { people: [], fails: false };
  // While set, the answer about one recording waits to be released.
  const checks = { hold: false, held: [] };
  const reset = () => {
    PEOPLE_OF = peopleAtStart();
    registry.fails = false;
    registry.people = [
      { id: ANNA, name: "Anna", sample_count: 1 },
      { id: BORIS, name: "Boris", sample_count: 1 },
      { id: LONGID, name: LONG, sample_count: 0 },
    ];
  };
  reset();
  let sseRes = null;
  const emit = (event, payload) => {
    if (!sseRes) return false;
    sseRes.write(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`);
    return true;
  };
  // The endpoints' predicate: by id, all or any.
  const features = (n, params) => {
    const want = params.getAll("person");
    if (!want.length) return true;
    const has = (id) => PEOPLE_OF[n].includes(id);
    return params.get("person_match") === "any" ? want.some(has) : want.every(has);
  };
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://x");
    const p = url.pathname;
    if (!p.startsWith("/api/")) {
      const f = p === "/" ? "/index.html" : p.replace("/static/", "/");
      const fp = path.join(STATIC_DIR, f);
      if (!fp.startsWith(STATIC_DIR) || !fs.existsSync(fp)) { res.statusCode = 404; res.end("nf"); return; }
      const ext = path.extname(fp);
      if (ext === ".woff2" || ext === ".woff" || ext === ".png") { res.end(fs.readFileSync(fp)); return; }
      res.setHeader("Content-Type", CT[ext] || "text/plain");
      res.end(fs.readFileSync(fp).toString().replaceAll("__VTS_VERSION__", "verify"));
      return;
    }
    if (p === "/api/events") {
      res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache", Connection: "keep-alive" });
      res.write(": connected\n\n");
      sseRes = res;
      req.on("close", () => { if (sseRes === res) sseRes = null; });
      return;
    }
    requests.push({ method: req.method, path: p, params: url.searchParams });
    res.setHeader("Content-Type", "application/json");
    const json = (value) => res.end(JSON.stringify(value));
    const sp = url.searchParams;
    const listed = () => LISTED.filter((n) => features(n, sp));
    if (p === "/api/tasks") {
      let rows = listed().map(taskRow);
      if (sp.get("before_ts")) rows = rows.filter((t) => t.created_at < sp.get("before_ts"));
      if (sp.get("after_ts")) rows = rows.filter((t) => t.created_at > sp.get("after_ts"));
      return json(rows.slice(0, Number(sp.get("limit") || 20)));
    }
    if (p === "/api/tasks/count") return json({ total: listed().length });
    if (p === "/api/recordings") {
      const one = sp.get("recording_id");
      if (one) {
        const n = Number(one.slice(-1));
        const answer = () => json({ items: features(n, sp) ? [recordingRow(n)] : [], total: features(n, sp) ? 1 : 0 });
        if (checks.hold) return void checks.held.push(answer);
        return answer();
      }
      let rows = listed().map(recordingRow);
      const total = rows.length;
      const taskIds = sp.getAll("task_id");
      if (taskIds.length) rows = rows.filter((r) => taskIds.includes(r.source_task_id));
      if (sp.get("before_ts")) rows = rows.filter((r) => r.listed_at < sp.get("before_ts"));
      return json({ items: rows.slice(0, Number(sp.get("limit") || 30)), total });
    }
    const merge = p.match(/^\/api\/speakers\/([^/]+)\/merge$/);
    if (merge || (req.method === "DELETE" && p.startsWith("/api/speakers/"))) {
      const gone = merge ? merge[1] : p.split("/")[3];
      registry.people = registry.people.filter((x) => x.id !== gone);
      res.statusCode = 204;
      res.removeHeader("Content-Type");
      return res.end();
    }
    if (p === "/api/speakers" && registry.fails) {
      res.statusCode = 500;
      return json({ detail: "down" });
    }
    // Another user has a registry of their own.
    if (p === "/api/speakers" && sp.get("as_user")) return json([{ id: GONE, name: "Gustav", sample_count: 0 }]);
    const m = p.match(/^\/api\/tasks\/([^/]+)$/);
    if (m) return json(taskRow(Number(m[1].slice(-1))));
    const table = {
      "/api/version": { version: "verify" },
      "/api/me": { requested_by: "tester", acting_as: "tester", is_admin: false },
      "/api/push/config": { enabled: false },
      "/api/status-config": { status_flags: STATUS_FLAGS, tasks_page_size: 2 },
      "/api/speakers": registry.people,
      "/api/tags": [],
      "/api/prompts": [],
      "/api/presets": [],
    };
    return json(p in table ? table[p] : {});
  });
  await new Promise((r) => server.listen(0, r));
  return { server, baseUrl: `http://127.0.0.1:${server.address().port}`, requests, emit, registry, reset, checks };
}

const peopleOf = (params) => params.getAll("person");

async function waitRequest(requests, from, pred, timeout = 4000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const hit = requests.slice(from).find(pred);
    if (hit) return hit;
    await new Promise((r) => setTimeout(r, 25));
  }
  return null;
}

const isList = (r) => r.method === "GET" && r.path === "/api/tasks";
const isCount = (r) => r.method === "GET" && r.path === "/api/tasks/count";
const isLib = (r) => r.method === "GET" && r.path === "/api/recordings"
  && !r.params.get("task_id") && !r.params.get("recording_id");
const isLookup = (r) => r.method === "GET" && r.path === "/api/recordings" && !!r.params.get("task_id");
const isCheck = (r) => r.method === "GET" && r.path === "/api/recordings" && !!r.params.get("recording_id");
const sent = (r) => (r ? JSON.stringify({ person: peopleOf(r.params), person_match: r.params.get("person_match") }) : "none");
const carries = (r, people, match) =>
  !!r && JSON.stringify(peopleOf(r.params)) === JSON.stringify(people) && r.params.get("person_match") === match;

async function pick(page, host, text) {
  await page.click(`${host} .tag-field-input`);
  await page.fill(`${host} .tag-field-input`, text);
  // The registry is read when the field is first entered.
  if (host.endsWith("-people")) {
    await page.waitForSelector(`${host} .tag-suggestion`, { timeout: 2000 }).catch(() => {});
  }
  await page.keyboard.press("Enter");
}

const chipNames = (page, host) => page.evaluate((h) =>
  [...document.querySelectorAll(`${h} .tag-field .tag-chip-label`)].map((e) => e.textContent), host);

const shown = (page, sel) => page.evaluate((s) => {
  const el = document.querySelector(s);
  return !!el && el.offsetParent !== null && el.getBoundingClientRect().height > 0;
}, sel);

const cardIds = (page, list) => page.evaluate((l) =>
  [...document.querySelectorAll(`${l} > .task`)].map((e) => e.dataset.taskId || e.dataset.recordingId), list);

async function waitCards(page, list, want) {
  const ok = await page.waitForFunction(([l, w]) => {
    const got = [...document.querySelectorAll(`${l} > .task`)].map((e) => e.dataset.taskId || e.dataset.recordingId);
    return JSON.stringify(got) === JSON.stringify(w);
  }, [list, want], { timeout: 4000 }).then(() => true).catch(() => false);
  return ok;
}

async function waitText(page, sel, want) {
  return page.waitForFunction(([s, w]) => {
    const el = document.querySelector(s);
    return !!el && !el.classList.contains("hidden") && el.textContent.trim() === w;
  }, [sel, want], { timeout: 4000 }).then(() => true).catch(() => false);
}

export async function run() {
  const failures = [];
  const { server, baseUrl, requests, emit, registry, reset, checks } = await startServer();
  const browser = await launch();
  const errors = [];
  // Console lines a step provokes on purpose.
  const ignore = ["EventSource"];
  const watch = (page, label) => {
    page.on("pageerror", (e) => errors.push(`pageerror${label}: ${e.message}`));
    page.on("console", (m) => {
      if (m.type() === "error" && !ignore.some((i) => m.text().includes(i))) errors.push(`console.error${label}: ${m.text()}`);
    });
    page.on("dialog", (d) => d.accept());
  };
  const expectCards = async (page, list, want, what) => {
    if (!(await waitCards(page, list, want))) {
      failures.push(`${what}: ${JSON.stringify(await cardIds(page, list))}, wanted ${JSON.stringify(want)}`);
    }
  };
  const expectChips = async (page, host, want, what) => {
    await page.waitForFunction(([h, w]) => JSON.stringify(
      [...document.querySelectorAll(`${h} .tag-chip-label`)].map((e) => e.textContent)) === w,
    [host, JSON.stringify(want)], { timeout: 4000 }).catch(() => {});
    const got = await chipNames(page, host);
    if (JSON.stringify(got) !== JSON.stringify(want)) failures.push(`${what}: chips ${JSON.stringify(got)}`);
  };
  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 1000 } });
    watch(page, "");
    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
    const ready = await page.waitForSelector(`#task-list [data-task-id="${tid(5)}"]`, { timeout: 8000 })
      .then(() => true).catch(() => false);
    if (!ready) {
      failures.push("the task list never rendered — nothing below proves anything");
      return failures;
    }
    if (!(await page.$("#filter-people .tag-field-input"))) {
      failures.push("the task filter bar has no people picker (#filter-people .tag-field-input)");
      return failures;
    }

    // ---- the dropdown lists the registry, read when it is first needed ----
    if (requests.some((r) => r.path === "/api/speakers")) {
      failures.push("with nobody chosen the boot must not read the voice registry");
    }
    await page.click("#filter-people .tag-field-input");
    await page.waitForSelector("#filter-people .tag-suggestion", { timeout: 4000 }).catch(() => {});
    const options = await page.evaluate(() =>
      [...document.querySelectorAll("#filter-people .tag-suggestion")].map((e) => e.textContent));
    if (JSON.stringify(options) !== JSON.stringify(["Anna", "Boris", LONG])) {
      failures.push(`the people dropdown should list the registry; got ${JSON.stringify(options)}`);
    }

    // ---- one person ----
    let from = requests.length;
    await pick(page, "#filter-people", "ann");
    let hit = await waitRequest(requests, from, (r) => isList(r) && peopleOf(r.params).length > 0);
    if (!hit || JSON.stringify(peopleOf(hit.params)) !== JSON.stringify([ANNA]) || hit.params.get("person_match")) {
      failures.push(`picking Anna should send her id and no person_match; sent ${sent(hit)}`);
    }
    if (await shown(page, "#filter-people-match")) failures.push("the toggle must stay hidden with one person");

    // ---- a name that is nobody's is not taken ----
    await pick(page, "#filter-people", "Nobody, at all");
    await expectChips(page, "#filter-people", ["Anna"], "the picker must only take registry people");
    await page.fill("#filter-people .tag-field-input", "");

    // ---- two people: all ----
    from = requests.length;
    await pick(page, "#filter-people", "bor");
    hit = await waitRequest(requests, from, (r) => isList(r) && peopleOf(r.params).length === 2);
    if (!carries(hit, [ANNA, BORIS], "all")) failures.push(`two people should send person_match=all; sent ${sent(hit)}`);
    if (!(await shown(page, "#filter-people-match"))) failures.push("the toggle should show with two people");
    await expectCards(page, "#task-list", [tid(5), tid(2)], "all of Anna and Boris");
    if (!(await waitRequest(requests, from, (r) => isCount(r) && carries(r, [ANNA, BORIS], "all")))) {
      failures.push("the task count must be asked with the same people params");
    }
    if (!(await waitText(page, "#tasks-count", "2"))) failures.push("the count should read 2 for all");

    // ---- any; paging carries the people ----
    from = requests.length;
    await page.click('#filter-people-match button[data-match="any"]', { timeout: 2000 });
    if (!(await waitText(page, "#tasks-count", "4"))) failures.push("the count should read 4 for any");
    await page.click("#task-load-more", { timeout: 2000 }).catch(() => {});
    const page2 = await waitRequest(requests, from, (r) => isList(r) && r.params.get("before_ts"));
    if (!carries(page2, [ANNA, BORIS], "any")) failures.push(`the next page must carry the people; sent ${sent(page2)}`);
    await expectCards(page, "#task-list", [tid(5), tid(4), tid(3), tid(2)], "any of Anna and Boris");

    const wide = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    if (wide > 0) failures.push(`at 1200px the task filter bar scrolls the page by ${wide}px`);

    // ---- survives a reload ----
    from = requests.length;
    await page.reload({ waitUntil: "domcontentloaded" });
    const first = await waitRequest(requests, from, isList, 8000);
    if (!carries(first, [ANNA, BORIS], "any")) {
      failures.push(`the first list request after a reload must carry the saved people; sent ${sent(first)}`);
    }
    await expectChips(page, "#filter-people", ["Anna", "Boris"], "restored after a reload");
    const anyActive = await page.evaluate(() =>
      document.querySelector('#filter-people-match button[data-match="any"]')?.classList.contains("active"));
    if (!anyActive) failures.push("\"any\" should be restored after a reload");

    // ---- live events: the server says whether a new run passes ----
    await page.click('#filter-people-match button[data-match="all"]');
    await expectCards(page, "#task-list", [tid(5), tid(2)], "back to all");
    from = requests.length;
    emit("task_status", { task_id: tid(7), data: { status: "running" } });
    let check = await waitRequest(requests, from, isCheck);
    if (!carries(check, [ANNA, BORIS], "all") || check.params.get("recording_id") !== rid(7)) {
      failures.push(`a new run should be checked against the people; sent ${sent(check)}`);
    }
    await page.waitForTimeout(300);
    if (await shown(page, "#new-tasks-banner")) failures.push("a run without the chosen people must not be announced");
    await page.click('#filter-people-match button[data-match="any"]');
    await page.waitForFunction(() => state.taskPaging.firstPageLoaded !== false && !state.taskPaging.loading,
      null, { timeout: 4000 }).catch(() => {});
    await page.waitForSelector(`#task-list [data-task-id="${tid(5)}"]`, { timeout: 4000 }).catch(() => {});
    emit("task_status", { task_id: tid(6), data: { status: "running" } });
    const announced = await page.waitForSelector("#new-tasks-banner", { state: "visible", timeout: 4000 })
      .then(() => true).catch(() => false);
    if (!announced) failures.push("a new run featuring a chosen person should be announced");

    // ---- recognised mid-run: nobody at "running", then the voices are named ----
    const settle = async () => {
      await page.waitForFunction(() => state.taskPaging.firstPageLoaded !== false && !state.taskPaging.loading,
        null, { timeout: 4000 }).catch(() => {});
      await page.waitForTimeout(200);
    };
    const toggle = async (mode) => {
      const before = requests.length;
      await page.click(`#filter-people-match button[data-match="${mode}"]`);
      await waitRequest(requests, before, isList);
      await settle();
    };
    const bannerShown = (timeout = 4000) => page.waitForSelector("#new-tasks-banner", { state: "visible", timeout })
      .then(() => true).catch(() => false);
    for (const own of [false, true]) {
      const what = own ? "this tab's own run" : "a run";
      reset();
      PEOPLE_OF[6] = [];
      await toggle("all");
      await toggle("any");
      if (await shown(page, "#new-tasks-banner")) failures.push("the banner should be gone after the filter changed");
      if (own) await page.evaluate((id) => state.taskPaging.ownIds.add(id), tid(6));
      from = requests.length;
      emit("task_status", { task_id: tid(6), data: { status: "running" } });
      if (!own) await waitRequest(requests, from, isCheck);
      await page.waitForTimeout(300);
      if (await shown(page, "#new-tasks-banner")) failures.push(`${what} with nobody named yet must not be announced`);
      PEOPLE_OF[6] = [ANNA];
      emit("transcript_updated", { task_id: tid(6), data: { task_id: tid(6) } });
      if (!(await bannerShown())) failures.push(`${what} should be announced once its voices are named`);
    }
    await page.evaluate((id) => state.taskPaging.ownIds.delete(id), tid(6));
    reset();

    // ---- an answer about the old filter arrives after it changed ----
    await toggle("all");
    await toggle("any");
    checks.hold = true;
    from = requests.length;
    emit("task_status", { task_id: tid(6), data: { status: "running" } });
    await waitRequest(requests, from, isCheck);
    await toggle("all");
    checks.hold = false;
    checks.held.splice(0).forEach((answer) => answer());
    if (await bannerShown(600)) failures.push("an answer asked under the old filter must not announce the run");

    // ---- the list's own filters are applied before the server is asked ----
    from = requests.length;
    await page.fill("#filter-q", "nothing like it");
    await waitRequest(requests, from, (r) => isList(r) && r.params.get("q"));
    await settle();
    from = requests.length;
    emit("task_status", { task_id: tid(7), data: { status: "running" } });
    await waitRequest(requests, from, (r) => r.path === `/api/tasks/${tid(7)}`);
    await page.waitForTimeout(300);
    if (requests.slice(from).some(isCheck)) failures.push("a run the search excludes must not be checked against the people");
    from = requests.length;
    await page.fill("#filter-q", "");
    await waitRequest(requests, from, (r) => isList(r) && !r.params.get("q"));
    await settle();
    await toggle("any");

    // ---- the registry answers while a name is being typed ----
    const slow = async (route) => {
      await new Promise((r) => setTimeout(r, 400));
      await route.continue();
    };
    await page.route("**/api/speakers**", slow);
    await page.evaluate(() => document.activeElement?.blur());
    const answered = page.waitForResponse((r) => r.url().includes("/api/speakers"), { timeout: 4000 }).catch(() => null);
    await page.click("#filter-people .tag-field-input");
    await page.fill("#filter-people .tag-field-input", "anybo");
    await answered;
    await page.waitForTimeout(200);
    const typed = await page.inputValue("#filter-people .tag-field-input");
    if (typed !== "anybo") failures.push(`the registry read wiped what was being typed; the input holds "${typed}"`);
    await page.fill("#filter-people .tag-field-input", "");
    await page.keyboard.press("Escape");
    await page.unroute("**/api/speakers**", slow);

    // ---- changed in another tab: read when the field is entered ----
    const enter = async (host) => {
      await page.evaluate(() => document.activeElement?.blur());
      const before = requests.length;
      await page.click(`${host} .tag-field-input`);
      await waitRequest(requests, before, (r) => r.path === "/api/speakers");
      await page.waitForTimeout(200);
      return before;
    };
    registry.fails = true;
    ignore.push("HTTP 500", "status of 500");
    await enter("#filter-people");
    await expectChips(page, "#filter-people", ["Anna", "Boris"], "a failed registry read must drop nobody");
    registry.fails = false;

    const peopleAtHand = registry.people;
    // ---- the keyboard gets past the chips, whatever the registry answers ----
    const focused = () => page.evaluate(() => {
      const el = document.activeElement;
      if (!el?.closest("#filter-people")) return el === document.body ? "nothing" : "outside";
      return el.tagName === "INPUT" ? "input" : "chip";
    });
    const tabOnto = async (which) => {
      await page.evaluate(() => document.activeElement?.blur());
      const before = requests.length;
      await page.evaluate((n) => document.querySelectorAll("#filter-people .tag-field button")[n].focus(), which);
      await waitRequest(requests, before, (r) => r.path === "/api/speakers");
      await page.waitForTimeout(200);
    };
    await tabOnto(0);
    if (await focused() !== "chip") failures.push(`the registry's answer took the focus off the chip; it is on ${await focused()}`);
    await page.keyboard.press("Tab");
    await page.keyboard.press("Tab");
    if (await focused() !== "input") failures.push(`two Tabs from the first of two chips should reach the input; focus is on ${await focused()}`);

    registry.people = registry.people.filter((x) => x.id !== BORIS);
    // The focused chip itself goes away: the field keeps the focus.
    await tabOnto(1);
    if (await focused() !== "input") failures.push(`when the focused person is gone the input should have the focus; it is on ${await focused()}`);
    registry.people = peopleAtHand;
    await enter("#filter-people");
    await pick(page, "#filter-people", "bor");
    await settle();
    registry.people = registry.people.filter((x) => x.id !== BORIS);
    from = await enter("#filter-people");
    await expectChips(page, "#filter-people", ["Anna"], "a person gone elsewhere should leave on focus");
    hit = await waitRequest(requests, from, (r) => isList(r) && peopleOf(r.params).length === 1);
    if (!hit) failures.push("the list should load again without the person who is gone");
    await page.keyboard.press("Escape");
    reset();
    await enter("#filter-people");
    await pick(page, "#filter-people", "bor");
    await page.keyboard.press("Escape");
    await expectChips(page, "#filter-people", ["Anna", "Boris"], "Boris chosen again");
    await settle();

    // ---- merged and deleted in the registry ----
    from = requests.length;
    await page.evaluate(async ([a, b]) => {
      const { mergeSpeakerInto } = await import("/static/js/person-picker.js");
      await mergeSpeakerInto({ id: b, name: "Boris" }, { id: a, name: "Anna" });
    }, [ANNA, BORIS]);
    hit = await waitRequest(requests, from, (r) => isList(r) && peopleOf(r.params).length === 1);
    if (!hit || peopleOf(hit.params)[0] !== ANNA) failures.push(`merging Boris into Anna should filter by Anna; sent ${sent(hit)}`);
    await expectChips(page, "#filter-people", ["Anna"], "after the merge");

    registry.people[0] = { ...registry.people[0], name: "Anne" };
    await page.evaluate(async () => (await import("/static/js/person-picker.js")).refreshSpeakerRegistry());
    await expectChips(page, "#filter-people", ["Anne"], "after a rename");

    from = requests.length;
    await page.click("#header-menu-btn");
    await page.click("#speaker-registry-btn");
    await page.locator("#speaker-list .speaker-name", { hasText: "Anne" }).locator("xpath=../..")
      .locator("button.danger").click({ timeout: 4000 });
    await page.click("#speaker-registry-close-btn");
    hit = await waitRequest(requests, from, isList);
    if (!hit || peopleOf(hit.params).length) failures.push(`deleting the chosen person should drop the filter; sent ${sent(hit)}`);
    await expectChips(page, "#filter-people", [], "after the delete");
    await expectCards(page, "#task-list", [tid(5), tid(4)], "unfiltered after the delete");
    reset();

    // ---- a registry answer for the previous user, arriving after a switch ----
    await pick(page, "#filter-people", "ann");
    await page.keyboard.press("Escape");
    const late = await page.evaluate(async (stale) => {
      const { refreshSpeakerRegistry } = await import("/static/js/person-picker.js");
      const real = window.api;
      let release;
      const held = new Promise((r) => { release = r; });
      window.api = async (path, ...rest) => {
        if (path !== "/api/speakers") return real(path, ...rest);
        await held;
        return [stale];
      };
      const reading = refreshSpeakerRegistry();
      window.api = real;
      resetComposerForUserSwitch();
      release();
      await reading;
      return peopleCache.map((p) => p.name);
    }, { id: GONE, name: "Stale" });
    if (late.includes("Stale")) failures.push(`a late registry answer replaced the people: ${JSON.stringify(late)}`);
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForSelector(`#task-list .task`, { timeout: 8000 });

    // ---- a user switch never keeps the previous user's people ----
    for (const down of [false, true]) {
      const what = down ? "with the registry down" : "with the registry up";
      reset();
      await page.evaluate(() => resetAdminUser());
      await page.click("#filter-clear").catch(() => {});
      await enter("#filter-people");
      await pick(page, "#filter-people", "ann");
      await page.keyboard.press("Escape");
      await expectChips(page, "#filter-people", ["Anna"], `chosen before the switch (${what})`);
      registry.fails = down;
      from = requests.length;
      await page.evaluate(async () => { state.actingAs = "other"; await reloadForUser(); });
      await expectChips(page, "#filter-people", [], `after a user switch ${what}`);
      const theirs = requests.slice(from).filter(isList);
      if (!theirs.length || theirs.some((r) => peopleOf(r.params).length)) {
        failures.push(`the other user's list was asked with the previous user's people (${what}): ${theirs.map(sent)}`);
      }
      // Nor after a reload as the other user.
      const saved = await page.evaluate(() => sessionStorage.getItem(FILTERS_STORAGE_KEY));
      if (saved && saved.includes(ANNA)) failures.push(`the saved filters still name the previous user's people (${what}): ${saved}`);
      await page.evaluate(() => { state.actingAs = ""; });
    }
    registry.fails = false;
    await page.evaluate(() => resetAdminUser());

    // A filter saved under another user (a switch from a recording page) is not taken.
    await page.evaluate((a) => sessionStorage.setItem(FILTERS_STORAGE_KEY,
      JSON.stringify({ persons: [a], persons_of: "somebody-else" })), ANNA);
    from = requests.length;
    await page.reload({ waitUntil: "domcontentloaded" });
    const foreignFirst = await waitRequest(requests, from, isList, 8000);
    if (!foreignFirst || peopleOf(foreignFirst.params).length) {
      failures.push(`people saved for another user must not be restored; sent ${sent(foreignFirst)}`);
    }

    // ---- a saved person who is gone is dropped on load ----
    await page.evaluate(([a, g]) => sessionStorage.setItem(FILTERS_STORAGE_KEY,
      JSON.stringify({ persons: [a, g], person_match: "all", persons_of: "" })), [ANNA, GONE]);
    from = requests.length;
    await page.reload({ waitUntil: "domcontentloaded" });
    // Not just the next request: the page being left may still be reading.
    const afterStale = await waitRequest(requests, from, (r) => isList(r) && peopleOf(r.params).length > 0, 8000);
    if (!afterStale || JSON.stringify(peopleOf(afterStale.params)) !== JSON.stringify([ANNA])) {
      failures.push(`a person no longer in the registry should leave the saved filter; sent ${sent(afterStale)}`);
    }
    await expectChips(page, "#filter-people", ["Anna"], "after dropping the stale person");

    // ---- clear ----
    from = requests.length;
    await page.click("#filter-clear", { timeout: 2000 });
    // Not just the next request: the reload above may still be reading.
    hit = await waitRequest(requests, from, (r) => isList(r) && !peopleOf(r.params).length);
    if (!hit) failures.push("clearing the filters should drop the people");
    await expectChips(page, "#filter-people", [], "after clearing");

    // ---- library ----
    await page.evaluate(() => { libraryPaging.pageSize = 2; });
    await page.click("#main-tab-library");
    await page.waitForSelector(`#library-list [data-recording-id="${rid(5)}"]`, { timeout: 8000 }).catch(() => {});
    from = requests.length;
    await pick(page, "#library-people", "ann");
    await pick(page, "#library-people", "bor");
    hit = await waitRequest(requests, from, (r) => isLib(r) && peopleOf(r.params).length === 2);
    if (!carries(hit, [ANNA, BORIS], "all")) failures.push(`the library should send both people, all; sent ${sent(hit)}`);
    await expectCards(page, "#library-list", [rid(5), rid(2)], "library, all");
    const desk = await page.evaluate(() => ({
      field: document.querySelector("#library-people .tag-field").getBoundingClientRect().width,
      over: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    }));
    if (desk.field < 200) failures.push(`at 1200px the library people field with two chosen is ${Math.round(desk.field)}px wide`);
    if (desk.over > 0) failures.push(`at 1200px the library filter bar scrolls the page by ${desk.over}px`);
    from = requests.length;
    await page.click('#library-people-match button[data-match="any"]', { timeout: 2000 });
    await page.waitForFunction(() => libraryPaging.firstPageLoaded && !libraryPaging.loading, null, { timeout: 4000 }).catch(() => {});
    if (!(await waitText(page, "#library-count", "4"))) failures.push("the library count should follow the people (4)");
    await page.click("#library-load-more", { timeout: 2000 }).catch(() => {});
    const libPage2 = await waitRequest(requests, from, (r) => isLib(r) && r.params.get("before_ts"));
    if (!carries(libPage2, [ANNA, BORIS], "any")) failures.push(`the library's next page must carry the people; sent ${sent(libPage2)}`);
    from = requests.length;
    emit("task_status", { task_id: tid(3), data: { status: "completed" } });
    const lookup = await waitRequest(requests, from, isLookup);
    if (!carries(lookup, [ANNA, BORIS], "any")) failures.push(`the library's per-task lookup must carry the people; sent ${sent(lookup)}`);
    // Switching tabs keeps each list's own filter.
    await page.click("#main-tab-tasks");
    await page.click("#main-tab-library");
    await expectChips(page, "#library-people", ["Anna", "Boris"], "after switching tabs");
    from = requests.length;
    await page.click("#library-clear", { timeout: 2000 });
    // Not just the next request: the tab switch above may still be reading.
    hit = await waitRequest(requests, from, (r) => isLib(r) && !peopleOf(r.params).length);
    if (!hit) failures.push("clearing the library filters should drop the people");
    await expectChips(page, "#library-people", [], "after clearing the library");

    // ---- 375px in every locale: long name and two chips in either bar ----
    for (const [locale, label] of [["en", "People"], ["de", "Personen"], ["ru", "Люди"]]) {
      const context = await browser.newContext({ viewport: { width: 375, height: 800 } });
      await context.addInitScript((l) => localStorage.setItem("vts_locale", l), locale);
      const phone = await context.newPage();
      watch(phone, `(375 ${locale})`);
      await phone.goto(baseUrl, { waitUntil: "domcontentloaded" });
      await phone.waitForSelector(`#task-list [data-task-id="${tid(5)}"]`, { timeout: 8000 });
      const overflow = () => phone.evaluate(() =>
        document.documentElement.scrollWidth - document.documentElement.clientWidth);
      for (const [host, match] of [["filter", "#filter-people-match"], ["library", "#library-people-match"]]) {
        if (host === "library") await phone.click("#main-tab-library");
        const sel = `#${host}-people`;
        const placeholder = await phone.getAttribute(`${sel} .tag-field-input`, "placeholder");
        if (placeholder !== label) failures.push(`${locale}: the picker's placeholder is "${placeholder}"`);
        await pick(phone, sel, "Оченьдлинное");
        await pick(phone, sel, "Ann");
        await phone.waitForSelector(`${match} button`, { state: "visible", timeout: 3000 }).catch(() => {});
        await expectChips(phone, sel, [LONG, "Anna"], `${locale} ${host}`);
        // With the dropdown open, the widest state the field has.
        await phone.click(`${sel} .tag-field-input`);
        // The chips keep room: the picker is not squeezed by what follows it.
        const share = await phone.evaluate((s) => {
          const field = document.querySelector(`${s} .tag-field`);
          const bar = field.closest(".filter-tags-wrap").parentElement;
          return field.getBoundingClientRect().width / bar.getBoundingClientRect().width;
        }, sel);
        if (share < 0.6) failures.push(`at 375px (${locale}) the ${host} people field has ${share.toFixed(2)} of the bar`);
        const over = await overflow();
        if (over > 0) failures.push(`at 375px (${locale}) the ${host} bar scrolls the page by ${over}px`);
        await phone.keyboard.press("Escape");
      }
      await context.close();
    }

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
