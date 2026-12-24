// "Change settings…" opened again while an earlier change still waits for the
// running step (vts-6ybt). Nothing on the page shows that change; the lock's
// answer does, and the dialog fills from it.
//
//  a. The form shows the settings the run WILL have, not the run's own; the
//     waiting change's stage and its "send the results again" choice too.
//     Start sends the lock answer's `base` back.
//  b. Without a waiting change the stage the run is at is chosen, and the
//     stage of a change goes before it.
//  c. A Start on settings the run no longer has (409 settings_changed) says
//     so in en, ru and de, keeps the dialog open with Start off, asks no
//     preview after that, and closing gives the lock back.
//  d. A Start whose changes the server could only store (409 edit_stored)
//     says that they will be applied, and cannot be sent a second time.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "reprocess-dialog-stacked";

const REC = "0e0e0e0e-6666-4222-8333-000000000001";
const RUN = "0e0e0e0e-6666-4222-8333-0000000000a1";
const STAGES = ["download", "transcription", "diarization", "speaker_matching", "clean_text", "prompts", "delivery"];
const OWN = {
  language: "en", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
  prompts: [], delivery: [{ deliver_to: "d1" }],
};
const WAITING = { ...OWN, language: "de", prompts: [{ source: "user", id: "memo" }] };
const CHANGED = {
  en: "The settings changed meanwhile; reopen the dialog.",
  ru: "Настройки тем временем изменились; откройте диалог заново.",
  de: "Die Einstellungen haben sich inzwischen geändert; öffnen Sie den Dialog erneut.",
};
const STORED = {
  en: "Your changes are saved but could not be applied yet. They will be applied when the task goes on.",
  ru: "Изменения сохранены, но применить их сейчас не удалось. Они применятся, когда задача продолжится.",
  de: "Ihre Änderungen sind gespeichert, konnten aber noch nicht angewendet werden. Sie werden angewendet, sobald die Aufgabe weiterläuft.",
};

const readBody = (req) => new Promise((resolve) => {
  let data = "";
  req.on("data", (chunk) => { data += chunk; });
  req.on("end", () => resolve(JSON.parse(data || "null")));
});
function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const task = { id: RUN, status: "queued", options: OWN, steps: [], stats: {}, created_at: "2026-12-12T10:00:00Z", capabilities: {} };
  let lock = {};
  let startAnswer = [200, { applied: true }];
  const previews = [];
  const starts = [];
  const released = [];
  const stub = await startRecordServer({
    api: {
      ...recordApi([recording(REC, { source_task_id: RUN, state: "processing", options: OWN })], {
        [REC]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }],
      }),
      [`/api/tasks/${RUN}`]: task,
      [`/api/recordings/${REC}/runs`]: [task],
      "/api/prompts": [{ source: "user", id: "memo", name: "Memo", is_system: false, editable: true }],
      "/api/presets": [],
      "/api/me/default_preset": {},
      "/api/delivery-adapters": { adapters: [{ name: "webdav", label: "WebDAV", fields: [] }], incompatible: {}, variants: [] },
      "/api/delivery-targets": [{ id: "d1", name: "Nextcloud", adapter: "webdav", credential_id: "c1", config: {} }],
      "/api/delivery-credentials": [{ id: "c1", name: "nc", adapter: "webdav", config: {} }],
    },
    media: { [`/api/recordings/${REC}/media`]: silentWav(4) },
    async onRequest(req, res, { path }) {
      if (/\/edit-lock$/.test(path)) {
        const body = await readBody(req);
        if (req.method === "POST") json(res, { token: body.token, expires_at: "2026-12-17T10:02:00Z", mode: "queued", ...lock });
        else if (req.method === "PUT") json(res, { expires_at: "2026-12-17T10:02:00Z" });
        else { released.push(body); res.statusCode = 204; res.end(); }
        return true;
      }
      if (/\/reprocess\/preview$/.test(path)) {
        const body = await readBody(req);
        previews.push(body);
        const first = body.options.audio_only ? "download" : null;
        json(res, { first_changed: first, stages: STAGES.map((stage, i) => ({ stage, selectable: !first || i === 0 })), error: null });
        return true;
      }
      if (/\/reprocess$/.test(path) && req.method === "POST") {
        starts.push(await readBody(req));
        json(res, startAnswer[1], startAnswer[0]);
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  const state = (page) => page.evaluate(() => {
    const d = document.getElementById("reprocess-dialog");
    const error = document.getElementById("reprocess-error");
    return {
      open: d.open, busy: d.dataset.previewing === "true",
      language: document.getElementById("language").value,
      memo: Boolean(document.querySelector('#prompt-select input[type="checkbox"]:checked')),
      stage: document.getElementById("reprocess-stage").value,
      hint: !document.getElementById("reprocess-hint").hidden,
      resend: document.getElementById("reprocess-resend").checked,
      start: !document.getElementById("reprocess-start-btn").disabled,
      error: error.hidden ? "" : error.textContent,
    };
  });
  async function openDialog(page) {
    const before = previews.length;
    await page.click("#record-actions .record-menu-btn");
    await page.click('#record-actions .btn-menu.open [data-action="reprocess"]');
    await page.waitForFunction(() => document.getElementById("reprocess-dialog").open, null, { timeout: 3000 });
    if (!(await waitUntil(() => previews.length > before, 3000))) fail("no preview after opening");
    await page.waitForFunction(() => document.getElementById("reprocess-dialog").dataset.previewing === "false", null, { timeout: 3000 });
    return state(page);
  }
  const closed = (page) => page.waitForFunction(() => !document.getElementById("reprocess-dialog").open, null, { timeout: 3000 });
  try {
    for (const [locale, text] of Object.entries(CHANGED)) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC}`, {
        allowStatus: (p, s) => /\/reprocess$/.test(p) && s === 409,
        init: `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}`,
      });
      await page.waitForFunction(() => document.getElementById("record-header")?.hidden === false, null, { timeout: 8000 });

      // a
      lock = { options: WAITING, base: "base-1", pending_start_stage: "transcription", resend: false };
      const a = await openDialog(page);
      if (!same([a.language, a.memo, a.stage, a.resend, a.start], ["de", true, "transcription", false, true])) {
        fail(`a ${locale}: the dialog shows ${JSON.stringify(a)}`);
      }
      startAnswer = [200, { applied: true }];
      await page.click("#reprocess-start-btn");
      await closed(page);
      const sent = starts.at(-1);
      if (!same([sent.base, sent.start_stage, sent.resend, sent.options.language, sent.options.prompts],
        ["base-1", "transcription", false, "de", WAITING.prompts])) fail(`a ${locale}: Start sent ${JSON.stringify(sent)}`);

      // b
      lock = { options: OWN, base: "base-2", pending_start_stage: null, resend: null };
      const b = await openDialog(page);
      // Nothing changed and no edit waits: no stage is chosen for the user (an
      // unchanged Start would run the stage again) and the hint says what to do.
      if (!same([b.language, b.memo, b.stage, b.resend, b.start, b.hint], ["en", false, "", true, false, true])) {
        fail(`b ${locale}: the dialog shows ${JSON.stringify(b)}`);
      }
      await page.click("#audio-only-pill");
      const moved = await page.waitForFunction(() => document.getElementById("reprocess-stage").value === "download", null, { timeout: 3000 })
        .then(() => true, () => false);
      if (!moved) fail(`b ${locale}: after a change the stage is ${JSON.stringify((await state(page)).stage)}`);
      await page.click("#audio-only-pill");
      const back = await page.waitForFunction(() => document.getElementById("reprocess-stage").value === "", null, { timeout: 3000 })
        .then(() => true, () => false);
      if (!back) fail(`b ${locale}: changed back, the stage is ${JSON.stringify((await state(page)).stage)}`);
      await page.selectOption("#reprocess-stage", "clean_text");
      await page.waitForFunction(() => !document.getElementById("reprocess-start-btn").disabled, null, { timeout: 3000 });

      // c
      startAnswer = [409, { detail: "settings_changed" }];
      await page.click("#reprocess-start-btn");
      await page.waitForFunction((w) => document.getElementById("reprocess-error").textContent === w, text, { timeout: 3000 })
        .catch(() => fail(`c ${locale}: the refusal is not shown`));
      const c = await state(page);
      if (c.error !== text || !c.open || c.start) fail(`c ${locale}: after the refusal ${JSON.stringify(c)}`);
      const asked = previews.length;
      await page.click("#audio-only-pill");
      // The debounce is 250 ms; the page answers a later request in between.
      await page.waitForTimeout(400);
      if (previews.length !== asked) fail(`c ${locale}: a change after the refusal asked for a preview`);
      if ((await state(page)).error !== text) fail(`c ${locale}: a change took the message away`);
      const before = released.length;
      await page.click("#reprocess-close-btn");
      await closed(page);
      if (!(await waitUntil(() => released.length === before + 1, 3000))) fail(`c ${locale}: closing did not give the lock back`);

      // d
      await openDialog(page);
      await page.selectOption("#reprocess-stage", "clean_text");
      await page.waitForFunction(() => !document.getElementById("reprocess-start-btn").disabled, null, { timeout: 3000 });
      startAnswer = [409, { detail: "edit_stored" }];
      await page.click("#reprocess-start-btn");
      await page.waitForFunction(() => !document.getElementById("reprocess-error").hidden, null, { timeout: 3000 }).catch(() => {});
      const d = await state(page);
      if (d.error !== STORED[locale] || !d.open || d.start) fail(`d ${locale}: after the answer ${JSON.stringify(d)}`);
      await page.click("#reprocess-close-btn");
      await closed(page);
      if (!(await waitUntil(() => released.length === before + 2, 3000))) fail(`d ${locale}: closing did not give the lock back`);
      if (errors.length) fail(`${locale}: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
