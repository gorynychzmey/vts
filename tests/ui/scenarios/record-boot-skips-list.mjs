// The recording page boots on its own (vts-0ze3): /r/{id} resolves the
// recording, shows #view-record with its header, and never loads the task list
// or the library. Checked here:
//
//  1. /r/<task id>: the page asks only the by-task lookup, canonicalises the
//     address to /r/<recording id>, names the recording in the header and the
//     tab title, and shows the task status, duration and tags in the meta line.
//  2. A task_status event for a task this page does not show starts no
//     "newer task" lookup (the list's logic, which has no list here).
//  3. Every id form the server's /r/{uuid} route accepts (upper case, the
//     undashed 32-hex form) is asked for in its normal form; a recording id
//     falls through to /api/recordings/<id>.
//  4. ?as_user=… with empty storage: every API call carries it, and it is not
//     written to storage (it belongs to this tab).
//  4b. ?as_user=B that /api/me rejects, with A in storage: the page falls
//     back to the admin's own view and storage still holds A (other tabs
//     act as A; the rejected B was this tab's only).
//  5. A stored "library" main view does not load the library here.
//  6. ?from=library names the library in the back link.
//  7. An unknown id shows the not-found block with the back link, no error.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil, openRecordPage } from "../record-stub.mjs";
import { silentWav } from "../record-media-fixture.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

export const name = "record-boot-skips-list";

const TASK_ID = "7a7a7a7a-0000-4000-8000-000000000007";
const REC_ID = "0e0e0e0e-1111-4222-8333-555555555555";
const OTHER_TASK = "9b9b9b9b-0000-4000-8000-000000000009";
const UNKNOWN_ID = "dddddddd-0000-4000-8000-00000000dddd";

const RECORDING = {
  id: REC_ID, source_task_id: TASK_ID, title: "Weekly sync", title_is_custom: false,
  source_url: "http://x/v", duration_sec: 121, language: "en",
  tags: [{ id: "t1", name: "work" }, { id: "t2", name: "team" }],
  has_transcript: true, state: "complete", has_redacted: false, has_summary: true,
  has_media: true, prompt_results: [],
  created_at: "2026-12-12T10:00:00Z", listed_at: "2026-12-12T10:05:00Z", updated_at: "2026-12-12T10:05:00Z",
};

const TASK = {
  id: TASK_ID, source_url: "http://x/v", source_title: "Weekly sync", status: "completed",
  awaiting_step: null, options: { transcript: true, diarize: false, prompts: [] }, steps: [],
  capabilities: {}, created_at: "2026-12-12T10:00:00Z", updated_at: "2026-12-12T10:05:00Z",
};

// The server's flags (status-flags.mjs): a partial map reads every
// missing flag as false, which takes rows off the Processing list.
const FLAGS = STATUS_FLAGS;

// The by-task lookup finds the recording only for its own task (any other
// id is an unknown GET: 404); /api/recordings, the library listing, answers
// empty (and is flagged by the request checks).
function onRequest(req, res, { path, query }) {
  if (path === "/api/me" && new URLSearchParams(query).get("as_user") === "rejected@y") {
    res.statusCode = 403;
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify({ detail: "Forbidden" }));
    return true;
  }
  if (path !== "/api/recordings" && path !== `/api/recordings/by-task/${TASK_ID}`) return false;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(path === "/api/recordings" ? { items: [], total: 0 } : RECORDING));
  return true;
}

const pathOf = (u) => u.split("?")[0];

// 404s the page asks for by design: the recording-id fallback, the unknown id.
const allow404 = (p, status) =>
  status === 404 && (p === `/api/recordings/${UNKNOWN_ID}` || p === `/api/tasks/${OTHER_TASK}`);

async function waitForHeader(page, timeout = 6000) {
  await page
    .waitForFunction(() => {
      const t = document.getElementById("record-title");
      const nf = document.getElementById("record-not-found");
      return (t && t.textContent.trim()) || (nf && !nf.hidden);
    }, null, { timeout })
    .catch(() => {});
}

const shown = (page, sel) =>
  page.evaluate((s) => {
    const el = document.querySelector(s);
    if (!el) return null;
    const cs = getComputedStyle(el);
    return cs.display !== "none" && cs.visibility !== "hidden" && el.getClientRects().length > 0;
  }, sel);

// Requests that would mean a list view booted on the recording page.
function listCalls(requests) {
  return requests.filter((u) => {
    const p = pathOf(u);
    if (p === "/api/tasks" || p === "/api/tasks/count") return true;
    if (p === "/api/recordings") return true;
    return false;
  });
}

export async function run() {
  const failures = [];
  const stub = await startRecordServer({
    api: {
      "/api/status-config": { status_flags: FLAGS },
      "/api/tags": [],
      [`/api/recordings/${REC_ID}`]: RECORDING,
      [`/api/tasks/${TASK_ID}`]: TASK,
      [`/api/recordings/${REC_ID}/entries`]: { blocks: [] },
      [`/api/recordings/${REC_ID}/speakers`]: { diarized: false, speakers: [] },
      [`/api/recordings/${REC_ID}/runs`]: [],
    },
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(2) },
    onRequest,
  });
  const browser = await launch();
  try {
    // ---- 1. /r/<task id> ----
    const a = await openRecordPage(browser, `${stub.baseUrl}/r/${TASK_ID}`, { allowStatus: allow404 });
    await waitForHeader(a.page);
    if (!(await shown(a.page, "#view-record"))) failures.push("#view-record is not visible on /r/<task id>");
    for (const sel of ["#view-tasks", "#view-library", ".main-tabs", "#task-form"]) {
      if (await shown(a.page, sel)) failures.push(`${sel} is visible on the recording page`);
    }
    const path = await a.page.evaluate(() => location.pathname);
    if (path !== `/r/${REC_ID}`) failures.push(`address not canonicalised: expected /r/${REC_ID}, got ${path}`);
    const header = await a.page.evaluate(() => ({
      title: document.getElementById("record-title")?.textContent.trim(),
      tab: document.title,
      status: document.querySelector("#record-meta .record-status")?.textContent.trim(),
      duration: document.querySelector("#record-meta .record-duration")?.textContent.trim(),
      tags: Array.from(document.querySelectorAll("#record-meta .tag-chip")).map((c) => c.textContent.trim()),
      back: document.getElementById("record-back")?.textContent.trim(),
      backHref: document.getElementById("record-back")?.getAttribute("href"),
      close: document.getElementById("record-close")?.textContent.trim(),
    }));
    const expected = {
      title: "Weekly sync", tab: "Weekly sync", status: "completed", duration: "02:01",
      tags: ["work", "team"], back: "← Processing", backHref: "/", close: "Close tab",
    };
    if (JSON.stringify(header) !== JSON.stringify(expected)) {
      failures.push(`header: expected ${JSON.stringify(expected)}, got ${JSON.stringify(header)}`);
    }
    const lookups = stub.requests.filter((u) => /^\/api\/recordings(\/by-task\/[^/]*|\/[^/]*)?$/.test(pathOf(u)));
    if (JSON.stringify(lookups) !== JSON.stringify([`/api/recordings/by-task/${TASK_ID}`])) {
      failures.push(`recording lookups: expected only the by-task lookup, got ${JSON.stringify(lookups)}`);
    }
    if (listCalls(stub.requests).length) failures.push(`a list booted: ${JSON.stringify(listCalls(stub.requests))}`);
    // Static files are cached as immutable: the modules record.js imports
    // must be fetched under their versioned URLs (index.html's import map).
    const modules = stub.requests.filter((u) => /^\/static\/js\/record(\.js|\/)/.test(u)).sort();
    const expectedModules = [
      "/static/js/record.js?v=verify", "/static/js/record/actions.js?v=verify",
      "/static/js/record/deeplink.js?v=verify", "/static/js/record/deliveries.js?v=verify",
      "/static/js/record/header.js?v=verify",
      "/static/js/record/live.js?v=verify", "/static/js/record/load.js?v=verify",
      "/static/js/record/media.js?v=verify", "/static/js/record/notice.js?v=verify",
      "/static/js/record/reprocess-dialog.js?v=verify",
      "/static/js/record/runs.js?v=verify",
      "/static/js/record/side.js?v=verify",
      "/static/js/record/tabs.js?v=verify", "/static/js/record/task-state.js?v=verify",
      "/static/js/record/tools.js?v=verify",
    ];
    if (JSON.stringify(modules) !== JSON.stringify(expectedModules)) {
      failures.push(`module URLs: expected ${JSON.stringify(expectedModules)}, got ${JSON.stringify(modules)}`);
    }
    // Every script of the page has one URL, the versioned one: a module
    // reached under two URLs would run twice (vts-0n03).
    const scripts = stub.requests.filter((u) => /^\/static\/.*\.js/.test(u) && !u.startsWith("/static/i18n/"));
    const oddScripts = scripts.filter((u, i) => !u.endsWith("?v=verify") || scripts.indexOf(u) !== i);
    if (oddScripts.length) failures.push(`scripts without a version or loaded twice: ${JSON.stringify(oddScripts)}`);
    if (!scripts.includes("/static/js/share.js?v=verify")) failures.push("share.js was not loaded");
    if (!stub.requests.some((u) => pathOf(u) === `/api/tasks/${TASK_ID}`)) {
      failures.push(`the task was not read: ${JSON.stringify(stub.requests)}`);
    }

    // ---- 2. task_status for another task ----
    if (!(await waitUntil(() => stub.eventConnections() >= 1, 5000))) {
      failures.push("the recording page opened no event stream");
    } else {
      stub.push("task_status", { task_id: OTHER_TASK, data: { status: "running" } });
      await a.page.waitForTimeout(600);
      const probe = stub.requests.filter((u) => pathOf(u) === `/api/tasks/${OTHER_TASK}`);
      if (probe.length) failures.push(`task_status for another task started a newer-task lookup: ${JSON.stringify(probe)}`);
    }
    // A locale switch re-texts the header built in JS; the list's repaint
    // hooks that run with it must not trip over the missing list.
    // In the header menu; it opens no dialog, so not openFromHeaderMenu()
    // (which waits for one).
    await a.page.click("#header-menu-btn");
    await a.page.click("#locale-toggle-btn", { timeout: 3000 });
    await a.page
      .waitForFunction(() => document.documentElement.lang !== "en", null, { timeout: 3000 })
      .catch(() => {});
    await a.page.waitForTimeout(200);
    const switched = await a.page.evaluate(() => ({
      lang: document.documentElement.lang,
      title: document.getElementById("record-title")?.textContent.trim(),
      tab: document.title,
      status: document.querySelector("#record-meta .record-status")?.textContent.trim(),
      back: document.getElementById("record-back")?.textContent.trim(),
      close: document.getElementById("record-close")?.textContent.trim(),
    }));
    const expectedSwitch = {
      lang: "ru", title: "Weekly sync", tab: "Weekly sync", status: "завершено",
      back: "← Обработка", close: "Закрыть вкладку",
    };
    if (JSON.stringify(switched) !== JSON.stringify(expectedSwitch)) {
      failures.push(`after a locale switch: expected ${JSON.stringify(expectedSwitch)}, got ${JSON.stringify(switched)}`);
    }

    // recordPageId() on every form the server's UUID parser takes, and on
    // ones it rejects.
    const ids = await a.page.evaluate((id) => {
      const out = {};
      const undashed = id.replaceAll("-", "");
      const partly = id.slice(0, 13) + id.slice(14);
      for (const p of [
        `/r/${id}`, `/r/${id.toUpperCase()}/`, `/r/${undashed}`, `/r/%7B${id}%7D`, `/r/urn:uuid:${id}`,
        `/r/${partly}`, `/r/%7B${undashed}%7D`, `/r/URN:UUID:${id}`, `/r/${id}x`, "/r/", "/",
      ]) {
        history.replaceState(null, "", p);
        out[p] = recordPageId();
      }
      return out;
    }, REC_ID);
    const undashedRec = REC_ID.replaceAll("-", "");
    const partlyRec = REC_ID.slice(0, 13) + REC_ID.slice(14);
    const expectedIds = {
      [`/r/${REC_ID}`]: REC_ID, [`/r/${REC_ID.toUpperCase()}/`]: REC_ID, [`/r/${undashedRec}`]: REC_ID,
      [`/r/%7B${REC_ID}%7D`]: REC_ID, [`/r/urn:uuid:${REC_ID}`]: REC_ID,
      [`/r/${partlyRec}`]: "", [`/r/%7B${undashedRec}%7D`]: "", [`/r/URN:UUID:${REC_ID}`]: "",
      [`/r/${REC_ID}x`]: "", "/r/": "", "/": "",
    };
    if (JSON.stringify(ids) !== JSON.stringify(expectedIds)) {
      failures.push(`recordPageId(): expected ${JSON.stringify(expectedIds)}, got ${JSON.stringify(ids)}`);
    }
    if (a.errors.length) failures.push(`errors on /r/<task id>: ${a.errors.join("; ")}`);
    await a.page.close();

    // ---- 3. other id forms ----
    const forms = [
      { label: "upper-case recording id", url: `/r/${REC_ID.toUpperCase()}`, id: REC_ID },
      { label: "undashed task id", url: `/r/${TASK_ID.replaceAll("-", "")}`, id: TASK_ID },
      { label: "braced task id", url: `/r/%7B${TASK_ID}%7D`, id: TASK_ID },
      { label: "urn task id", url: `/r/urn:uuid:${TASK_ID}`, id: TASK_ID },
    ];
    for (const form of forms) {
      stub.requests.length = 0;
      const p = await openRecordPage(browser, stub.baseUrl + form.url, { allowStatus: allow404 });
      await waitForHeader(p.page);
      const got = await p.page.evaluate(() => ({
        id: recordPageId(), path: location.pathname,
        title: document.getElementById("record-title")?.textContent.trim(),
      }));
      const lookup = stub.requests.filter((u) => pathOf(u).startsWith("/api/recordings/by-task/"))[0];
      if (lookup !== `/api/recordings/by-task/${form.id}`) {
        failures.push(`${form.label}: expected lookup by-task/${form.id}, got ${JSON.stringify(lookup)}`);
      }
      if (got.path !== `/r/${REC_ID}` || got.id !== REC_ID || got.title !== "Weekly sync") {
        failures.push(`${form.label}: expected /r/${REC_ID} showing "Weekly sync", got ${JSON.stringify(got)}`);
      }
      if (form.id === REC_ID && !stub.requests.includes(`/api/recordings/${REC_ID}`)) {
        failures.push(`${form.label}: no fallback to /api/recordings/<id>: ${JSON.stringify(stub.requests)}`);
      }
      if (listCalls(stub.requests).length) failures.push(`${form.label}: a list booted: ${JSON.stringify(listCalls(stub.requests))}`);
      if (p.errors.length) failures.push(`${form.label}: errors: ${p.errors.join("; ")}`);
      await p.page.close();
    }

    // ---- 4. ?as_user with empty storage ----
    stub.requests.length = 0;
    const asUser = await openRecordPage(browser, `${stub.baseUrl}/r/${TASK_ID}?as_user=x@y`, { allowStatus: allow404 });
    await waitForHeader(asUser.page);
    await waitUntil(() => stub.requests.some((u) => pathOf(u) === "/api/events"), 3000);
    // The media and the transcript are asked for after the recording is
    // resolved; wait for them, so the check below covers them too.
    await waitUntil(() => [`/api/recordings/${REC_ID}/media`, `/api/recordings/${REC_ID}/entries`]
      .every((p) => stub.requests.some((u) => pathOf(u) === p)), 5000);
    // /api/version is the build check: not per-user, and sent without
    // as_user on the task list too.
    const apiCalls = stub.requests.filter((u) => u.startsWith("/api/") && pathOf(u) !== "/api/version");
    const without = apiCalls.filter((u) => !/[?&]as_user=x%40y(&|$)/.test(u));
    if (!apiCalls.length || without.length) {
      failures.push(`as_user: API calls without as_user=x%40y: ${JSON.stringify(without)} (of ${apiCalls.length})`);
    }
    const asUserState = await asUser.page.evaluate(() => ({
      stored: localStorage.getItem("vts_as_user"), search: location.search, path: location.pathname,
    }));
    const expectedAs = { stored: null, search: "?as_user=x@y", path: `/r/${REC_ID}` };
    if (JSON.stringify(asUserState) !== JSON.stringify(expectedAs)) {
      failures.push(`as_user: expected ${JSON.stringify(expectedAs)}, got ${JSON.stringify(asUserState)}`);
    }
    if (asUser.errors.length) failures.push(`as_user: errors: ${asUser.errors.join("; ")}`);
    await asUser.page.close();

    // ---- 4b. ?as_user rejected, another user in storage ----
    stub.requests.length = 0;
    const rejected = await openRecordPage(browser, `${stub.baseUrl}/r/${TASK_ID}?as_user=rejected@y`, {
      allowStatus: (p, st) => allow404(p, st) || (p === "/api/me" && st === 403),
      init: () => { try { localStorage.setItem("vts_as_user", "stored@x"); } catch { /* none */ } },
    });
    await waitForHeader(rejected.page);
    const rejectedState = await rejected.page.evaluate(() => ({
      stored: localStorage.getItem("vts_as_user"), actingAs: state.actingAs,
      title: document.getElementById("record-title")?.textContent.trim(),
    }));
    const expectedRejected = { stored: "stored@x", actingAs: "", title: "Weekly sync" };
    if (JSON.stringify(rejectedState) !== JSON.stringify(expectedRejected)) {
      failures.push(`rejected as_user: expected ${JSON.stringify(expectedRejected)}, got ${JSON.stringify(rejectedState)}`);
    }
    const meCalls = stub.requests.filter((u) => pathOf(u) === "/api/me");
    if (JSON.stringify(meCalls) !== JSON.stringify(["/api/me?as_user=rejected%40y", "/api/me"])) {
      failures.push(`rejected as_user: /api/me calls ${JSON.stringify(meCalls)}`);
    }
    if (rejected.errors.length) failures.push(`rejected as_user: errors: ${rejected.errors.join("; ")}`);
    await rejected.page.close();

    // ---- 5. stored library view; 6. ?from=library ----
    stub.requests.length = 0;
    const lib = await openRecordPage(browser, `${stub.baseUrl}/r/${TASK_ID}?from=library`, {
      allowStatus: allow404,
      init: () => { try { localStorage.setItem("vts.mainView", "library"); } catch { /* none */ } },
    });
    await waitForHeader(lib.page);
    await lib.page.waitForTimeout(300);
    if (listCalls(stub.requests).length) {
      failures.push(`stored library view: a list booted: ${JSON.stringify(listCalls(stub.requests))}`);
    }
    if (await shown(lib.page, "#view-library")) failures.push("stored library view: #view-library is visible");
    const back = await lib.page.evaluate(() => document.getElementById("record-back")?.textContent.trim());
    if (back !== "← Library") failures.push(`?from=library: back link expected "← Library", got ${JSON.stringify(back)}`);
    if (lib.errors.length) failures.push(`stored library view: errors: ${lib.errors.join("; ")}`);
    await lib.page.close();

    // ---- 7. unknown id ----
    const nf = await openRecordPage(browser, `${stub.baseUrl}/r/${UNKNOWN_ID}`, { allowStatus: allow404 });
    await waitForHeader(nf.page);
    const nfState = await nf.page.evaluate(() => ({
      text: Array.from(document.querySelectorAll("#record-not-found p")).map((p) => p.textContent.trim()),
      title: document.getElementById("record-title")?.textContent.trim(),
    }));
    const expectedNf = {
      text: ["Recording not found.", "It may have been deleted, or it belongs to another account."],
      title: "",
    };
    if (JSON.stringify(nfState) !== JSON.stringify(expectedNf)) {
      failures.push(`not found: expected ${JSON.stringify(expectedNf)}, got ${JSON.stringify(nfState)}`);
    }
    if (!(await shown(nf.page, "#record-not-found"))) failures.push("not found: #record-not-found is not visible");
    if (!(await shown(nf.page, "#record-back"))) failures.push("not found: the back link is not visible");
    if (await shown(nf.page, "#view-tasks")) failures.push("not found: #view-tasks is visible");
    if (nf.errors.length) failures.push(`not found: errors: ${nf.errors.join("; ")}`);
    await nf.page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
