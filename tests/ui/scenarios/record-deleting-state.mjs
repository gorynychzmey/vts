// "Deleting…" on the recording page (vts-6ybt, carry 8 of Stage 3a): a run a
// worker holds is deleted by the worker, so DELETE answers "deleting" and the
// run stays until its `deleted` event.
//
//  1. Cancel processing answered "deleting": the page says "Deleting…" and
//     disables Change settings…, Cancel processing and Delete, each titled
//     "Deleting…"; Rename stays enabled. The run's `deleted` event
//     (and the re-read without it) ends the state: the note goes and the
//     entries are enabled again.
//  2. Delete answered "deleting": the tab stays, "Deleting…" shows.
//  3. A page opened on a run the server marks for deletion
//     (options.delete_requested) says so at once, in en, ru and de.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-deleting-state";

const REC = "0b0b0b0b-6666-4222-8333-000000000001";
const OLD = "0b0b0b0b-6666-4222-8333-0000000000a1";
const RERUN = "0b0b0b0b-6666-4222-8333-0000000000a2";

const NOTE = { en: "Deleting…", ru: "Удаляется…", de: "Wird gelöscht…" };
// Archive is not offered under a paused run at all.
const DISABLED = ["reprocess", "cancel", "delete"];

function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

function readBody(req) {
  return new Promise((resolve) => {
    let data = "";
    req.on("data", (chunk) => { data += chunk; });
    req.on("end", () => {
      try { resolve(JSON.parse(data || "null")); } catch { resolve(data); }
    });
  });
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const blocks = [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }];
  const rec = recording(REC, { source_task_id: OLD, seen_at: "2026-12-12T11:00:00Z", options: { transcript: true } });
  const old = { id: OLD, status: "completed", options: { transcript: true }, steps: [], stats: {}, created_at: "2026-12-12T10:00:00Z", capabilities: {} };
  // The rerun: paused, then marked for deletion, then gone.
  const state = { rerun: "paused", marked: false, gone: false, deleteAnswer: "deleting" };
  const rerun = () => ({
    id: RERUN, status: state.rerun, steps: [], stats: {}, created_at: "2026-12-13T10:00:00Z", capabilities: {},
    options: { transcript: true, base_version: "v1", ...(state.marked ? { delete_requested: true } : {}) },
  });
  const deletes = [];
  const stub = await startRecordServer({
    api: recordApi([rec], { [REC]: blocks }),
    media: { [`/api/recordings/${REC}/media`]: silentWav(4) },
    async onRequest(req, res, { path }) {
      if (req.method === "GET" && path === `/api/recordings/${REC}/runs`) {
        json(res, state.gone ? [old] : [rerun(), old]);
        return true;
      }
      if (req.method === "GET" && path === `/api/tasks/${RERUN}`) {
        if (state.gone) json(res, { detail: "Not Found" }, 404);
        else json(res, rerun());
        return true;
      }
      if (req.method === "GET" && path === `/api/tasks/${OLD}`) {
        json(res, old);
        return true;
      }
      if (req.method === "DELETE") {
        const body = await readBody(req);
        deletes.push({ path, body });
        state.marked = true;
        if (path === "/api/tasks") json(res, { results: { [RERUN]: "deleting" } });
        else json(res, { status: state.deleteAnswer });
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  const expected = (p, s) => p === `/api/tasks/${RERUN}` && s === 404;

  async function open(locale = "en") {
    const opened = await openRecordPage(browser, `${stub.baseUrl}/r/${REC}`, {
      allowStatus: expected,
      init: `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}`,
    });
    opened.page.on("dialog", (d) => d.accept());
    const ready = await opened.page.waitForFunction(
      () => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"),
      null, { timeout: 8000 },
    ).then(() => true, () => false);
    if (!ready) fail(`${locale}: the page never came up`);
    return opened;
  }

  // The note and the menu's entries: {action: [hidden, disabled, title]}.
  async function view(page) {
    await page.click("#record-actions .record-menu-btn");
    await page.waitForFunction(() => document.querySelector("#record-actions .btn-menu.open"), null, { timeout: 2000 });
    const v = await page.evaluate(() => {
      const note = document.getElementById("record-deleting");
      const entries = {};
      for (const el of document.querySelectorAll("#record-actions .record-menu [data-action]")) {
        entries[el.dataset.action] = { shown: el.getClientRects().length > 0, disabled: el.disabled, title: el.getAttribute("title") };
      }
      return { note: note && !note.hidden ? note.textContent.trim() : null, entries };
    });
    await page.keyboard.press("Escape");
    return v;
  }

  function expectDeleting(label, v, locale = "en") {
    if (v.note !== NOTE[locale]) fail(`${label}: the note reads ${JSON.stringify(v.note)}, expected ${JSON.stringify(NOTE[locale])}`);
    for (const action of DISABLED) {
      const e = v.entries[action];
      if (!e || !e.shown || e.disabled !== true || e.title !== NOTE[locale]) fail(`${label}: ${action} ${JSON.stringify(e)}, expected shown, disabled, titled ${JSON.stringify(NOTE[locale])}`);
    }
    if (v.entries.rename?.disabled !== false) fail(`${label}: rename ${JSON.stringify(v.entries.rename)}`);
  }

  async function chooseAction(page, action) {
    await page.click("#record-actions .record-menu-btn");
    await page.click(`#record-actions .btn-menu.open [data-action="${action}"]`, { timeout: 2000 });
  }

  try {
    // ---- 1: Cancel processing answered "deleting" ----
    {
      const { page, errors } = await open();
      const before = await view(page);
      if (before.note !== null) fail(`1: "Deleting…" shows before any delete: ${JSON.stringify(before.note)}`);
      if (before.entries.cancel?.disabled !== false || before.entries.reprocess?.disabled !== false) {
        fail(`1: before the delete ${JSON.stringify(before.entries)}`);
      }
      await chooseAction(page, "cancel");
      await waitUntil(() => deletes.length === 1, 3000);
      if (JSON.stringify(deletes[0]) !== JSON.stringify({ path: "/api/tasks", body: { task_ids: [RERUN] } })) fail(`1: the cancel sent ${JSON.stringify(deletes[0])}`);
      const shown = await page.waitForFunction((want) => document.getElementById("record-deleting")?.textContent.trim() === want
        && !document.getElementById("record-deleting").hidden, NOTE.en, { timeout: 3000 }).then(() => true, () => false);
      if (!shown) fail("1: no \"Deleting…\" after the answer");
      // The re-read still lists the run, marked: the state holds.
      await page.waitForTimeout(500);
      expectDeleting("1", await view(page));
      // The worker lets go: the run is gone and announced.
      state.gone = true;
      stub.push("task_status", { task_id: RERUN, data: { status: "deleted", recording_id: REC } });
      const cleared = await page.waitForFunction(() => document.getElementById("record-deleting")?.hidden, null, { timeout: 3000 })
        .then(() => true, () => false);
      if (!cleared) fail("1: \"Deleting…\" stayed after the run's deleted event");
      const after = await view(page);
      for (const action of ["reprocess", "archive", "delete"]) {
        if (after.entries[action]?.disabled !== false || after.entries[action]?.title) fail(`1: after the delete ${action} ${JSON.stringify(after.entries[action])}`);
      }
      if (errors.length) fail(`1: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 2: Delete answered "deleting" ----
    {
      Object.assign(state, { rerun: "paused", marked: false, gone: false });
      deletes.length = 0;
      const { page, errors } = await open();
      await chooseAction(page, "delete");
      await waitUntil(() => deletes.length === 1, 3000);
      if (deletes[0]?.path !== `/api/recordings/${REC}`) fail(`2: the delete went to ${JSON.stringify(deletes[0])}`);
      const shown = await page.waitForFunction((want) => document.getElementById("record-deleting")?.textContent.trim() === want
        && !document.getElementById("record-deleting").hidden, NOTE.en, { timeout: 3000 }).then(() => true, () => false);
      if (!shown) fail("2: no \"Deleting…\" after a delete answered deleting");
      if (!page.url().includes(`/r/${REC}`)) fail(`2: the page left for ${page.url()}`);
      await page.waitForTimeout(300);
      expectDeleting("2", await view(page));
      if (errors.length) fail(`2: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 3: a run the server marks, in en/ru/de ----
    Object.assign(state, { rerun: "paused", marked: true, gone: false });
    for (const locale of ["en", "ru", "de"]) {
      const { page, errors } = await open(locale);
      await page.waitForTimeout(300);
      expectDeleting(`3 ${locale}`, await view(page), locale);
      if (errors.length) fail(`3 ${locale}: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
