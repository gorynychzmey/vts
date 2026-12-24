// The recording page's actions act on the RECORDING (vts-6ybt, Stage 2):
//
//  a. A recording with no current run (source_task_id null, no runs) still
//     offers Delete; Delete sends DELETE /api/recordings/<id> and goes back
//     to the list.
//  b. Archive sends POST /api/recordings/<id>/archive; after the re-read the
//     note #record-archived shows, the media is gone, the runs are read
//     again (About processing shows them archived), and the menu offers
//     neither Archive nor Download.
//  c. Archive answered 409 shows the server's reason; the page is unchanged
//     (media, no archived note, Archive still offered). A reason that is a
//     code shows as its sentence; so does that of a refused cancel.
//  d. The newest run is running: "Cancel processing" shows and Archive does
//     not. Cancel sends DELETE /api/tasks {"task_ids": [<run>]}; when that
//     took the recording too, the page shows the deleted state.
//     Two more cancel cases: a NEW run that already left text, cancelled →
//     the recording stays, "incomplete", with no run (Archive and Delete
//     offered, no Cancel); a FAILED newest run cancelled → that run goes (not
//     the run holding the results) and the recording is complete again.
//  e. A finished run that can resolve speakers offers "Edit voices…", which
//     opens the voice resolution dialog for that run; a run waiting for
//     voice labels offers the page's "Resolve voices" button instead.
//  f. The new labels, confirms and the archived note in German.
//  g. The tag editor (ported from the task cards' editor): a click inside it
//     that is not on the input keeps it open and saves nothing; the first Esc
//     closes the suggestions, the second cancels without a PUT; a failed
//     save shows the server's reason in the editor, which stays open.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-recording-actions";

const base = "0d0d0d0d-9999-4222-8333-0000000000";
const NORUN = `${base}01`;
const ARCH = `${base}02`;
const REFUSE = `${base}03`;
const RUNNING = `${base}04`;
const VOICES = `${base}05`;
const WAITING = `${base}06`;
const DE = `${base}07`;
const DE_ARCH = `${base}08`;
const TAGS = `${base}09`;
const KEEP = `${base}10`;
const RETRY = `${base}11`;
const ARCH_T = `${base}a2`;
const REFUSE_T = `${base}a3`;
const RUNNING_T = `${base}a4`;
const VOICES_T = `${base}a5`;
const WAITING_T = `${base}a6`;
const DE_T = `${base}a7`;
const TAGS_T = `${base}a9`;
const KEEP_T = `${base}b0`;
const RETRY_FAILED_T = `${base}b1`;
const RETRY_DONE_T = `${base}b2`;

const NO_CAPS = { can_resolve_speakers: false };
const REFUSAL = "A run of this recording is still in progress.";
// Refusals the server words as a code (`reprocess.error.*`).
const UNSETTLED = "The recording's files could not be put back in order after a change that was interrupted. Try again later. If that keeps failing, cancel the task.";
const NOT_DELETED = "The recording's own files could not be put back: the server's disk may be full. The task was not deleted. Try again later.";

function blocks() {
  return [0, 1, 2].map((b) => ({
    label: `Speaker ${(b % 2) + 1}`,
    speaker: `SPEAKER_0${b % 2}`,
    sentences: [{ start: b * 2, end: b * 2 + 2, text: `sentence ${b}` }],
  }));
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

function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

function makeRun(id, status, extra = {}) {
  return { id, status, options: {}, steps: [], capabilities: NO_CAPS, created_at: "2026-12-12T10:00:00Z", stats: {}, ...extra };
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const writes = []; // {method, path, body}

  const recs = {
    [NORUN]: recording(NORUN, { title: "No run" }),
    [ARCH]: recording(ARCH, { source_task_id: ARCH_T, title: "To archive" }),
    [REFUSE]: recording(REFUSE, { source_task_id: REFUSE_T, title: "Refused" }),
    [RUNNING]: recording(RUNNING, { source_task_id: RUNNING_T, state: "processing", title: "Running" }),
    [VOICES]: recording(VOICES, { source_task_id: VOICES_T, title: "Voices" }),
    [WAITING]: recording(WAITING, { source_task_id: WAITING_T, state: "processing", title: "Waiting" }),
    [DE]: recording(DE, { source_task_id: DE_T, state: "incomplete", title: "Deutsch" }),
    [DE_ARCH]: recording(DE_ARCH, { title: "Archiviert", has_media: false, archived_at: "2026-12-13T10:00:00Z" }),
    [TAGS]: recording(TAGS, { source_task_id: TAGS_T, title: "Tags", tags: [{ id: "t1", name: "alpha" }] }),
    // A new run that already left text, still going.
    [KEEP]: recording(KEEP, { source_task_id: KEEP_T, state: "processing", title: "Kept" }),
    // Complete once; a newer run failed.
    [RETRY]: recording(RETRY, { source_task_id: RETRY_DONE_T, state: "incomplete", title: "Retried" }),
  };
  const tasks = {
    [ARCH_T]: makeRun(ARCH_T, "completed"),
    [REFUSE_T]: makeRun(REFUSE_T, "completed"),
    [RUNNING_T]: makeRun(RUNNING_T, "running"),
    [VOICES_T]: makeRun(VOICES_T, "completed", { capabilities: { ...NO_CAPS, can_resolve_speakers: true } }),
    [WAITING_T]: makeRun(WAITING_T, "awaiting_input", {
      awaiting_step: "match_speakers", capabilities: { ...NO_CAPS, can_resolve_speakers: true },
    }),
    [DE_T]: makeRun(DE_T, "failed", { capabilities: { ...NO_CAPS, can_resolve_speakers: true } }),
    [TAGS_T]: makeRun(TAGS_T, "completed"),
    [KEEP_T]: makeRun(KEEP_T, "running"),
    [RETRY_FAILED_T]: makeRun(RETRY_FAILED_T, "failed", { created_at: "2026-12-12T11:00:00Z" }),
    [RETRY_DONE_T]: makeRun(RETRY_DONE_T, "completed"),
  };
  const runsOf = {
    [ARCH]: [ARCH_T], [REFUSE]: [REFUSE_T], [RUNNING]: [RUNNING_T], [VOICES]: [VOICES_T],
    [WAITING]: [WAITING_T], [DE]: [DE_T], [TAGS]: [TAGS_T],
    [KEEP]: [KEEP_T], [RETRY]: [RETRY_FAILED_T, RETRY_DONE_T],
  };
  const gone = new Set();
  let failTagPut = false;
  let archiveRefusal = REFUSAL;
  let refuseDelete = false;

  const api = recordApi(Object.values(recs), Object.fromEntries(Object.keys(recs).map((id) => [id, blocks()])));
  api["/api/status-config"] = { status_flags: statusFlags() };
  api["/api/presets"] = [];
  api["/api/speakers"] = [{ id: "sp-a", name: "Anna", sample_count: 1 }];
  api["/api/tags"] = [{ id: "t1", name: "alpha" }, { id: "t2", name: "beta" }];
  for (const tid of [VOICES_T, WAITING_T, DE_T]) {
    api[`/api/tasks/${tid}/speaker-matches`] = {
      SPEAKER_00: { outcome: "miss", candidates: [], share: 0.6 },
      SPEAKER_01: { outcome: "grey", candidates: [{ speaker_id: "sp-a", name: "Anna", distance: 0.3 }], share: 0.4 },
    };
  }

  const wav = silentWav(10);
  const stub = await startRecordServer({
    api,
    media: Object.fromEntries(Object.keys(recs).map((id) => [`/api/recordings/${id}/media`, wav])),
    async onRequest(req, res, { path }) {
      if (req.method === "GET") {
        if (answerLookup(res, path)) return true;
        const recMatch = /^\/api\/recordings\/([^/]+)(\/runs)?$/.exec(path);
        if (recMatch && recs[recMatch[1]]) {
          const id = recMatch[1];
          if (gone.has(id)) { json(res, { detail: "Recording not found" }, 404); return true; }
          if (recMatch[2]) json(res, (runsOf[id] || []).map((tid) => tasks[tid]));
          else json(res, recs[id]);
          return true;
        }
        const taskMatch = /^\/api\/tasks\/([^/]+)$/.exec(path);
        if (taskMatch && tasks[taskMatch[1]]) { json(res, tasks[taskMatch[1]]); return true; }
        return false;
      }
      const body = await readBody(req);
      writes.push({ method: req.method, path, body });
      if (req.method === "POST" && path === `/api/recordings/${REFUSE}/archive`) {
        json(res, { detail: archiveRefusal }, 409);
        return true;
      }
      if (req.method === "POST" && path === `/api/recordings/${ARCH}/archive`) {
        recs[ARCH] = { ...recs[ARCH], has_media: false, archived_at: "2026-12-14T10:00:00Z" };
        tasks[ARCH_T] = { ...tasks[ARCH_T], status: "archived" };
        json(res, { status: "archived" });
        return true;
      }
      if (req.method === "DELETE" && path === "/api/tasks" && refuseDelete) {
        json(res, { detail: "delete_unsettled" }, 409);
        return true;
      }
      if (req.method === "DELETE" && path === "/api/tasks") {
        // Cancelling the recording's only run took the recording with it.
        for (const tid of body.task_ids) if (tid === RUNNING_T) gone.add(RUNNING);
        // A new run that left text: the recording stays, with no run, incomplete.
        if (body.task_ids.includes(KEEP_T)) {
          recs[KEEP] = { ...recs[KEEP], source_task_id: null, state: "incomplete" };
          runsOf[KEEP] = [];
          delete tasks[KEEP_T];
        }
        // The failed newest run goes; the recording is back to its finished run.
        if (body.task_ids.includes(RETRY_FAILED_T)) {
          recs[RETRY] = { ...recs[RETRY], state: "complete" };
          runsOf[RETRY] = [RETRY_DONE_T];
          delete tasks[RETRY_FAILED_T];
        }
        json(res, { results: Object.fromEntries(body.task_ids.map((id) => [id, "deleted"])) });
        return true;
      }
      if (req.method === "DELETE" && path.startsWith("/api/recordings/")) {
        json(res, { status: "deleted" });
        return true;
      }
      if (req.method === "PUT" && path === `/api/recordings/${TAGS}/tags`) {
        if (failTagPut) { json(res, { detail: "Bad tag name" }, 422); return true; }
        recs[TAGS] = { ...recs[TAGS], tags: body.names.map((n, i) => ({ id: `n${i}`, name: n })) };
        json(res, recs[TAGS].tags);
        return true;
      }
      json(res, { status: "ok" });
      return true;
    },
  });
  const browser = await launch();
  const dialogs = []; // {type, message}

  async function openRecording(id, label, { locale, viewport = { width: 1100, height: 800 }, before } = {}) {
    const context = await browser.newContext({ viewport });
    if (locale) await context.addInitScript((l) => localStorage.setItem("vts_locale", l), locale);
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    page.on("dialog", (d) => {
      dialogs.push({ type: d.type(), message: d.message() });
      if (d.type() === "alert") errors.push(`alert: ${d.message()}`);
      void (page._dismissConfirms ? d.dismiss() : d.accept());
    });
    if (before) await page.goto(`${stub.baseUrl}${before}`, { waitUntil: "load" });
    await page.goto(`${stub.baseUrl}/r/${id}`, { waitUntil: "load" });
    const ok = await page.waitForFunction(
      () => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"),
      null, { timeout: 8000 },
    ).then(() => true, () => false);
    if (!ok) fail(`${label}: the page never came up with its transcript`);
    return { context, page, errors, ok };
  }

  async function openMenu(page, label) {
    const ok = await page.click("#record-actions .record-menu-btn", { timeout: 2000 }).then(() => true, () => false);
    if (!ok) { fail(`${label}: no ⋮ button`); return false; }
    const open = await page.waitForFunction(() => document.querySelector("#record-actions .btn-menu.open"), null, { timeout: 2000 })
      .then(() => true, () => false);
    if (!open) fail(`${label}: ⋮ did not open the menu`);
    return open;
  }

  const visibleEntries = (page) => page.evaluate(() =>
    [...document.querySelectorAll("#record-actions .btn-menu.open [data-action]")]
      .filter((el) => el.getClientRects().length > 0)
      .map((el) => el.dataset.action));

  async function checkMatrix(page, label, want) {
    if (!(await openMenu(page, label))) return;
    const got = await visibleEntries(page);
    if (JSON.stringify(got) !== JSON.stringify(want)) fail(`${label}: expected entries ${JSON.stringify(want)}, got ${JSON.stringify(got)}`);
    await page.keyboard.press("Escape");
  }

  async function choose(page, label, action) {
    if (!(await openMenu(page, label))) return false;
    const ok = await page.click(`#record-actions .btn-menu.open [data-action="${action}"]`, { timeout: 2000 })
      .then(() => true, () => false);
    if (!ok) fail(`${label}: no "${action}" entry to click`);
    return ok;
  }

  const writesTo = (method, path) => writes.filter((w) => w.method === method && w.path === path);
  const mediaShown = (page) => page.evaluate(() => Boolean(document.querySelector("#record-media-slot audio, #record-media-slot video")));
  const archivedNote = (page) => page.evaluate(() => {
    const el = document.getElementById("record-archived");
    return el && !el.hidden && el.getClientRects().length > 0 ? el.textContent.trim() : null;
  });

  try {
    // ---- a: no current run, Delete still offered and deletes the recording ----
    {
      const { context, page, errors, ok } = await openRecording(NORUN, "no run", { before: "/static/favicon.svg" });
      if (ok) {
        await checkMatrix(page, "no run", ["rename", "tags", "download", "reprocess", "archive", "delete"]);
        if (await choose(page, "no run", "delete")) {
          const arrived = await page.waitForURL((u) => u.pathname === "/", { timeout: 4000 }).then(() => true, () => false);
          if (!arrived) fail(`no run: after Delete expected the list at "/", at ${page.url()}`);
          const del = writes.filter((w) => w.method === "DELETE");
          if (del.length !== 1 || del[0].path !== `/api/recordings/${NORUN}`) {
            fail(`no run: expected one DELETE /api/recordings/${NORUN}, got ${JSON.stringify(del)}`);
          }
          const asked = dialogs.at(-1);
          if (!asked || asked.message !== "Delete this recording with all its results? This cannot be undone.") {
            fail(`no run: Delete asked ${JSON.stringify(asked)}`);
          }
        }
      }
      if (errors.length) fail(`no run: ${errors.join("; ")}`);
      await context.close();
    }

    // ---- b: Archive acts on the recording ----
    {
      const { context, page, errors, ok } = await openRecording(ARCH, "archive");
      if (ok) {
        await checkMatrix(page, "archive before", ["rename", "tags", "download", "reprocess", "archive", "delete"]);
        if ((await archivedNote(page)) !== null) fail("archive: the archived note shows before archiving");
        const runsReads = () => stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${ARCH}/runs`).length;
        const readsBefore = runsReads();
        if (await choose(page, "archive", "archive")) {
          const note = await page.waitForFunction(() => {
            const el = document.getElementById("record-archived");
            return el && !el.hidden ? el.textContent.trim() : false;
          }, null, { timeout: 4000 }).then((h) => h.jsonValue(), () => null);
          if (note !== "Archived: media removed, text and results kept.") fail(`archive: the archived note reads ${JSON.stringify(note)}`);
          if (await mediaShown(page)) fail("archive: the media element is still there after the re-read");
          const sent = writesTo("POST", `/api/recordings/${ARCH}/archive`);
          if (sent.length !== 1) fail(`archive: expected one POST /api/recordings/${ARCH}/archive, got ${JSON.stringify(writes.filter((w) => w.path.includes("archive")))}`);
          if (writes.some((w) => w.path === "/api/tasks/archive")) fail("archive: the page archived a task, not the recording");
          const asked = dialogs.at(-1);
          const wantAsk = "Archive this recording? The media is removed; the text and results are kept, and it can no longer be reprocessed.";
          if (!asked || asked.message !== wantAsk) fail(`archive: asked ${JSON.stringify(asked)}`);
          if (runsReads() <= readsBefore) fail("archive: the runs were not read again, so the run history shows them unarchived");
          if (!(await page.textContent("#record-panel-transcript")).includes("sentence 2")) fail("archive: the transcript is gone");
          await checkMatrix(page, "archived", ["rename", "tags", "reprocess", "delete"]);
        }
      }
      if (errors.length) fail(`archive: ${errors.join("; ")}`);
      await context.close();
    }

    // ---- c: Archive refused with 409 ----
    {
      const { context, page, errors, ok } = await openRecording(REFUSE, "refused");
      if (ok && (await choose(page, "refused", "archive"))) {
        const said = await waitUntil(() => dialogs.some((d) => d.type === "alert" && d.message === REFUSAL), 4000);
        if (!said) fail(`refused: expected an alert ${JSON.stringify(REFUSAL)}, dialogs ${JSON.stringify(dialogs.slice(-2))}`);
        if (writesTo("POST", `/api/recordings/${REFUSE}/archive`).length !== 1) fail("refused: expected one archive POST");
        if (!(await mediaShown(page))) fail("refused: the media went away although the archive was refused");
        if ((await archivedNote(page)) !== null) fail("refused: the archived note shows although the archive was refused");
        await checkMatrix(page, "refused after", ["rename", "tags", "download", "reprocess", "archive", "delete"]);
        archiveRefusal = "files_unsettled";
        if (await choose(page, "refused by code", "archive")) {
          const worded = await waitUntil(() => dialogs.some((d) => d.type === "alert" && d.message === UNSETTLED), 4000);
          if (!worded) fail(`refused by code: expected its sentence, dialogs ${JSON.stringify(dialogs.slice(-2))}`);
        }
      }
      // The alerts are the expected outcome here.
      const rest = errors.filter((e) => ![`alert: ${REFUSAL}`, `alert: ${UNSETTLED}`].includes(e));
      if (rest.length) fail(`refused: ${rest.join("; ")}`);
      await context.close();
    }

    // ---- d: Cancel processing on a running recording ----
    {
      const { context, page, errors, ok } = await openRecording(RUNNING, "running");
      if (ok) {
        await checkMatrix(page, "running", ["rename", "tags", "download", "reprocess", "cancel", "delete"]);
        const from = writes.length;
        if (await choose(page, "running", "cancel")) {
          const shown = await page.waitForFunction(() => !document.getElementById("record-deleted").hidden, null, { timeout: 4000 })
            .then(() => true, () => false);
          if (!shown) fail("cancel: the recording went with its run, but the page does not say it was deleted");
          const del = writes.slice(from).filter((w) => w.method === "DELETE");
          if (del.length !== 1 || del[0].path !== "/api/tasks" || JSON.stringify(del[0].body) !== JSON.stringify({ task_ids: [RUNNING_T] })) {
            fail(`cancel: expected one DELETE /api/tasks {"task_ids":["${RUNNING_T}"]}, got ${JSON.stringify(del)}`);
          }
          const asked = dialogs.at(-1);
          if (!asked || asked.message !== "Cancel processing? What was already produced stays in the Library.") {
            fail(`cancel: asked ${JSON.stringify(asked)}`);
          }
          if (!(await page.isHidden("#record-actions"))) fail("cancel: the deleted recording still offers actions");
        }
      }
      if (errors.length) fail(`running: ${errors.join("; ")}`);
      await context.close();
    }

    // ---- d2: a new run that left text, cancelled: the recording stays ----
    {
      const { context, page, errors, ok } = await openRecording(KEEP, "kept");
      if (ok) {
        await checkMatrix(page, "kept", ["rename", "tags", "download", "reprocess", "cancel", "delete"]);
        const from = writes.length;
        if (await choose(page, "kept", "cancel")) {
          const chip = await page.waitForFunction(
            () => document.querySelector("#record-meta .record-status")?.textContent.trim() === "incomplete",
            null, { timeout: 4000 },
          ).then(() => true, () => false);
          if (!chip) fail(`kept: after Cancel the status reads ${JSON.stringify(await page.$eval("#record-meta .record-status", (el) => el.textContent.trim()).catch(() => null))}, expected "incomplete"`);
          const del = writes.slice(from).filter((w) => w.method === "DELETE");
          if (del.length !== 1 || del[0].path !== "/api/tasks" || JSON.stringify(del[0].body) !== JSON.stringify({ task_ids: [KEEP_T] })) {
            fail(`kept: expected one DELETE /api/tasks {"task_ids":["${KEEP_T}"]}, got ${JSON.stringify(del)}`);
          }
          if (!(await page.isHidden("#record-deleted"))) fail("kept: the page says the recording was deleted");
          if (!(await page.isVisible("#record-actions"))) fail("kept: the recording lost its actions");
          const text = await page.$eval("#record-panel-transcript", (el) => el.textContent);
          if (!text.includes("sentence 0")) fail("kept: the transcript is gone from the page");
          await checkMatrix(page, "kept after", ["rename", "tags", "download", "reprocess", "archive", "delete"]);
        }
      }
      if (errors.length) fail(`kept: ${errors.join("; ")}`);
      await context.close();
    }

    // ---- d3: a failed newest run cancelled (deleted): the run goes ----
    {
      const { context, page, errors, ok } = await openRecording(RETRY, "retried");
      if (ok) {
        const offered = ["rename", "tags", "download", "reprocess", "cancel", "archive", "delete"];
        await checkMatrix(page, "retried", offered);
        // Refused first: the run stays, and the page says why.
        refuseDelete = true;
        if (await choose(page, "cancel refused", "cancel")) {
          const said = await waitUntil(() => dialogs.some((d) => d.type === "alert" && d.message === NOT_DELETED), 4000);
          if (!said) fail(`cancel refused: expected its sentence, dialogs ${JSON.stringify(dialogs.slice(-2))}`);
          await checkMatrix(page, "cancel refused after", offered);
        }
        refuseDelete = false;
        const from = writes.length;
        if (await choose(page, "retried", "cancel")) {
          const chip = await page.waitForFunction(
            () => document.querySelector("#record-meta .record-status")?.textContent.trim() === "completed",
            null, { timeout: 4000 },
          ).then(() => true, () => false);
          if (!chip) fail("retried: after Cancel the recording does not read completed again");
          const del = writes.slice(from).filter((w) => w.method === "DELETE");
          // The failed run, not the run the results came from.
          if (del.length !== 1 || del[0].path !== "/api/tasks" || JSON.stringify(del[0].body) !== JSON.stringify({ task_ids: [RETRY_FAILED_T] })) {
            fail(`retried: expected one DELETE /api/tasks {"task_ids":["${RETRY_FAILED_T}"]}, got ${JSON.stringify(del)}`);
          }
          if (!(await page.isHidden("#record-deleted"))) fail("retried: the page says the recording was deleted");
          await checkMatrix(page, "retried after", ["rename", "tags", "download", "reprocess", "archive", "delete"]);
        }
      }
      const rest = errors.filter((e) => e !== `alert: ${NOT_DELETED}`);
      if (rest.length) fail(`retried: ${rest.join("; ")}`);
      await context.close();
    }

    // ---- e: Edit voices… ----
    {
      const { context, page, errors, ok } = await openRecording(VOICES, "voices");
      if (ok) {
        await checkMatrix(page, "voices", ["rename", "tags", "download", "edit_voices", "reprocess", "archive", "delete"]);
        if (await choose(page, "voices", "edit_voices")) {
          const open = await page.waitForFunction(() => document.getElementById("voice-resolution-dialog")?.open, null, { timeout: 3000 })
            .then(() => true, () => false);
          if (!open) fail("voices: Edit voices… did not open the voice resolution dialog");
          if (!stub.requests.some((u) => u.split("?")[0] === `/api/tasks/${VOICES_T}/speaker-matches`)) {
            fail("voices: the dialog did not read the run's speaker matches");
          }
        }
      }
      if (errors.length) fail(`voices: ${errors.join("; ")}`);
      await context.close();
    }
    {
      const { context, page, errors, ok } = await openRecording(WAITING, "waiting");
      if (ok) {
        // Waiting for voice labels: the page's own button, not the menu entry.
        // The server archives a recording whose run awaits input.
        await checkMatrix(page, "waiting", ["rename", "tags", "download", "reprocess", "cancel", "archive", "delete"]);
        if (await page.isHidden("#record-resolve-voices")) fail("waiting: no Resolve voices button");
      }
      if (errors.length) fail(`waiting: ${errors.join("; ")}`);
      await context.close();
    }

    // ---- f: German ----
    {
      const { context, page, errors, ok } = await openRecording(DE, "de", { locale: "de" });
      if (ok) {
        await checkMatrix(page, "de", ["rename", "tags", "download", "edit_voices", "reprocess", "cancel", "archive", "delete"]);
        if (await openMenu(page, "de labels")) {
          const labels = await page.evaluate(() => Object.fromEntries(
            [...document.querySelectorAll("#record-actions .btn-menu.open [data-action]")]
              .map((el) => [el.dataset.action, el.textContent.trim()])));
          if (labels.cancel !== "Verarbeitung abbrechen") fail(`de: cancel reads ${JSON.stringify(labels.cancel)}`);
          if (labels.edit_voices !== "Stimmen bearbeiten…") fail(`de: edit voices reads ${JSON.stringify(labels.edit_voices)}`);
          await page.keyboard.press("Escape");
        }
        page._dismissConfirms = true;
        const want = {
          cancel: "Verarbeitung abbrechen? Bereits Erzeugtes bleibt in der Bibliothek.",
          archive: "Aufnahme archivieren? Die Medien werden entfernt, Text und Ergebnisse bleiben erhalten; eine erneute Verarbeitung ist dann nicht mehr möglich.",
          delete: "Aufnahme mit allen Ergebnissen löschen? Dies kann nicht rückgängig gemacht werden.",
        };
        for (const [action, text] of Object.entries(want)) {
          const from = dialogs.length;
          if (!(await choose(page, `de ${action}`, action))) continue;
          await waitUntil(() => dialogs.length > from, 3000);
          const asked = dialogs[from];
          if (!asked || asked.type !== "confirm" || asked.message !== text) fail(`de ${action}: asked ${JSON.stringify(asked)}`);
        }
        // A forced reconnect re-reads the page: anything the dismissed
        // confirms let through was sent before that.
        const reads = () => stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${DE}`).length;
        const readsBefore = reads();
        stub.dropEvents();
        if (!(await waitUntil(() => reads() > readsBefore, 6000))) fail("de: the page did not re-read after a reconnect");
        // Opening it marked it seen; nothing else may have been sent.
        if (writes.some((w) => w.path !== `/api/recordings/${DE}/seen`
          && (w.path.includes(DE) || (w.body && JSON.stringify(w.body).includes(DE_T))))) {
          fail("de: a dismissed confirm still sent a request");
        }
      }
      if (errors.length) fail(`de: ${errors.join("; ")}`);
      await context.close();
    }
    {
      const { context, page, errors, ok } = await openRecording(DE_ARCH, "de archived", { locale: "de" });
      if (ok) {
        const note = await archivedNote(page);
        if (note !== "Archiviert: Medien entfernt, Text und Ergebnisse erhalten.") fail(`de archived: note reads ${JSON.stringify(note)}`);
        if (await mediaShown(page)) fail("de archived: an archived recording shows a media element");
      }
      if (errors.length) fail(`de archived: ${errors.join("; ")}`);
      await context.close();
    }

    // ---- g: the tag editor ----
    {
      const { context, page, errors: rawErrors, ok } = await openRecording(TAGS, "tags");
      const editorOpen = () => page.evaluate(() => {
        const host = document.getElementById("record-tags-edit");
        return Boolean(host && !host.hidden && host.querySelector(".tag-field"));
      });
      const puts = () => writesTo("PUT", `/api/recordings/${TAGS}/tags`).length;
      const listOpen = () => page.evaluate(() => {
        const l = document.querySelector("#record-tags-edit .tag-suggestions");
        return Boolean(l) && !l.classList.contains("hidden");
      });
      if (ok && (await choose(page, "tags", "tags"))) {
        await page.waitForSelector("#record-tags-edit .tag-field-input", { state: "visible", timeout: 2000 })
          .catch(() => fail("tags: no tag field appeared"));
        // A click on a chip's label and on the field's gap keeps it open.
        await page.click("#record-tags-edit .tag-chip-label", { timeout: 2000 }).catch(() => fail("tags: no chip label to click"));
        await page.click("#record-tags-edit .tag-field", { position: { x: 3, y: 3 }, timeout: 2000 }).catch(() => fail("tags: no field to click"));
        // Anchored on a later signal: the Esc below either finds the editor
        // the clicks left, or not.
        if (!(await editorOpen())) fail("tags: a click inside the editor closed it");
        if (!(await listOpen())) fail("tags: the suggestion list should be open while editing (setup for the Esc check)");
        await page.keyboard.press("Escape");
        if (await listOpen()) fail("tags: the first Esc should close the suggestion list");
        if (!(await editorOpen())) fail("tags: the first Esc (list open) must close the list, not the editor");
        await page.keyboard.press("Escape");
        const closed = await page.waitForFunction(() => document.getElementById("record-tags-edit").hidden, null, { timeout: 2000 })
          .then(() => true, () => false);
        if (!closed) fail("tags: the second Esc should close the editor");
        const chips = await page.evaluate(() => [...document.querySelectorAll("#record-meta .tag-chip")].map((c) => c.textContent.trim()));
        if (JSON.stringify(chips) !== '["alpha"]') fail(`tags: after Esc the meta line shows ${JSON.stringify(chips)}`);
      }
      const tagReads = () => stub.requests.filter((u) => u.split("?")[0] === "/api/tags").length;
      const readsBefore = tagReads();
      if (ok && (await choose(page, "tags failed", "tags"))) {
        // Reopening reads the tags again: a save that Esc or the clicks let
        // through was sent before that read, so the count is final here.
        if (!(await waitUntil(() => tagReads() > readsBefore, 3000))) fail("tags: reopening the editor did not read the tags");
        if (puts() !== 0) fail(`tags: clicks inside and Esc must not save, ${puts()} PUT sent`);
        failTagPut = true;
        await page.fill("#record-tags-edit .tag-field-input", "gamma").catch(() => fail("tags failed: no input"));
        await page.keyboard.press("Enter");
        await page.keyboard.press("Enter");
        const msg = await page.waitForFunction(() => {
          const el = document.querySelector("#record-tags-edit .tag-row-error");
          return el && !el.classList.contains("hidden") && el.getClientRects().length > 0 ? el.textContent : false;
        }, null, { timeout: 3000 }).then((h) => h.jsonValue(), () => null);
        if (msg !== "Bad tag name") fail(`tags failed: the editor shows ${JSON.stringify(msg)}, expected the server's reason`);
        if (!(await editorOpen())) fail("tags failed: the editor closed after a failed save");
        failTagPut = false;
      }
      // The refused save is provoked on purpose; the page logs it.
      const errors = rawErrors.filter((e) => !e.includes("saving tags failed"));
      if (errors.length) fail(`tags: ${errors.join("; ")}`);
      await context.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
