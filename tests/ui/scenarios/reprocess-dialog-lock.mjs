// The edit lock in the browser and the menu entries that open the reprocess
// dialog (vts-6ybt, Stage 3b Task 5). The lock calls, the preview and the
// start are stubbed; the server's side is tests/test_edit_lock.py.
//
//  a. A queued run: "Change settings…" acquires the lock once on open, the
//     preview carries its token, a heartbeat goes every 30 s (none at
//     29.9 s; the page clock), and closing sends exactly one DELETE
//     {token, changed: false}; no heartbeat after the close.
//  b. A running run: the confirm text is exact; dismissed, nothing is
//     acquired and the dialog stays closed; accepted, the lock is taken.
//  c. "being_edited" on acquire: the message, Start disabled, no preview
//     (not even after a settings change), and no DELETE on close.
//  d. A hidden page (pagehide) sends the DELETE with keepalive, once; a real
//     navigation away (to about:blank) from a page the service worker
//     controls delivers it to the server (sw.js sends keepalive requests
//     itself), and so does closing the tab.
//  e. The menu: "Process again…" for a finished recording, disabled with
//     "No media (archived)" / "No media" (and no transcript) as its title; "Change settings…"
//     for a queued run; no "Restart summary" and no "Apply a prompt…". The
//     labels and the reason in ru and de too.
//  f. A heartbeat answered lock_lost: "The editing session expired", Start
//     disabled, the heartbeat stops, no DELETE on close.
//  g. A 200 Start uses the lock up: no DELETE and no heartbeat after it.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "reprocess-dialog-lock";

const REC_DONE = "0c0c0c0c-5555-4222-8333-000000000001";
const REC_ARCH = "0c0c0c0c-5555-4222-8333-000000000002";
const REC_NOMEDIA = "0c0c0c0c-5555-4222-8333-000000000003";
const REC_QUEUED = "0c0c0c0c-5555-4222-8333-000000000004";
const REC_RUNNING = "0c0c0c0c-5555-4222-8333-000000000005";
const REC_EDITED = "0c0c0c0c-5555-4222-8333-000000000006";
const REC_LOST = "0c0c0c0c-5555-4222-8333-000000000007";
const TASK_DONE = "0c0c0c0c-5555-4222-8333-0000000000a1";
const TASK_QUEUED = "0c0c0c0c-5555-4222-8333-0000000000a4";
const TASK_RUNNING = "0c0c0c0c-5555-4222-8333-0000000000a5";
const TASK_EDITED = "0c0c0c0c-5555-4222-8333-0000000000a6";
const TASK_LOST = "0c0c0c0c-5555-4222-8333-0000000000a7";

const STAGES = ["download", "transcription", "diarization", "speaker_matching", "clean_text", "prompts", "delivery"];
const OPTIONS = { language: "en", audio_only: false, transcript: true, diarize: false, prompts: [], delivery: [] };

const CONFIRM_RUNNING = "The task is already running; if you change the settings it will be restarted.";
const BEING_EDITED = "This task is being edited in another window.";
const LOCK_LOST = "The editing session expired. The task may still be paused: resume it on this page or from the Processing list.";

function readBody(req) {
  return new Promise((resolve) => {
    let data = "";
    req.on("data", (chunk) => { data += chunk; });
    req.on("end", () => {
      try { resolve(JSON.parse(data || "null")); } catch { resolve(data); }
    });
  });
}

function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

function taskRow(id, status) {
  return {
    id, status, options: OPTIONS, steps: [], stats: {}, created_at: "2026-12-12T10:00:00Z",
    capabilities: {},
  };
}

function api() {
  const blocks = [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }];
  const seen = { seen_at: "2026-12-12T11:00:00Z", options: OPTIONS };
  const routes = recordApi([
    recording(REC_DONE, { ...seen, source_task_id: TASK_DONE }),
    recording(REC_ARCH, { ...seen, has_media: false, archived_at: "2026-12-14T10:00:00Z" }),
    recording(REC_NOMEDIA, { ...seen, has_media: false, has_transcript: false }),
    recording(REC_QUEUED, { ...seen, state: "processing" }),
    recording(REC_RUNNING, { ...seen, state: "processing" }),
    recording(REC_EDITED, { ...seen, state: "processing" }),
    recording(REC_LOST, { ...seen, state: "processing" }),
  ], Object.fromEntries([REC_DONE, REC_ARCH, REC_NOMEDIA, REC_QUEUED, REC_RUNNING, REC_EDITED, REC_LOST].map((id) => [id, blocks])));
  for (const [rec, task, status] of [
    [REC_DONE, TASK_DONE, "completed"], [REC_QUEUED, TASK_QUEUED, "queued"], [REC_RUNNING, TASK_RUNNING, "running"],
    [REC_EDITED, TASK_EDITED, "queued"], [REC_LOST, TASK_LOST, "paused"],
  ]) {
    routes[`/api/tasks/${task}`] = taskRow(task, status);
    routes[`/api/recordings/${rec}/runs`] = [taskRow(task, status)];
  }
  return {
    ...routes,
    "/api/prompts": [],
    "/api/presets": [],
    "/api/me/default_preset": {},
    "/api/delivery-adapters": { adapters: [] },
    "/api/delivery-targets": [],
    "/api/delivery-credentials": [],
  };
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  // Every lock call: {method, task, body}.
  const locks = [];
  const previews = [];
  const starts = [];
  let tokens = 0;
  const wav = silentWav(4);
  const stub = await startRecordServer({
    api: api(),
    media: Object.fromEntries([REC_DONE, REC_QUEUED, REC_RUNNING, REC_EDITED, REC_LOST].map((id) => [`/api/recordings/${id}/media`, wav])),
    async onRequest(req, res, { path }) {
      const lock = /^\/api\/tasks\/([^/]+)\/edit-lock$/.exec(path);
      if (lock) {
        const body = await readBody(req);
        locks.push({ method: req.method, task: lock[1], body });
        if (req.method === "POST") {
          if (lock[1] === TASK_EDITED) json(res, { detail: "being_edited" }, 409);
          else {
            tokens += 1;
            locks.at(-1).token = `tok-${tokens}`;
            const mode = lock[1] === TASK_RUNNING ? "running" : lock[1] === TASK_LOST ? "paused" : "queued";
            json(res, { token: `tok-${tokens}`, expires_at: "2026-12-17T10:02:00Z", mode });
          }
        } else if (req.method === "PUT") {
          if (lock[1] === TASK_LOST) json(res, { detail: "lock_lost" }, 409);
          else json(res, { expires_at: "2026-12-17T10:02:00Z" });
        } else {
          res.statusCode = 204;
          res.end();
        }
        return true;
      }
      const m = /^\/api\/recordings\/([^/]+)\/reprocess(\/preview)?$/.exec(path);
      if (m && req.method === "POST") {
        const body = await readBody(req);
        if (m[2]) {
          previews.push({ rec: m[1], body });
          json(res, { first_changed: null, stages: STAGES.map((stage) => ({ stage, selectable: true })), error: null });
        } else {
          starts.push({ rec: m[1], body });
          json(res, { id: TASK_QUEUED }, 200);
        }
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  const expected = (p, s) => /\/edit-lock$/.test(p) && s === 409;
  const lockCalls = (method, task) => locks.filter((l) => l.method === method && l.task === task);
  // The token the last acquire on `task` handed out.
  const lastToken = (task) => lockCalls("POST", task).at(-1)?.token;

  async function openPageFor(rec, { clock = false, locale = "", context } = {}) {
    const init = locale ? `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}` : undefined;
    const opened = await openRecordPage(browser, `${stub.baseUrl}/r/${rec}`, { allowStatus: expected, clock, init, context });
    const { page } = opened;
    const ready = await page.waitForFunction(
      () => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"),
      null, { timeout: 8000 },
    ).then(() => true, () => false);
    if (!ready) fail(`${rec}: the page never came up`);
    return opened;
  }

  // The reprocess entry as the open menu shows it.
  async function entry(page) {
    await page.click("#record-actions .record-menu-btn");
    await page.waitForFunction(() => document.querySelector("#record-actions .btn-menu.open"), null, { timeout: 2000 });
    const got = await page.evaluate(() => {
      const menu = document.querySelector("#record-actions .btn-menu.open");
      const item = menu.querySelector('[data-action="reprocess"]');
      const shown = (el) => Boolean(el) && el.getClientRects().length > 0;
      return {
        shown: shown(item),
        text: item ? item.querySelector("[data-i18n]").textContent.trim() : null,
        // The reason under the label, for a phone that shows no title; inside
        // the menu and the window.
        reason: (() => {
          const el = item && item.querySelector(".menu-item-reason");
          if (!shown(el)) return null;
          const box = el.getBoundingClientRect();
          const inside = box.left >= menu.getBoundingClientRect().left && box.right <= menu.getBoundingClientRect().right
            && box.right <= document.documentElement.clientWidth && el.scrollWidth <= el.clientWidth;
          return inside && box.top >= item.querySelector("[data-i18n]").getBoundingClientRect().bottom - 1 ? el.textContent : "outside";
        })(),
        disabled: item ? item.disabled : null,
        title: item ? item.getAttribute("title") : null,
        texts: [...menu.querySelectorAll("[data-action]")].filter(shown).map((el) => el.textContent.trim()),
        restartOrApply: menu.querySelectorAll('[data-action="restart"], [data-action="apply"]').length,
      };
    });
    return got;
  }

  async function clickEntry(page) {
    await page.click('#record-actions .btn-menu.open [data-action="reprocess"]', { timeout: 2000 });
  }

  const dialogOpen = (page) => page.evaluate(() => document.getElementById("reprocess-dialog").open);
  const waitOpen = (page) => page.waitForFunction(() => document.getElementById("reprocess-dialog")?.open, null, { timeout: 3000 })
    .then(() => true, () => false);
  const errorText = (page) => page.evaluate(() => {
    const el = document.getElementById("reprocess-error");
    return el && !el.hidden ? el.textContent.trim() : "";
  });
  const dialogTitle = (page) => page.evaluate(() => document.getElementById("reprocess-dialog-title").textContent.trim());
  const startEnabled = (page) => page.evaluate(() => !document.getElementById("reprocess-start-btn").disabled);

  try {
    // ---- e: the menu ----
    {
      const { page, errors } = await openPageFor(REC_DONE);
      const e = await entry(page);
      if (!e.shown || e.text !== "Process again…" || e.disabled !== false || e.title || e.reason !== null) {
        fail(`e: finished entry ${JSON.stringify(e)}, expected an enabled "Process again…" without a title`);
      }
      if (e.restartOrApply !== 0) fail(`e: the menu still has ${e.restartOrApply} restart/apply entries`);
      for (const gone of ["Restart summary", "Apply a prompt…"]) {
        if (e.texts.includes(gone)) fail(`e: the menu shows "${gone}": ${JSON.stringify(e.texts)}`);
      }
      // A finished recording takes no lock.
      await clickEntry(page);
      if (!(await waitOpen(page))) fail("e: Process again… did not open the dialog");
      if ((await dialogTitle(page)) !== "Process again") fail(`e: a finished recording's dialog is titled ${JSON.stringify(await dialogTitle(page))}`);
      await waitUntil(() => previews.some((p) => p.rec === REC_DONE), 3000);
      const sent = previews.filter((p) => p.rec === REC_DONE);
      if (sent.length !== 1 || sent[0].body.lock_token !== null) fail(`e: finished previews ${JSON.stringify(sent)}, expected one with lock_token null`);
      await page.keyboard.press("Escape");
      await page.waitForTimeout(300);
      if (locks.length) fail(`e: a finished recording made lock calls ${JSON.stringify(locks)}`);
      if (errors.length) fail(`e finished: ${errors.join("; ")}`);
      await page.close();
    }
    for (const [rec, reason] of [[REC_ARCH, "No media (archived)"], [REC_NOMEDIA, "No media"]]) {
      const { page, errors } = await openPageFor(rec);
      const e = await entry(page);
      if (!e.shown || e.text !== "Process again…" || e.disabled !== true || e.title !== reason || e.reason !== reason) {
        fail(`e: ${reason}: entry ${JSON.stringify(e)}, expected a disabled "Process again…" titled ${JSON.stringify(reason)}`);
      }
      await page.click('#record-actions .btn-menu.open [data-action="reprocess"]', { force: true, timeout: 500 })
        .catch((err) => fail(`e: ${reason}: the forced click failed: ${err.message.split("\n")[0]}`));
      await page.waitForTimeout(200);
      if (await dialogOpen(page)) fail(`e: ${reason}: the disabled entry opened the dialog`);
      if (errors.length) fail(`e ${reason}: ${errors.join("; ")}`);
      await page.close();
    }
    // The labels and the reason in ru and de.
    const LOCALES = {
      ru: { again: "Обработать заново…", change: "Изменить настройки…", archived: "Нет медиафайла (в архиве)" },
      de: { again: "Erneut verarbeiten…", change: "Einstellungen ändern…", archived: "Keine Mediendatei (archiviert)" },
    };
    const TITLES = {
      ru: { again: "Обработать заново", change: "Изменить настройки" },
      de: { again: "Erneut verarbeiten", change: "Einstellungen ändern" },
    };
    for (const [locale, want] of Object.entries(TITLES)) {
      // One page: the title follows what the dialog is opened for.
      const { page, errors } = await openPageFor(REC_QUEUED, { locale });
      await entry(page);
      await clickEntry(page);
      if (!(await waitOpen(page))) fail(`e ${locale}: the dialog did not open`);
      if ((await dialogTitle(page)) !== want.change) fail(`e ${locale}: an unfinished run's dialog is titled ${JSON.stringify(await dialogTitle(page))}`);
      await page.keyboard.press("Escape");
      if (errors.length) fail(`e ${locale} title: ${errors.join("; ")}`);
      await page.close();
      const done = await openPageFor(REC_DONE, { locale });
      await entry(done.page);
      await clickEntry(done.page);
      if (!(await waitOpen(done.page))) fail(`e ${locale}: the finished dialog did not open`);
      if ((await dialogTitle(done.page)) !== want.again) fail(`e ${locale}: a finished recording's dialog is titled ${JSON.stringify(await dialogTitle(done.page))}`);
      await done.page.keyboard.press("Escape");
      await done.page.close();
    }
    // The title loop's lock calls are not part of the lock's life below.
    locks.length = 0;
    previews.length = 0;
    for (const [locale, want] of Object.entries(LOCALES)) {
      for (const [rec, text, title] of [[REC_DONE, want.again, null], [REC_QUEUED, want.change, null], [REC_ARCH, want.again, want.archived]]) {
        const { page, errors } = await openPageFor(rec, { locale });
        const e = await entry(page);
        if (e.text !== text || e.title !== title || e.reason !== title) fail(`e ${locale}: ${rec} reads ${JSON.stringify([e.text, e.title, e.reason])}, expected ${JSON.stringify([text, title])}`);
        if (errors.length) fail(`e ${locale}: ${errors.join("; ")}`);
        await page.close();
      }
    }

    // ---- a: a queued run, the lock's life ----
    {
      const { page, errors } = await openPageFor(REC_QUEUED, { clock: true });
      const e = await entry(page);
      if (!e.shown || e.text !== "Change settings…" || e.disabled !== false) {
        fail(`a: queued entry ${JSON.stringify(e)}, expected an enabled "Change settings…"`);
      }
      // The clock stands still from here: the heartbeat's interval starts at
      // this instant.
      await page.clock.pauseAt(Date.now() + 1000);
      await clickEntry(page);
      if (!(await waitUntil(() => lockCalls("POST", TASK_QUEUED).length === 1, 3000))) fail("a: the lock was not acquired on open");
      await page.clock.runFor(300);
      if (!(await waitUntil(() => previews.some((p) => p.rec === REC_QUEUED), 3000))) fail("a: no preview after the open");
      const pv = previews.filter((p) => p.rec === REC_QUEUED);
      const tokA = lastToken(TASK_QUEUED);
      if (pv.length !== 1 || !tokA || pv[0].body.lock_token !== tokA) fail(`a: previews ${JSON.stringify(pv)}, expected one with lock_token ${JSON.stringify(tokA)}`);
      if (!(await dialogOpen(page))) fail("a: the dialog is not open");
      if ((await dialogTitle(page)) !== "Change settings") fail(`a: an unfinished run's dialog is titled ${JSON.stringify(await dialogTitle(page))}`);
      await page.clock.runFor(29_600);
      await page.waitForTimeout(200);
      if (lockCalls("PUT", TASK_QUEUED).length !== 0) fail(`a: ${lockCalls("PUT", TASK_QUEUED).length} heartbeats before 30 s`);
      await page.clock.runFor(100);
      if (!(await waitUntil(() => lockCalls("PUT", TASK_QUEUED).length === 1, 2000))) fail(`a: ${lockCalls("PUT", TASK_QUEUED).length} heartbeats at 30 s, expected 1`);
      await page.clock.runFor(30_000);
      if (!(await waitUntil(() => lockCalls("PUT", TASK_QUEUED).length === 2, 2000))) fail(`a: ${lockCalls("PUT", TASK_QUEUED).length} heartbeats at 60 s, expected 2`);
      const beats = lockCalls("PUT", TASK_QUEUED).map((l) => JSON.stringify(l.body));
      if (!beats.every((b) => b === JSON.stringify({ token: tokA }))) fail(`a: heartbeat bodies ${JSON.stringify(beats)}`);
      await page.clock.resume();
      await page.click("#reprocess-close-btn");
      if (!(await waitUntil(() => lockCalls("DELETE", TASK_QUEUED).length >= 1, 3000))) fail("a: no DELETE on close");
      await page.waitForTimeout(300);
      const dels = lockCalls("DELETE", TASK_QUEUED).map((l) => JSON.stringify(l.body));
      if (JSON.stringify(dels) !== JSON.stringify([JSON.stringify({ token: tokA, changed: false })])) {
        fail(`a: DELETEs ${JSON.stringify(dels)}, expected exactly one {token:${tokA},changed:false}`);
      }
      await page.clock.runFor(60_000);
      await page.waitForTimeout(300);
      if (lockCalls("PUT", TASK_QUEUED).length !== 2) fail(`a: heartbeats went on after the close: ${lockCalls("PUT", TASK_QUEUED).length}`);
      if (errors.length) fail(`a: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- b: a running run, the confirm first ----
    {
      const { page, errors } = await openPageFor(REC_RUNNING);
      const confirms = [];
      let accept = false;
      page.on("dialog", (d) => {
        confirms.push({ type: d.type(), message: d.message() });
        if (accept) d.accept();
        else d.dismiss();
      });
      const e = await entry(page);
      if (e.text !== "Change settings…") fail(`b: running entry reads ${JSON.stringify(e.text)}`);
      await clickEntry(page);
      await waitUntil(() => confirms.length === 1, 3000);
      await page.waitForTimeout(300);
      if (JSON.stringify(confirms) !== JSON.stringify([{ type: "confirm", message: CONFIRM_RUNNING }])) {
        fail(`b: confirms ${JSON.stringify(confirms)}, expected one confirm ${JSON.stringify(CONFIRM_RUNNING)}`);
      }
      if (lockCalls("POST", TASK_RUNNING).length !== 0) fail("b: a dismissed confirm acquired the lock");
      if (await dialogOpen(page)) fail("b: a dismissed confirm opened the dialog");
      accept = true;
      await entry(page);
      await clickEntry(page);
      if (!(await waitUntil(() => lockCalls("POST", TASK_RUNNING).length === 1, 3000))) fail("b: an accepted confirm did not acquire the lock");
      if (!(await waitOpen(page))) fail("b: an accepted confirm did not open the dialog");
      await page.keyboard.press("Escape");
      if (!(await waitUntil(() => lockCalls("DELETE", TASK_RUNNING).length === 1, 3000))) fail("b: no DELETE on close");
      if (errors.length) fail(`b: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- c: being_edited ----
    {
      const { page, errors } = await openPageFor(REC_EDITED);
      await entry(page);
      await clickEntry(page);
      if (!(await waitOpen(page))) fail("c: the dialog did not open on being_edited");
      await page.waitForTimeout(500);
      if ((await errorText(page)) !== BEING_EDITED) fail(`c: message ${JSON.stringify(await errorText(page))}, expected ${JSON.stringify(BEING_EDITED)}`);
      // Every stage is disabled without a preview: pick one by hand.
      await page.evaluate(() => {
        const select = document.getElementById("reprocess-stage");
        select.value = "transcription";
        select.dispatchEvent(new Event("change", { bubbles: true }));
      });
      if (await startEnabled(page)) fail("c: Start is enabled without the lock");
      // A settings change asks no preview and keeps the message.
      await page.click("#diarize-pill");
      await page.waitForTimeout(600);
      if (previews.some((p) => p.rec === REC_EDITED)) fail(`c: previews were sent without the lock: ${previews.filter((p) => p.rec === REC_EDITED).length}`);
      if ((await errorText(page)) !== BEING_EDITED) fail(`c: after a change the message reads ${JSON.stringify(await errorText(page))}`);
      await page.keyboard.press("Escape");
      await page.waitForTimeout(300);
      if (lockCalls("DELETE", TASK_EDITED).length) fail("c: a refused lock was released");
      if (errors.length) fail(`c: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- d: a hidden page ----
    {
      const { page, errors } = await openPageFor(REC_QUEUED);
      await page.evaluate(() => {
        window.__lockFetches = [];
        const real = window.fetch;
        window.fetch = function (input, init) {
          const url = String(input && input.url ? input.url : input);
          if (url.includes("/edit-lock")) window.__lockFetches.push({ url, method: init && init.method, keepalive: Boolean(init && init.keepalive) });
          return real.apply(this, arguments);
        };
      });
      const before = lockCalls("DELETE", TASK_QUEUED).length;
      await entry(page);
      await clickEntry(page);
      if (!(await waitOpen(page))) fail("d: the dialog did not open");
      await waitUntil(() => lockCalls("POST", TASK_QUEUED).length === 2, 3000);
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: false })));
      if (!(await waitUntil(() => lockCalls("DELETE", TASK_QUEUED).length === before + 1, 3000))) fail("d: pagehide sent no DELETE");
      const sent = await page.evaluate(() => window.__lockFetches.filter((f) => f.method === "DELETE"));
      if (sent.length !== 1 || sent[0].keepalive !== true) fail(`d: pagehide DELETEs ${JSON.stringify(sent)}, expected one with keepalive`);
      const body = lockCalls("DELETE", TASK_QUEUED).at(-1).body;
      if (JSON.stringify(body) !== JSON.stringify({ token: lastToken(TASK_QUEUED), changed: false })) fail(`d: pagehide DELETE body ${JSON.stringify(body)}`);
      // Closing afterwards releases nothing twice.
      await page.keyboard.press("Escape");
      await page.waitForTimeout(300);
      if (lockCalls("DELETE", TASK_QUEUED).length !== before + 1) fail(`d: ${lockCalls("DELETE", TASK_QUEUED).length - before} DELETEs after pagehide and close, expected 1`);
      // A real navigation away, from a page the app's service worker
      // controls, as it does every page after the first visit.
      const controlled = await page.waitForFunction(() => Boolean(navigator.serviceWorker.controller), null, { timeout: 5000 })
        .then(() => true, () => false);
      if (!controlled) fail("d: the service worker never took the page over");
      await entry(page);
      await clickEntry(page);
      if (!(await waitOpen(page))) fail("d: the dialog did not open again");
      await waitUntil(() => lockCalls("POST", TASK_QUEUED).length === 3, 3000);
      await page.goto("about:blank");
      if (!(await waitUntil(() => lockCalls("DELETE", TASK_QUEUED).length === before + 2, 3000))) fail("d: leaving the page sent no DELETE");
      else if (JSON.stringify(lockCalls("DELETE", TASK_QUEUED).at(-1).body) !== JSON.stringify({ token: lastToken(TASK_QUEUED), changed: false })) {
        fail(`d: the DELETE on leaving carried ${JSON.stringify(lockCalls("DELETE", TASK_QUEUED).at(-1).body)}`);
      }
      // A closed tab, in a browser that stays open (a second tab of it).
      const context = await browser.newContext({ viewport: { width: 1100, height: 700 } });
      const keeper = await context.newPage();
      await keeper.goto(`${stub.baseUrl}/static/favicon.svg`);
      const tab = await openPageFor(REC_QUEUED, { context });
      await entry(tab.page);
      await clickEntry(tab.page);
      if (!(await waitOpen(tab.page))) fail("d: the dialog did not open in the tab to close");
      await waitUntil(() => lockCalls("POST", TASK_QUEUED).length === 4, 3000);
      await tab.page.close({ runBeforeUnload: true });
      if (!(await waitUntil(() => lockCalls("DELETE", TASK_QUEUED).length === before + 3, 3000))) fail("d: closing the tab sent no DELETE");
      else if (JSON.stringify(lockCalls("DELETE", TASK_QUEUED).at(-1).body) !== JSON.stringify({ token: lastToken(TASK_QUEUED), changed: false })) {
        fail(`d: the DELETE on closing carried ${JSON.stringify(lockCalls("DELETE", TASK_QUEUED).at(-1).body)}`);
      }
      if (tab.errors.length) fail(`d tab: ${tab.errors.join("; ")}`);
      await context.close();
      if (errors.length) fail(`d: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- f: the heartbeat finds the lock lost ----
    {
      const { page, errors } = await openPageFor(REC_LOST, { clock: true });
      await entry(page);
      await page.clock.pauseAt(Date.now() + 1000);
      await clickEntry(page);
      await waitUntil(() => lockCalls("POST", TASK_LOST).length === 1, 3000);
      await page.clock.runFor(300);
      await waitUntil(() => previews.some((p) => p.rec === REC_LOST), 3000);
      await page.selectOption("#reprocess-stage", "transcription");
      if (!(await startEnabled(page))) fail("f: Start is not enabled before the heartbeat");
      await page.clock.runFor(29_700);
      await waitUntil(() => lockCalls("PUT", TASK_LOST).length === 1, 2000);
      const said = await page.waitForFunction((want) => {
        const el = document.getElementById("reprocess-error");
        return el && !el.hidden && el.textContent.trim() === want;
      }, LOCK_LOST, { timeout: 2000, polling: 50 }).then(() => true, () => false);
      if (!said) fail(`f: after lock_lost the message reads ${JSON.stringify(await errorText(page))}`);
      if (await startEnabled(page)) fail("f: Start is enabled after lock_lost");
      await page.clock.runFor(60_000);
      await page.waitForTimeout(300);
      if (lockCalls("PUT", TASK_LOST).length !== 1) fail(`f: ${lockCalls("PUT", TASK_LOST).length} heartbeats, expected the one that found the lock lost`);
      await page.clock.resume();
      await page.keyboard.press("Escape");
      await page.waitForTimeout(300);
      if (lockCalls("DELETE", TASK_LOST).length) fail("f: a lost lock was released");
      if (errors.length) fail(`f: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- g: a Start uses the lock up ----
    {
      const { page, errors } = await openPageFor(REC_QUEUED, { clock: true });
      const deletesBefore = lockCalls("DELETE", TASK_QUEUED).length;
      await entry(page);
      await page.clock.pauseAt(Date.now() + 1000);
      await clickEntry(page);
      await waitUntil(() => lockCalls("POST", TASK_QUEUED).length === 5, 3000);
      const before = previews.length;
      await page.clock.runFor(300);
      await waitUntil(() => previews.length > before, 3000);
      await page.selectOption("#reprocess-stage", "transcription");
      await page.click("#reprocess-start-btn");
      if (!(await waitUntil(() => starts.length === 1, 3000))) fail("g: Start sent nothing");
      else if (starts[0].body.lock_token !== lastToken(TASK_QUEUED)) fail(`g: Start carried lock_token ${JSON.stringify(starts[0].body.lock_token)}`);
      await page.clock.runFor(100);
      let open = true;
      for (let i = 0; i < 30 && open; i += 1) {
        open = await dialogOpen(page);
        if (open) await new Promise((r) => setTimeout(r, 100));
      }
      if (open) fail("g: the dialog stayed open after a 200");
      const putsBefore = lockCalls("PUT", TASK_QUEUED).length;
      await page.clock.runFor(60_000);
      await page.waitForTimeout(300);
      if (lockCalls("PUT", TASK_QUEUED).length !== putsBefore) fail("g: heartbeats went on after the Start");
      if (lockCalls("DELETE", TASK_QUEUED).length !== deletesBefore) fail("g: the lock was released after a Start used it");
      if (errors.length) fail(`g: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
