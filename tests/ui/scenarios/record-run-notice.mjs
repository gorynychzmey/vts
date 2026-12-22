// The recording page's notice about a stopped run (vts-6ybt), under the
// header. The run can be continued from the page, by the Processing row's own
// action:
//
//  1. A failed rerun whose recording shows its previous version again: says
//     so, with the error, and offers Retry. A failed first run: "Processing
//     failed." with the error and Retry. A paused run: its line from the
//     Processing row and Resume. In en, ru and de, light and dark, at 375 px
//     and wide: nothing runs past the window.
//  2. Retry sends one POST /api/tasks/resume for the run; the notice goes
//     when the re-read finds the run going on, and also when an event from
//     elsewhere says so. A click while the request is on its way sends
//     nothing more.
//  3. A refusal is a toast, as on the row, and the notice stays.
//  4. A finished, a running and a queued run show none. A run whose delete
//     did not finish says what happened but offers no Retry (the server
//     refuses it).
//  5. "About processing" shows a failed run's error, and none for others.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-run-notice";

const REC = "0a0a0a0a-9999-4222-8333-000000000001";
const RUN = "0a0a0a0a-9999-4222-8333-0000000000a1";
const FIRST = "0a0a0a0a-9999-4222-8333-0000000000a0";
const ERROR = "whisper: ErrorDeviceLost while running segment 14 of 120";
const SAYS = {
  en: {
    parked: "Reprocessing failed; the previous version is shown.", first: "Processing failed.",
    retry: "Retry", resume: "Resume", paused: "Paused",
  },
  ru: {
    parked: "Повторная обработка не удалась, показана прежняя версия.", first: "Обработка не удалась.",
    retry: "Повторить", resume: "Продолжить", paused: "Пауза",
  },
  de: {
    parked: "Die erneute Verarbeitung ist fehlgeschlagen; angezeigt wird die vorherige Version.",
    first: "Die Verarbeitung ist fehlgeschlagen.",
    retry: "Erneut versuchen", resume: "Fortsetzen", paused: "Pausiert",
  },
};

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const step = (name, status) => ({ name, status, attempt: 1, started_at: null, finished_at: null, message: null });
  const task = (id, status, extra = {}) => ({
    id, status, recording_id: REC, options: { transcript: true, prompts: [] }, stats: {}, capabilities: {},
    steps: [step("download", "completed"), step("transcribe_segments", status === "failed" ? "failed" : "pending")],
    created_at: "2026-12-12T10:00:00Z", updated_at: "2026-12-12T10:00:00Z", error_message: null, failure_code: null, ...extra,
  });
  let world = {};
  const setWorld = (kind, extra = {}) => {
    const first = task(FIRST, "completed", { created_at: "2026-12-11T10:00:00Z" });
    const failed = { error_message: ERROR, ...extra };
    const rerun = { ...failed, options: { transcript: true, prompts: [], base_version: "v1", ...(extra.options || {}) } };
    const [run1, runs, parked, source] = {
      parked: () => { const r = task(RUN, "failed", rerun); return [r, [r, first], true, FIRST]; },
      first: () => { const r = task(RUN, "failed", failed); return [r, [r], false, RUN]; },
      paused: () => { const r = task(RUN, "paused"); return [r, [r], false, RUN]; },
      running: () => { const r = task(RUN, "running"); return [r, [r], false, RUN]; },
      queued: () => { const r = task(RUN, "queued"); return [r, [r], false, RUN]; },
      completed: () => { const r = task(RUN, "completed"); return [r, [r], false, RUN]; },
    }[kind]();
    const rec = recording(REC, {
      source_task_id: source, state: kind === "completed" || parked ? "complete" : kind === "first" ? "incomplete" : "processing",
      seen_at: "2026-12-12T11:00:00Z", newest_run: { id: run1.id, status: run1.status, parked },
    });
    world = { rec, runs, tasks: { [RUN]: run1, [FIRST]: first } };
  };
  const resumes = [];
  let resume = null; // (res) => answer
  const json = (res, body, status = 200) => {
    res.statusCode = status;
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify(body));
    return true;
  };
  setWorld("parked");
  const stub = await startRecordServer({
    api: recordApi([recording(REC, {})], { [REC]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }] }),
    media: { [`/api/recordings/${REC}/media`]: silentWav(4) },
    onRequest: (req, res, { path }) => {
      if (path === "/api/tasks/resume") {
        let data = "";
        req.on("data", (c) => { data += c; });
        req.on("end", () => { resumes.push(JSON.parse(data)); resume(res); });
        return true;
      }
      if (path === `/api/recordings/${REC}`) return json(res, world.rec);
      if (path === `/api/recordings/${REC}/runs`) return json(res, world.runs);
      const m = /^\/api\/tasks\/([^/]+)$/.exec(path);
      if (m && world.tasks[m[1]]) return json(res, world.tasks[m[1]]);
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  const open = async (locale = "en", viewport = { width: 1100, height: 800 }, theme = "light") => {
    const opened = await openRecordPage(browser, `${stub.baseUrl}/r/${REC}`, {
      viewport, allowStatus: (p, s) => s === 404 && p.startsWith("/api/"),
      init: `try { localStorage.setItem("vts_locale", "${locale}"); localStorage.setItem("vts_theme", "${theme}"); } catch {}`,
    });
    await opened.page.waitForFunction(() => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"), null, { timeout: 8000 });
    return opened;
  };
  const notice = (page) => page.evaluate(() => {
    const el = document.getElementById("record-notice");
    if (!el || !el.getClientRects().length) return null;
    const button = el.querySelector("button");
    const box = el.getBoundingClientRect();
    const inside = [el, ...el.querySelectorAll("*")].every((n) => {
      const r = n.getBoundingClientRect();
      return !r.width || (r.left >= 0 && r.right <= document.documentElement.clientWidth);
    });
    return {
      title: el.querySelector(".record-notice-title").textContent,
      detail: el.querySelector(".record-notice-detail").textContent,
      action: button.getClientRects().length ? button.textContent.trim() : null,
      under: box.top >= document.getElementById("record-title").getBoundingClientRect().bottom,
      above: box.bottom <= document.getElementById("record-tabs").getBoundingClientRect().top,
      inside, sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });
  const gone = (page) => page.waitForFunction(() => document.getElementById("record-notice").hidden, null, { timeout: 4000 })
    .then(() => true, () => false);
  const push = (status, extra = {}) => stub.push("task_status", { task_id: RUN, data: { status, recording_id: REC, ...extra } });
  try {
    // ---- 1 ----
    for (const [locale, text] of Object.entries(SAYS)) {
      for (const [viewport, theme] of [[{ width: 375, height: 700 }, "dark"], [{ width: 1100, height: 800 }, "light"]]) {
        for (const [kind, title, action] of [["parked", text.parked, text.retry], ["first", text.first, text.retry], ["paused", null, text.resume]]) {
          setWorld(kind);
          const { page, errors } = await open(locale, viewport, theme);
          const at = `1 ${locale} ${viewport.width} ${kind}`;
          const n = await notice(page);
          if (!n) fail(`${at}: no notice`);
          else {
            if (title && n.title !== title) fail(`${at}: it says ${JSON.stringify(n.title)}`);
            if (!title && !n.title.startsWith(text.paused)) fail(`${at}: it says ${JSON.stringify(n.title)}`);
            if (n.detail !== (kind === "paused" ? "" : ERROR)) fail(`${at}: the detail is ${JSON.stringify(n.detail)}`);
            if (n.action !== action) fail(`${at}: it offers ${JSON.stringify(n.action)}`);
            if (!n.under || !n.above || !n.inside || n.sideways > 0) fail(`${at}: misplaced ${JSON.stringify(n)}`);
          }
          if (errors.length) fail(`${at}: ${errors.join("; ")}`);
          await page.close();
        }
      }
    }
    // ---- 2 ----
    {
      setWorld("parked");
      const { page, errors } = await open();
      let release;
      const held = new Promise((r) => { release = r; });
      resume = async (res) => { await held; setWorld("running"); json(res, { results: { [RUN]: "queued" } }); };
      await page.click("#record-notice button");
      await page.click("#record-notice button", { force: true });
      if (!(await waitUntil(() => resumes.length === 1, 3000))) fail(`2: Retry sent ${resumes.length} requests`);
      release();
      if (!(await gone(page))) fail("2: the notice stays although the run goes on");
      if (JSON.stringify(resumes) !== JSON.stringify([{ task_ids: [RUN] }])) fail(`2: Retry sent ${JSON.stringify(resumes)}`);
      if (await page.evaluate(() => !document.getElementById("app-toast").hidden)) fail("2: a Retry that worked shows a toast");
      // Failed again, then continued from another tab.
      setWorld("parked");
      push("failed", { error: ERROR });
      const back = await page.waitForFunction(() => !document.getElementById("record-notice").hidden, null, { timeout: 4000 }).then(() => true, () => false);
      if (!back) fail("2: a run that failed while the page is open shows no notice");
      setWorld("queued");
      push("queued");
      if (!(await gone(page))) fail("2: the notice stays although the run was continued elsewhere");
      if (errors.length) fail(`2: ${errors.join("; ")}`);
      await page.close();
    }
    // ---- 3 ----
    for (const [locale, want] of [["en", "Could not continue the task: The task is being deleted."],
      ["ru", "Не удалось продолжить задачу: Задача удаляется."], ["de", null]]) {
      setWorld("parked");
      resumes.length = 0;
      resume = (res) => json(res, { results: { [RUN]: "cannot_resume:being_deleted" } });
      const { page, errors } = await open(locale);
      await page.click("#record-notice button");
      const toast = await page.waitForFunction(() => {
        const el = document.getElementById("app-toast");
        return el && !el.hidden && el.textContent;
      }, null, { timeout: 3000 }).then((h) => h.jsonValue(), () => "");
      const expected = want ?? await page.evaluate(() => t("resume.failed", { reason: t("reprocess.error.being_deleted") }));
      if (toast !== expected) fail(`3 ${locale}: the refusal reads ${JSON.stringify(toast)}, expected ${JSON.stringify(expected)}`);
      // The audio bar is fixed at the foot of a wide page; the toast stands above it.
      const gap = await page.evaluate(() => {
        const bar = document.querySelector(".record-media.is-audio").getBoundingClientRect();
        return bar.top - document.getElementById("app-toast").getBoundingClientRect().bottom;
      });
      if (!(gap >= 0)) fail(`3 ${locale}: the toast covers the player by ${-gap}px`);
      const again = await page.waitForFunction(() => !document.querySelector("#record-notice button").disabled, null, { timeout: 3000 }).then(() => true, () => false);
      if (!again || !(await notice(page))) fail(`3 ${locale}: after a refusal the notice cannot be used again`);
      if (errors.length) fail(`3 ${locale}: ${errors.join("; ")}`);
      await page.close();
    }
    // ---- 4 ----
    for (const kind of ["completed", "running", "queued"]) {
      setWorld(kind);
      const { page } = await open();
      if (await notice(page)) fail(`4: a ${kind} run shows ${JSON.stringify(await notice(page))}`);
      await page.close();
    }
    {
      setWorld("parked", { options: { delete_requested: true } });
      const { page } = await open();
      const n = await notice(page);
      if (!n || n.title !== SAYS.en.parked || n.action !== null) fail(`4: a run whose delete did not finish shows ${JSON.stringify(n)}`);
      await page.close();
    }
    // ---- 5 ----
    {
      setWorld("parked");
      const { page } = await open();
      await page.click('#record-tabs .tab-btn[data-tab="processing"]');
      const rows = await page.evaluate(() => [...document.querySelectorAll(".record-run")].map((run) => {
        run.open = true;
        const row = run.querySelector(".about-row-error");
        return row && row.lastElementChild.getClientRects().length ? row.textContent.replace(/\s+/g, " ").trim() : null;
      }));
      if (JSON.stringify(rows) !== JSON.stringify([`Error ${ERROR}`, null])) fail(`5: About processing shows ${JSON.stringify(rows)}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
