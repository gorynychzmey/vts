// The reprocess dialog's edit lock when something else happens meanwhile
// (vts-6ybt, Stage 3b Task 5, fix round 1). reprocess-dialog-lock covers the
// ordinary life of the lock. The stub holds an answer until the scenario
// releases it.
//
//  a. Closed during a Start: no DELETE while the Start is under way; a 202
//     sends none either and shows its toast; a 409 sends exactly one and its
//     refusal is a toast. The Start goes with keepalive; with a body over
//     60 KB it does not (the browser refuses larger keepalive bodies).
//  b. A page that goes away during a Start sends no DELETE.
//  c. Closed during a Start and opened again: the old Start's 200 leaves the
//     new dialog open, and a refusal's toast shows above it.
//  d. A heartbeat answered lock_lost during a Start is ignored: the Start's
//     own answer decides.
//  e. A page that goes away while the lock is being acquired: one keepalive
//     DELETE with the token the POST named; back from the page cache, the
//     late answer opens no dialog.
//  f. Back from the page cache, a dialog whose lock went back closes, with no
//     second DELETE.
//  g. The acquire finds the run running, which the page did not know: the
//     confirm comes then; declined, the lock goes back and nothing opens.
//  h. A heartbeat answered 404 (the run was deleted) says so, in en, ru and
//     de, ends the heartbeat and disables Start.
//  i. Without the form's data no lock is taken.
//  j. An acquire that ended in a 5xx or a dropped connection may have taken
//     the lock on the server: the page gives its token back, once. A refusal
//     (409) sends nothing.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "reprocess-dialog-races";

const REC = "0e0e0e0e-5555-4222-8333-000000000001";
const RUN = "0e0e0e0e-5555-4222-8333-0000000000a1";
const REC_BIG = "0e0e0e0e-5555-4222-8333-000000000002";
const RUN_BIG = "0e0e0e0e-5555-4222-8333-0000000000a2";

const STAGES = ["download", "transcription", "diarization", "speaker_matching", "clean_text", "prompts", "delivery"];
const OPTIONS = { language: "en", audio_only: false, transcript: true, diarize: false, prompts: [], delivery: [] };
// An unlisted language is offered as it is and sent back: a body over 60 KB.
const BIG_OPTIONS = { ...OPTIONS, language: "x".repeat(62_000) };

const UUID4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const CONFIRM_RUNNING = "The task is already running; if you change the settings it will be restarted.";
const PAUSING = "The task is pausing. Try again in a moment.";
const PENDING = "Changes will apply after the current step";
const FORM_DATA = "Couldn't load your prompts and destinations — close and try again";
const RUN_GONE = {
  en: "The task was deleted. Close this dialog.",
  ru: "Задача удалена. Закройте этот диалог.",
  de: "Die Aufgabe wurde gelöscht. Schließen Sie diesen Dialog.",
};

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

const taskRow = (id, options) => ({
  id, status: "queued", options, steps: [], stats: {}, created_at: "2026-12-12T10:00:00Z", capabilities: {},
});

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const locks = []; // {method, body} of every edit-lock call
  const previews = [];
  const starts = []; // {body, answer(status, body)}: held until answered
  const acquires = []; // {body, answer()} while `hold.acquire`
  const hold = { acquire: false };
  const say = { mode: "queued", acquire: "ok", put: [200, { expires_at: "2026-12-17T10:02:00Z" }] };
  const blocks = [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }];
  const seen = { seen_at: "2026-12-12T11:00:00Z", state: "processing" };
  const routes = recordApi(
    [recording(REC, { ...seen, options: OPTIONS }), recording(REC_BIG, { ...seen, options: BIG_OPTIONS })],
    { [REC]: blocks, [REC_BIG]: blocks },
  );
  for (const [rec, task, options] of [[REC, RUN, OPTIONS], [REC_BIG, RUN_BIG, BIG_OPTIONS]]) {
    routes[`/api/tasks/${task}`] = taskRow(task, options);
    routes[`/api/recordings/${rec}/runs`] = [taskRow(task, options)];
  }
  let failPrompts = false;
  const wav = silentWav(4);
  const stub = await startRecordServer({
    api: {
      ...routes,
      "/api/prompts": [],
      "/api/presets": [],
      "/api/me/default_preset": {},
      "/api/delivery-adapters": { adapters: [] },
      "/api/delivery-targets": [],
      "/api/delivery-credentials": [],
    },
    media: { [`/api/recordings/${REC}/media`]: wav, [`/api/recordings/${REC_BIG}/media`]: wav },
    async onRequest(req, res, { path }) {
      if (/^\/api\/tasks\/[^/]+\/edit-lock$/.test(path)) {
        const body = await readBody(req);
        locks.push({ method: req.method, body });
        if (req.method === "POST") {
          // The server takes the page's token, or makes one.
          const given = (body && body.token) || `made-${locks.length}`;
          locks.at(-1).token = given;
          const answer = () => json(res, { token: given, expires_at: "2026-12-17T10:02:00Z", mode: say.mode });
          if (say.acquire === "500") { json(res, { detail: "boom" }, 500); return true; }
          if (say.acquire === "drop") { req.socket.destroy(); return true; }
          if (hold.acquire) acquires.push({ body, answer });
          else answer();
        } else if (req.method === "PUT") {
          json(res, say.put[1], say.put[0]);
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
          previews.push(body);
          json(res, { first_changed: null, stages: STAGES.map((stage) => ({ stage, selectable: true })), error: null });
        } else {
          starts.push({ body, answer: (status, answer) => json(res, answer, status) });
        }
        return true;
      }
      if (path === "/api/prompts" && failPrompts) {
        json(res, { detail: "boom" }, 500);
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  const expected = (p, s) => (/\/edit-lock$/.test(p) && (s === 409 || s === 404 || s === 500))
    || (/\/reprocess$/.test(p) && s === 409) || (p === "/api/prompts" && s === 500);
  const count = (method) => locks.filter((l) => l.method === method).length;
  const token = () => locks.filter((l) => l.method === "POST").at(-1)?.token;

  async function openPageFor(rec = REC, { clock = false, locale = "en" } = {}) {
    locks.length = 0;
    previews.length = 0;
    starts.length = 0;
    acquires.length = 0;
    Object.assign(hold, { acquire: false });
    Object.assign(say, { mode: "queued", acquire: "ok", put: [200, { expires_at: "2026-12-17T10:02:00Z" }] });
    const opened = await openRecordPage(browser, `${stub.baseUrl}/r/${rec}`, {
      allowStatus: expected, clock,
      // Every request that writes: its method, path and keepalive flag.
      init: `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}
        window.__sent = [];
        const realFetch = window.fetch;
        window.fetch = function (input, init) {
          const method = (init && init.method) || "GET";
          if (method !== "GET") window.__sent.push({ method, path: String(input).split("?")[0], keepalive: Boolean(init.keepalive) });
          return realFetch.apply(this, arguments);
        };`,
    });
    const ready = await opened.page.waitForFunction(
      () => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"),
      null, { timeout: 8000 },
    ).then(() => true, () => false);
    if (!ready) fail(`${rec}: the page never came up`);
    return opened;
  }

  const clickEntry = async (page) => {
    await page.click("#record-actions .record-menu-btn", { timeout: 3000 });
    await page.click('#record-actions .btn-menu.open [data-action="reprocess"]', { timeout: 2000 });
  };
  const waitDialog = (page, open) => page.waitForFunction((want) => {
    const inDialog = Boolean(document.getElementById("task-form").closest("#reprocess-dialog"));
    return document.getElementById("reprocess-dialog").open === want && inDialog === want;
  }, open, { timeout: 3000, polling: 50 }).then(() => true, () => false);
  const isOpen = (page) => page.evaluate(() => document.getElementById("reprocess-dialog").open);
  const startReady = (page) => page.waitForFunction(
    () => !document.getElementById("reprocess-start-btn").disabled, null, { timeout: 3000, polling: 50 },
  ).then(() => true, () => false);
  const errorIs = (page, want) => page.waitForFunction((w) => {
    const el = document.getElementById("reprocess-error");
    return el && !el.hidden && el.textContent.trim() === w;
  }, want, { timeout: 3000, polling: 50 }).then(() => true, () => false);
  // The toast's text, shown on top of whatever is open.
  const toastIs = (page, want) => page.waitForFunction((w) => {
    const el = document.getElementById("app-toast");
    return el && !el.hidden && el.matches(":popover-open") && el.textContent.trim() === w;
  }, want, { timeout: 3000, polling: 50 }).then(() => true, () => false);
  const sent = (page, method, end) => page.evaluate(([m, e]) => window.__sent.filter((f) => f.method === m && f.path.endsWith(e)), [method, end]);
  // A round trip after which a request the page made before it has arrived.
  const flush = (page) => page.evaluate(() => fetch("/api/me").then((r) => r.text()));

  // Open the dialog, pick a stage and press Start; the answer is held.
  async function openAndStart(page, label) {
    await clickEntry(page);
    if (!(await waitDialog(page, true))) fail(`${label}: the dialog did not open`);
    await page.waitForFunction(() => !document.querySelector('#reprocess-stage option[value="transcription"]').disabled, null, { timeout: 3000, polling: 50 });
    await page.selectOption("#reprocess-stage", "transcription");
    const n = starts.length;
    await page.click("#reprocess-start-btn");
    if (!(await waitUntil(() => starts.length === n + 1, 3000))) fail(`${label}: Start sent nothing`);
  }

  // A step that throws is that step's failure; the others still run.
  async function step(label, fn) {
    try {
      await fn();
    } catch (err) {
      fail(`${label}: threw: ${err.message.split("\n")[0]}`);
    }
  }

  try {
    // ---- a: closed during a Start ----
    for (const [label, status, answer, deletes, toast] of [
      ["a 202", 202, { applied: false, pending: true }, 0, PENDING],
      ["a 409", 409, { detail: "pausing" }, 1, PAUSING],
    ]) {
      await step(label, async () => {
        const { page, errors } = await openPageFor();
        await openAndStart(page, label);
        const tok = token();
        if (!UUID4.test(String(tok))) fail(`${label}: the acquire named the token ${JSON.stringify(tok)}, expected a random UUID`);
        if (starts[0]?.body.lock_token !== tok) fail(`${label}: Start carried ${JSON.stringify(starts[0]?.body.lock_token)}, expected ${JSON.stringify(tok)}`);
        const post = await sent(page, "POST", "/reprocess");
        if (JSON.stringify(post.map((p) => p.keepalive)) !== "[true]") fail(`${label}: Start's keepalive ${JSON.stringify(post)}`);
        await page.keyboard.press("Escape");
        if (!(await waitDialog(page, false))) fail(`${label}: Escape did not close the dialog during a Start`);
        await flush(page);
        if (count("DELETE") !== 0) fail(`${label}: closing released the lock the Start is using`);
        starts[0]?.answer(status, answer);
        if (!(await toastIs(page, toast))) fail(`${label}: no toast ${JSON.stringify(toast)}: ${await page.evaluate(() => document.getElementById("app-toast")?.outerHTML)}`);
        if (deletes) await waitUntil(() => count("DELETE") >= deletes, 3000);
        await flush(page);
        const dels = locks.filter((l) => l.method === "DELETE").map((l) => l.body);
        const want = deletes ? [{ token: tok, changed: false }] : [];
        if (JSON.stringify(dels) !== JSON.stringify(want)) fail(`${label}: DELETEs ${JSON.stringify(dels)}, expected ${JSON.stringify(want)}`);
        if (errors.length) fail(`${label}: ${errors.join("; ")}`);
        await page.close();
      });
    }
    await step("a big", async () => {
      const { page, errors } = await openPageFor(REC_BIG);
      await openAndStart(page, "a big");
      if (starts[0]?.body.options.language.length !== 62_000) fail("a big: the Start's body is not over 60 KB; the case proves nothing");
      const post = await sent(page, "POST", "/reprocess");
      if (JSON.stringify(post.map((p) => p.keepalive)) !== "[false]") fail(`a big: Start's keepalive ${JSON.stringify(post)}, expected false`);
      starts[0]?.answer(200, { applied: true });
      if (!(await waitDialog(page, false))) fail("a big: a 200 did not close the dialog");
      if (errors.length) fail(`a big: ${errors.join("; ")}`);
      await page.close();
    });

    // ---- b: the page goes away during a Start ----
    await step("b", async () => {
      const { page, errors } = await openPageFor();
      await openAndStart(page, "b");
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: false })));
      await flush(page);
      if (count("DELETE") !== 0) fail("b: pagehide released the lock the Start is using");
      starts[0]?.answer(200, { applied: true });
      if (!(await waitDialog(page, false))) fail("b: a 200 did not close the dialog");
      if (count("DELETE") !== 0) fail("b: the lock was released after the Start used it");
      if (errors.length) fail(`b: ${errors.join("; ")}`);
      await page.close();
    });

    // ---- c: closed during a Start, opened again ----
    for (const [label, status, answer] of [["c 200", 200, { applied: true }], ["c 409", 409, { detail: "pausing" }]]) {
      await step(label, async () => {
        const { page, errors } = await openPageFor();
        await openAndStart(page, label);
        const old = token();
        await page.keyboard.press("Escape");
        await waitDialog(page, false);
        await clickEntry(page);
        if (!(await waitDialog(page, true))) fail(`${label}: the dialog did not open again`);
        if (token() === old) fail(`${label}: the second open named the first one's token`);
        const reads = stub.requests.filter((u) => u === `/api/recordings/${REC}`).length;
        starts[0]?.answer(status, answer);
        if (status === 200) {
          if (!(await waitUntil(() => stub.requests.filter((u) => u === `/api/recordings/${REC}`).length > reads, 3000))) fail(`${label}: the page did not re-read after the old Start`);
        } else {
          if (!(await toastIs(page, PAUSING))) fail(`${label}: the old Start's refusal is not shown over the new dialog`);
          await waitUntil(() => count("DELETE") >= 1, 3000);
        }
        await flush(page);
        if (!(await isOpen(page))) fail(`${label}: the old Start's answer closed the new dialog`);
        const dels = locks.filter((l) => l.method === "DELETE").map((l) => l.body?.token);
        const want = status === 200 ? [] : [old];
        if (JSON.stringify(dels) !== JSON.stringify(want)) fail(`${label}: released ${JSON.stringify(dels)}, expected ${JSON.stringify(want)}`);
        const inline = await page.evaluate(() => document.getElementById("reprocess-error").textContent);
        if (inline !== "") fail(`${label}: the new dialog shows the old Start's message ${JSON.stringify(inline)}`);
        if (errors.length) fail(`${label}: ${errors.join("; ")}`);
        await page.close();
      });
    }

    // ---- d: lock_lost from a heartbeat during a Start ----
    await step("d", async () => {
      const { page, errors } = await openPageFor(REC, { clock: true });
      await openAndStart(page, "d");
      say.put = [409, { detail: "lock_lost" }];
      await page.clock.runFor(30_000);
      if (!(await waitUntil(() => count("PUT") >= 1, 3000))) fail("d: no heartbeat during the Start");
      await flush(page);
      const during = await page.evaluate(() => document.getElementById("reprocess-error").textContent);
      if (during !== "") fail(`d: the heartbeat's answer shows during the Start: ${JSON.stringify(during)}`);
      starts[0]?.answer(409, { detail: "pausing" });
      if (!(await errorIs(page, PAUSING))) fail("d: the Start's own refusal is not shown");
      if (!(await startReady(page))) fail("d: Start stayed disabled after a refusal that allows another try");
      if (errors.length) fail(`d: ${errors.join("; ")}`);
      await page.close();
    });

    // ---- e: the page goes away during the acquire ----
    await step("e", async () => {
      const { page, errors } = await openPageFor();
      hold.acquire = true;
      await clickEntry(page);
      if (!(await waitUntil(() => acquires.length === 1, 3000))) fail("e: the lock was not asked for");
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true })));
      await waitUntil(() => count("DELETE") >= 1, 3000);
      const dels = locks.filter((l) => l.method === "DELETE").map((l) => l.body);
      const want = [{ token: acquires[0]?.body?.token, changed: false }];
      if (!want[0].token || JSON.stringify(dels) !== JSON.stringify(want)) fail(`e: pagehide sent ${JSON.stringify(dels)}, expected ${JSON.stringify(want)}`);
      const wire = await sent(page, "DELETE", "/edit-lock");
      if (JSON.stringify(wire.map((d) => d.keepalive)) !== "[true]") fail(`e: the DELETE's keepalive ${JSON.stringify(wire)}`);
      // Back from the page cache: the late answer opens nothing, and the
      // entry works again.
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
      acquires[0]?.answer();
      await flush(page);
      if (await isOpen(page)) fail("e: a lock already given back opened the dialog");
      hold.acquire = false;
      await clickEntry(page);
      if (!(await waitDialog(page, true))) fail("e: the entry does not open the dialog afterwards");
      if (count("DELETE") !== 1) fail(`e: ${count("DELETE")} DELETEs, expected 1`);
      if (errors.length) fail(`e: ${errors.join("; ")}`);
      await page.close();
    });

    // ---- f: back from the page cache ----
    await step("f", async () => {
      const { page, errors } = await openPageFor();
      await clickEntry(page);
      if (!(await waitDialog(page, true))) fail("f: the dialog did not open");
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true })));
      if (!(await waitUntil(() => count("DELETE") === 1, 3000))) fail("f: pagehide sent no DELETE");
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true })));
      if (!(await waitDialog(page, false))) fail("f: the dialog stayed open without its lock");
      await flush(page);
      if (count("DELETE") !== 1) fail(`f: ${count("DELETE")} DELETEs, expected 1`);
      if (errors.length) fail(`f: ${errors.join("; ")}`);
      await page.close();
    });

    // ---- g: the run turned out to be running ----
    await step("g", async () => {
      const { page, errors } = await openPageFor();
      const confirms = [];
      let accept = false;
      page.on("dialog", (d) => {
        confirms.push({ message: d.message(), acquired: count("POST") });
        if (accept) void d.accept();
        else void d.dismiss();
      });
      say.mode = "running";
      await clickEntry(page);
      await waitUntil(() => count("DELETE") === 1, 3000);
      if (JSON.stringify(confirms) !== JSON.stringify([{ message: CONFIRM_RUNNING, acquired: 1 }])) fail(`g: confirms ${JSON.stringify(confirms)}`);
      const dels = locks.filter((l) => l.method === "DELETE").map((l) => l.body);
      if (JSON.stringify(dels) !== JSON.stringify([{ token: token(), changed: false }])) fail(`g: a declined confirm released ${JSON.stringify(dels)}`);
      if (await isOpen(page)) fail("g: a declined confirm opened the dialog");
      accept = true;
      await clickEntry(page);
      if (!(await waitDialog(page, true))) fail("g: an accepted confirm did not open the dialog");
      if (confirms.length !== 2) fail(`g: ${confirms.length} confirms over two opens, expected 2`);
      if (count("DELETE") !== 1) fail(`g: ${count("DELETE")} DELETEs, expected 1`);
      if (errors.length) fail(`g: ${errors.join("; ")}`);
      await page.close();
    });

    // ---- h: the run is gone ----
    for (const locale of ["en", "ru", "de"]) {
      await step(`h ${locale}`, async () => {
        const { page, errors } = await openPageFor(REC, { clock: true, locale });
        await clickEntry(page);
        if (!(await waitDialog(page, true))) fail(`h ${locale}: the dialog did not open`);
        await page.waitForFunction(() => !document.querySelector('#reprocess-stage option[value="transcription"]').disabled, null, { timeout: 3000, polling: 50 });
        await page.selectOption("#reprocess-stage", "transcription");
        if (!(await startReady(page))) fail(`h ${locale}: Start is not enabled before the heartbeat`);
        say.put = [404, { detail: "Task not found" }];
        await page.clock.runFor(30_000);
        if (!(await errorIs(page, RUN_GONE[locale]))) fail(`h ${locale}: the message reads ${JSON.stringify(await page.evaluate(() => document.getElementById("reprocess-error").textContent))}`);
        if (await page.evaluate(() => !document.getElementById("reprocess-start-btn").disabled)) fail(`h ${locale}: Start is enabled for a deleted run`);
        const beats = count("PUT");
        await page.clock.runFor(60_000);
        await page.keyboard.press("Escape");
        if (!(await waitDialog(page, false))) fail(`h ${locale}: the dialog did not close`);
        await flush(page);
        if (count("PUT") !== beats || count("DELETE") !== 0) fail(`h ${locale}: ${count("PUT") - beats} more heartbeats and ${count("DELETE")} DELETEs for a deleted run`);
        if (errors.length) fail(`h ${locale}: ${errors.join("; ")}`);
        await page.close();
      });
    }

    // ---- i: no form data, no lock ----
    await step("i", async () => {
      const { page, errors } = await openPageFor();
      failPrompts = true;
      await clickEntry(page);
      if (!(await waitDialog(page, true))) fail("i: the dialog did not open");
      if (!(await errorIs(page, FORM_DATA))) fail("i: the message does not say why");
      await page.keyboard.press("Escape");
      await waitDialog(page, false);
      await flush(page);
      if (locks.length) fail(`i: lock calls without the form's data: ${JSON.stringify(locks)}`);
      failPrompts = false;
      const real = errors.filter((e) => !e.includes("Failed to load prompts"));
      if (real.length) fail(`i: ${real.join("; ")}`);
      await page.close();
    });

    // ---- j: an acquire that failed without a refusal ----
    for (const how of ["500", "drop"]) {
      await step(`j ${how}`, async () => {
        const { page, errors } = await openPageFor();
        say.acquire = how;
        await clickEntry(page);
        if (!(await waitDialog(page, true))) fail(`j ${how}: the dialog did not open with the failure`);
        if (!(await waitUntil(() => count("DELETE") === 1, 3000))) fail(`j ${how}: ${count("DELETE")} DELETEs after an acquire that failed, expected 1`);
        await flush(page);
        const dels = locks.filter((l) => l.method === "DELETE").map((l) => l.body);
        if (JSON.stringify(dels) !== JSON.stringify([{ token: token(), changed: false }])) fail(`j ${how}: released ${JSON.stringify(dels)}`);
        await page.keyboard.press("Escape");
        await waitDialog(page, false);
        await flush(page);
        if (count("DELETE") !== 1) fail(`j ${how}: closing sent a second DELETE (${count("DELETE")})`);
        const real = errors.filter((e) => !/Failed to load resource|ERR_|net::/.test(e));
        if (real.length) fail(`j ${how}: ${real.join("; ")}`);
        await page.close();
      });
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
