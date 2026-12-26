// "Start from", "Send the results again" and starting, in the reprocess dialog
// (vts-6ybt, Stage 3b Task 4). The preview and the start are stubbed; the
// server's side is tests/test_reprocess_dialog_preview.py, which feeds the
// same request bodies asserted here.
//
//  a. Untouched, the dialog sends the form's own options (dangling refs
//     dropped, the vendor prompt under its row, the new-task defaults for a
//     recording without a snapshot, an unlisted language kept) and, nothing
//     changed, offers all 7 stages with none picked: Start waits for a pick.
//  b. Toggling Speakers auto-selects Speakers; later stages are disabled.
//  c. Toggled back, every stage is selectable and the auto-selection is
//     gone (Review Focus 4); a stage the user picked stays picked while it
//     is selectable. A preset picked from the menu is a change too.
//  d. "Send again" is on by default, shown only with destinations, and its
//     value is sent; a 201 closes the dialog and the page re-reads.
//  e. A 202 closes with the toast, in en/ru/de.
//  f. A 409 shows its message inline and the dialog stays open; the
//     preview's refusal codes read as sentences and keep Start disabled.
//     A 200 closes too; run_in_progress and lock_lost read inline, and after
//     lock_lost Start stays disabled and a change asks no preview. An
//     unfinished run is opened under its edit lock (stubbed here), whose
//     token the preview and the start carry; a running one asks first.
//     A refusal the server words as an English sentence (a destination, a
//     setting another one needs) comes with a code and reads in the page's
//     language, from the preview and from Start (vts-i9ao; in e's locales).
//  g. A failed load of the form's data shows why and offers no Start; a
//     settings change asks no preview and keeps the message; it is retried
//     on the next open.
//  h. Short viewports: the form's top, Start and every picker's rows are
//     reachable at 375×375, 1100×450 and 1100×700.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "reprocess-dialog-start";

// The ids of tests/test_reprocess_dialog_preview.py.
const VENDOR = "6f1d2c3b-0000-4000-8000-0000000000aa";
const MEMO = "6f1d2c3b-0000-4000-8000-000000000001";
const GHOST_PROMPT = "6f1d2c3b-0000-4000-8000-0000000000ff";
const GHOST_TARGET = "7a1d2c3b-0000-4000-8000-0000000000ff";

const REC_DANGLING = "0d0d0d0d-4444-4222-8333-000000000001";
const REC_NULL = "0d0d0d0d-4444-4222-8333-000000000002";
const REC_ITALIAN = "0d0d0d0d-4444-4222-8333-000000000003";
const REC_DELIVERED = "0d0d0d0d-4444-4222-8333-000000000004";

const STAGES = ["download", "transcription", "diarization", "speaker_matching", "clean_text", "prompts", "delivery"];
const LABELS = {
  en: ["Download", "Transcription", "Speakers", "Voice matching", "Clean text", "Prompts", "Delivery"],
  ru: ["Загрузка", "Транскрипция", "Спикеры", "Сопоставление голосов", "Очищенный текст", "Промпты", "Доставка"],
  de: ["Download", "Transkription", "Sprecher", "Stimmenabgleich", "Bereinigter Text", "Prompts", "Zustellung"],
};
const TOAST = {
  en: "Changes will apply after the current step",
  ru: "Изменения применятся после текущего шага",
  de: "Änderungen gelten nach dem aktuellen Schritt",
};
const COPY = {
  en: { start: "Start", label: "Start from", choose: "choose a stage", resend: "Send the results again", hint: "Change a setting or choose a stage to start from." },
  ru: { start: "Начать", label: "Начать с", choose: "выберите этап", resend: "Отправить результаты заново", hint: "Измените настройку или выберите, с какого этапа начать." },
  de: { start: "Starten", label: "Beginnen ab", choose: "Etappe wählen", resend: "Ergebnisse erneut senden", hint: "Ändern Sie eine Einstellung oder wählen Sie, ab welcher Etappe begonnen werden soll." },
};
const BEING_EDITED = "This task is being edited in another window.";
const CONFIRM_RUNNING = {
  en: "The task is already running; if you change the settings it will be restarted.",
  ru: "Задача уже выполняется; если изменить настройки, она будет перезапущена.",
  de: "Die Aufgabe läuft bereits; wenn Sie die Einstellungen ändern, wird sie neu gestartet.",
};
// What the server says (tests/test_reprocess_dialog_preview.py), and what the
// dialog shows instead.
const WORDED = [
  {
    error: "Delivery target 'out' uses adapter 'rec', which is not available right now",
    code: "destination_unavailable",
    en: "The delivery service of one of the destinations is not available right now. Try again later or deselect that destination.",
    ru: "Сервис доставки одного из назначений сейчас недоступен. Попробуйте позже или уберите это назначение.",
    de: "Der Zustelldienst eines der Ziele ist gerade nicht verfügbar. Versuchen Sie es später erneut oder wählen Sie dieses Ziel ab.",
  },
  {
    error: "diarize requires transcript",
    code: "speakers_need_transcript",
    en: "Speakers need the transcript: turn on Transcript or turn off Speakers.",
    ru: "Спикеры доступны только вместе с транскриптом: включите «Транскрипт» или выключите «Спикеры».",
    de: "Sprecher gibt es nur zusammen mit dem Transkript: Schalten Sie „Transkript“ ein oder „Sprecher“ aus.",
  },
];
const OTHER_CODES = ["prompts_need_transcript", "no_stop_needs_speakers", "delivery_needs_prompt", "unknown_destination"];
const RUN_IN_PROGRESS = "The recording is already being processed.";
const LOCK_LOST = "The editing session expired. The task may still be paused: resume it on this page or from the Processing list.";
const FORM_DATA = "Couldn't load your prompts and destinations — close and try again";
const ARCHIVED = "The recording is archived: its media is gone.";

const PROMPTS = [
  { source: "user", id: VENDOR, name: "Summary", is_system: true, editable: true },
  { source: "user", id: MEMO, name: "Memo", is_system: false, editable: true },
  // Long enough to reach the picker's max height.
  ...["Action items", "Decisions", "Questions", "Glossary", "Follow-ups", "Risks",
    "Open issues", "Quotes", "Numbers", "Names", "Timeline", "Next meeting"].map((n, i) => (
    { source: "user", id: `extra-${i}`, name: n, is_system: false, editable: true }
  )),
];
const PRESETS = [
  {
    source: "system", id: "default", name: "Default", editable: false,
    options: { language: "", audio_only: false, transcript: true, diarize: false, prompts: [{ source: "system", id: "summary" }] },
  },
  {
    source: "user", id: "p-plain", name: "Plain", editable: true,
    options: { language: "en", audio_only: false, transcript: true, diarize: false, prompts: [], delivery: [] },
  },
  ...["Lecture", "Podcast", "Interview"].map((n, i) => ({
    source: "user", id: `p-extra-${i}`, name: n, editable: true,
    options: { language: "en", transcript: true, prompts: [{ source: "user", id: `extra-${i}` }] },
  })),
];
const TARGETS = ["Nextcloud", "Archive", "Team share", "Backup", "Inbox"].map((n, i) => (
  { id: `d${i + 1}`, name: n, adapter: "webdav", credential_id: "c1", config: {} }
));

// The recording of the server test's dangling case.
const DANGLING_OPTIONS = {
  language: null, audio_only: false, transcript: true, diarize: true, speaker_no_manual_stop: false,
  prompts: [{ source: "system", id: "summary" }, { source: "user", id: MEMO }, { source: "user", id: GHOST_PROMPT }],
  delivery: [{ deliver_to: GHOST_TARGET }],
};
const ITALIAN_OPTIONS = { ...DANGLING_OPTIONS, language: "it", prompts: [{ source: "user", id: MEMO }], delivery: [] };
const DELIVERED_OPTIONS = { ...DANGLING_OPTIONS, prompts: [{ source: "user", id: MEMO }], delivery: [{ deliver_to: "d1" }] };

// What the form sends, untouched: FORM_SEEDED / FORM_NO_SNAPSHOT there.
const FORM_SEEDED = {
  language: "", audio_only: false, transcript: true, diarize: true, speaker_no_manual_stop: false,
  prompts: [{ source: "user", id: VENDOR }, { source: "user", id: MEMO }],
  delivery: [],
};
const FORM_NO_SNAPSHOT = {
  language: "", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
  prompts: [{ source: "user", id: VENDOR }],
  delivery: [],
};
const FORM_ITALIAN = { ...FORM_SEEDED, language: "it", prompts: [{ source: "user", id: MEMO }] };
const FORM_DELIVERED = { ...FORM_SEEDED, prompts: [{ source: "user", id: MEMO }], delivery: [{ deliver_to: "d1" }] };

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

// The stub's preview: Speakers off on a diarized recording (or on on an
// undiarized one) is a change at Diarization; anything else is none.
function previewFor(recId, options, refusal, code) {
  const stored = { [REC_DANGLING]: true, [REC_NULL]: false, [REC_ITALIAN]: true, [REC_DELIVERED]: true }[recId];
  const first = options.diarize !== stored ? "diarization" : null;
  const limit = first ? STAGES.indexOf(first) : STAGES.length;
  return {
    first_changed: first,
    stages: STAGES.map((stage, i) => ({ stage, selectable: i <= limit })),
    error: refusal || null,
    error_code: code || null,
  };
}

function api() {
  const blocks = [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }];
  const seen = { has_media: false, seen_at: "2026-12-12T11:00:00Z" };
  const routes = recordApi([
    recording(REC_DANGLING, { ...seen, options: DANGLING_OPTIONS }),
    recording(REC_NULL, { ...seen, options: null }),
    recording(REC_ITALIAN, { ...seen, options: ITALIAN_OPTIONS }),
    recording(REC_DELIVERED, { ...seen, options: DELIVERED_OPTIONS }),
  ], Object.fromEntries([REC_DANGLING, REC_NULL, REC_ITALIAN, REC_DELIVERED].map((id) => [id, blocks])));
  return {
    ...routes,
    "/api/presets": PRESETS,
    "/api/me/default_preset": { source: "system", id: "default" },
    "/api/delivery-adapters": { adapters: [{ name: "webdav", label: "WebDAV", fields: [] }], incompatible: {}, variants: [] },
    "/api/delivery-targets": TARGETS,
    "/api/delivery-credentials": [{ id: "c1", name: "nc", adapter: "webdav", config: {} }],
  };
}

const OPEN = ([recId, rec, opts]) => import("/static/js/record/reprocess-dialog.js").then((m) => {
  window.__refreshes = window.__refreshes || 0;
  const ctx = { recording: rec, task: null, runs: [], refresh: async () => { window.__refreshes += 1; } };
  return m.openReprocessDialog(ctx, opts);
});

async function openFor(page, rec, opts = {}) {
  await page.evaluate(OPEN, [rec.id, rec, opts]);
  return page.waitForFunction(() => document.getElementById("reprocess-dialog")?.open, null, { timeout: 3000 })
    .then(() => true, () => false);
}

// The dialog's state once the preview for `count` requests has landed.
function footer(page) {
  return page.evaluate(() => {
    const select = document.getElementById("reprocess-stage");
    const shown = (el) => Boolean(el && el.getClientRects().length && getComputedStyle(el).visibility !== "hidden");
    const stages = Array.from(select?.options || []).filter((o) => o.value);
    return {
      open: document.getElementById("reprocess-dialog").open,
      value: select?.value ?? null,
      labels: stages.map((o) => o.textContent.trim()),
      values: stages.map((o) => o.value),
      enabled: stages.filter((o) => !o.disabled).map((o) => o.value),
      start: !document.getElementById("reprocess-start-btn").disabled,
      startText: document.getElementById("reprocess-start-btn").textContent.trim(),
      resendShown: shown(document.getElementById("reprocess-resend-row")),
      resend: document.getElementById("reprocess-resend")?.checked ?? null,
      hint: shown(document.getElementById("reprocess-hint")) ? document.getElementById("reprocess-hint").textContent.trim() : "",
      error: shown(document.getElementById("reprocess-error")) ? document.getElementById("reprocess-error").textContent.trim() : "",
      busy: document.getElementById("reprocess-dialog").dataset.previewing === "true",
    };
  });
}

// Wait until the dialog has no preview pending and `cond` holds.
async function settledFooter(page, cond, ms = 3000) {
  const end = Date.now() + ms;
  let last = null;
  while (Date.now() < end) {
    last = await footer(page);
    if (!last.busy && cond(last)) return last;
    await page.waitForTimeout(50);
  }
  return last;
}

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const previews = [];
  const starts = [];
  // What the next start answers: [status, body].
  let startAnswer = [201, { id: "run-2" }];
  let previewRefusal = null;
  let previewCode = null;
  let failPromptsOnce = false;
  let promptLoads = 0;
  // The token the next acquire of the edit lock hands out (an unfinished
  // run is edited under its lock; reprocess-dialog-lock.mjs tests the lock).
  let nextToken = "tok-1";
  const routes = api();
  const stub = await startRecordServer({
    api: routes,
    async onRequest(req, res, { path }) {
      if (path === "/api/prompts" && req.method === "GET") {
        promptLoads += 1;
        if (failPromptsOnce) {
          failPromptsOnce = false;
          json(res, { detail: "boom" }, 500);
          return true;
        }
        json(res, PROMPTS);
        return true;
      }
      if (/^\/api\/tasks\/[^/]+\/edit-lock$/.test(path)) {
        await readBody(req);
        if (req.method === "POST") json(res, { token: nextToken, expires_at: "2026-12-17T10:02:00Z", mode: "queued" });
        else if (req.method === "PUT") json(res, { expires_at: "2026-12-17T10:02:00Z" });
        else {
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
          json(res, previewFor(m[1], body.options, previewRefusal, previewCode));
        } else {
          starts.push({ rec: m[1], body });
          json(res, startAnswer[1], startAnswer[0]);
        }
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const rec = (id) => routes[`/api/recordings/${id}`];
  const browser = await launch();
  const expected = (p, s) => (p === "/api/prompts" && s === 500) || (/\/reprocess$/.test(p) && (s === 409 || s === 422));
  try {
    // ---- a, b, c, d (en) ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_DANGLING}`, { allowStatus: expected });
      await page.waitForFunction(() => document.getElementById("record-header")?.hidden === false, null, { timeout: 8000 });

      // a: untouched, dangling refs and the historical summary ref.
      if (!(await openFor(page, rec(REC_DANGLING)))) fail("a: the dialog did not open");
      const a = await settledFooter(page, () => previews.length >= 1);
      if (!same(previews[0]?.body, { options: FORM_SEEDED, lock_token: null })) {
        fail(`a: the first preview sent ${JSON.stringify(previews[0]?.body)}`);
      }
      if (!same(a.values, STAGES)) fail(`a: stage options ${JSON.stringify(a.values)}`);
      if (!same(a.labels, LABELS.en)) fail(`a: stage labels ${JSON.stringify(a.labels)}`);
      if (!same(a.enabled, STAGES)) fail(`a: selectable ${JSON.stringify(a.enabled)}, expected all 7`);
      if (a.value !== "") fail(`a: nothing changed, yet ${JSON.stringify(a.value)} is selected`);
      if (a.start) fail("a: Start is enabled with no stage picked");
      if (a.startText !== "Start") fail(`a: the button reads ${JSON.stringify(a.startText)}`);
      if (a.resendShown) fail("a: Send again shows without destinations");
      if (a.hint !== COPY.en.hint) fail(`a: with no stage picked the hint reads ${JSON.stringify(a.hint)}`);
      // The select is named by a label in front of it.
      const named = await page.evaluate(() => {
        const select = document.getElementById("reprocess-stage");
        const label = select.labels[0];
        const box = label?.getBoundingClientRect();
        return {
          label: label?.textContent.trim() ?? null, placeholder: select.options[0].textContent.trim(),
          before: Boolean(box && box.width && box.right <= select.getBoundingClientRect().left),
          describes: document.getElementById("reprocess-start-btn").getAttribute("aria-describedby"),
        };
      });
      if (!same(named, { label: "Start from", placeholder: "choose a stage", before: true, describes: "reprocess-hint" })) {
        fail(`a: the stage select is named ${JSON.stringify(named)}`);
      }

      // b: Speakers off.
      await page.click("#diarize-pill");
      const b = await settledFooter(page, (s) => s.value === "diarization");
      if (b.value !== "diarization") fail(`b: toggling Speakers selected ${JSON.stringify(b.value)}`);
      if (!same(b.enabled, ["download", "transcription", "diarization"])) fail(`b: selectable ${JSON.stringify(b.enabled)}`);
      if (!b.start) fail("b: Start is disabled with Speakers auto-selected");
      if (b.hint !== "") fail(`b: with a stage selected the hint reads ${JSON.stringify(b.hint)}`);
      if (!same(previews.at(-1)?.body.options, { ...FORM_SEEDED, diarize: false })) fail(`b: the preview sent ${JSON.stringify(previews.at(-1)?.body.options)}`);

      // c: back on: all selectable, no stale auto-selection.
      await page.click("#diarize-pill");
      const c = await settledFooter(page, (s) => s.enabled.length === 7);
      if (!same(c.enabled, STAGES)) fail(`c: toggled back, selectable ${JSON.stringify(c.enabled)}`);
      if (c.value !== "") fail(`c: toggled back, ${JSON.stringify(c.value)} stays selected`);
      if (c.start) fail("c: toggled back, Start is enabled with nothing picked");

      // c: the user's own pick survives a change while it stays selectable.
      await page.selectOption("#reprocess-stage", "transcription");
      await page.click("#diarize-pill");
      const c2 = await settledFooter(page, (s) => s.enabled.length === 3);
      if (c2.value !== "transcription") fail(`c: the user's pick became ${JSON.stringify(c2.value)}`);
      await page.click("#diarize-pill");
      const c3 = await settledFooter(page, (s) => s.enabled.length === 7);
      if (c3.value !== "transcription") fail(`c: back again, the pick became ${JSON.stringify(c3.value)}`);
      // "Prompts" is there for a restart of the summary; the pick is Prompts.
      await page.selectOption("#reprocess-stage", "prompts");
      if (!(await footer(page)).start) fail("c: Start is disabled with Prompts picked");

      // c: a preset picked from the menu is a change too.
      const before = previews.length;
      await page.click("#preset-pill");
      await page.click('#preset-menu-list .pick-row:has-text("Plain")');
      const c4 = await settledFooter(page, () => previews.length > before);
      if (!same(previews.at(-1)?.body.options, { ...FORM_SEEDED, language: "en", diarize: false, prompts: [] })) {
        fail(`c: after picking a preset the preview sent ${JSON.stringify(previews.at(-1)?.body.options)}`);
      }
      if (c4.value !== "diarization") fail(`c: after picking a preset ${JSON.stringify(c4.value)} is selected`);
      await page.keyboard.press("Escape");
      await page.waitForFunction(() => !document.getElementById("task-form").closest("#reprocess-dialog"), null, { timeout: 2000 });

      // a: a recording without an options snapshot shows the defaults.
      const n0 = previews.length;
      if (!(await openFor(page, rec(REC_NULL)))) fail("a: the dialog did not open without a snapshot");
      const nul = await settledFooter(page, () => previews.length > n0);
      if (!same(previews.at(-1)?.body, { options: FORM_NO_SNAPSHOT, lock_token: null })) {
        fail(`a: without a snapshot the preview sent ${JSON.stringify(previews.at(-1)?.body)}`);
      }
      if (nul.value !== "" || !same(nul.enabled, STAGES)) fail(`a: without a snapshot ${JSON.stringify({ value: nul.value, enabled: nul.enabled })}`);
      await page.keyboard.press("Escape");
      await page.waitForFunction(() => !document.getElementById("task-form").closest("#reprocess-dialog"), null, { timeout: 2000 });

      // a: a language the select does not list is kept, and gone after close.
      const i0 = previews.length;
      if (!(await openFor(page, rec(REC_ITALIAN)))) fail("a: the dialog did not open for the Italian recording");
      await settledFooter(page, () => previews.length > i0);
      if (!same(previews.at(-1)?.body, { options: FORM_ITALIAN, lock_token: null })) {
        fail(`a: an unlisted language sent ${JSON.stringify(previews.at(-1)?.body)}`);
      }
      await page.keyboard.press("Escape");
      await page.waitForFunction(() => !document.getElementById("task-form").closest("#reprocess-dialog"), null, { timeout: 2000 });
      const langs = await page.evaluate(() => Array.from(document.getElementById("language").options).map((o) => o.value));
      if (langs.includes("it")) fail(`a: the unlisted language stayed in the list's select: ${JSON.stringify(langs)}`);

      // d: Send again, and a 201.
      const d0 = previews.length;
      if (!(await openFor(page, rec(REC_DELIVERED)))) fail("d: the dialog did not open");
      const d = await settledFooter(page, () => previews.length > d0);
      if (!same(previews.at(-1)?.body.options, FORM_DELIVERED)) fail(`d: the preview sent ${JSON.stringify(previews.at(-1)?.body.options)}`);
      if (!d.resendShown) fail("d: Send again is hidden although the settings name a destination");
      if (d.resend !== true) fail("d: Send again is not on by default");
      const resendLabel = await page.evaluate(() => document.getElementById("reprocess-resend-row").textContent.trim());
      if (resendLabel !== COPY.en.resend) fail(`d: the checkbox reads ${JSON.stringify(resendLabel)}`);
      const beside = await page.evaluate(() => document.getElementById("delivery-select-field").nextElementSibling?.id);
      if (beside !== "reprocess-resend-row") fail(`d: next to "Deliver to" stands ${JSON.stringify(beside)}`);
      await page.uncheck("#reprocess-resend");
      await page.selectOption("#reprocess-stage", "delivery");
      startAnswer = [201, { id: "run-2" }];
      await page.click("#reprocess-start-btn");
      const closed = await page.waitForFunction(
        () => !document.getElementById("reprocess-dialog").open && !document.getElementById("task-form").closest("#reprocess-dialog"),
        null, { timeout: 3000 },
      ).then(() => true, () => false);
      if (!closed) fail("d: a 201 did not close the dialog");
      // The list's form has no such choice.
      if (await page.evaluate(() => Boolean(document.querySelector("#task-form #reprocess-resend-row")))) fail("d: \"Send the results again\" stayed in the new-task form");
      if (!same(starts.at(-1)?.body, { options: FORM_DELIVERED, start_stage: "delivery", resend: false, lock_token: null })) {
        fail(`d: Start sent ${JSON.stringify(starts.at(-1)?.body)}`);
      }
      const refreshed = await page.waitForFunction(() => window.__refreshes === 1, null, { timeout: 2000 }).then(() => true, () => false);
      if (!refreshed) fail(`d: the page re-read ${await page.evaluate(() => window.__refreshes)} times after a 201, expected 1`);

      // A re-read that fails after an action is handed to the live re-reads.
      const resyncs = await page.evaluate(async () => {
        const { reread } = await import("/static/js/record/load.js");
        let count = 0;
        await reread({ refresh: async () => { throw new Error("offline"); }, live: { resync: () => { count += 1; } } }, "a test");
        return count;
      });
      if (resyncs !== 1) fail(`d: a failed re-read asked the live re-reads ${resyncs} times, expected 1`);

      // f: a 409 being_edited stays open with the message.
      nextToken = "tok-1";
      if (!(await openFor(page, rec(REC_DANGLING), { run: { id: "run-1", status: "queued", options: DANGLING_OPTIONS } }))) fail("f: the dialog did not open");
      await settledFooter(page, (s) => s.enabled.length === 7);
      if (previews.at(-1)?.body.lock_token !== "tok-1") fail(`f: the preview sent lock_token ${JSON.stringify(previews.at(-1)?.body.lock_token)}`);
      await page.selectOption("#reprocess-stage", "prompts");
      startAnswer = [409, { detail: "being_edited" }];
      await page.click("#reprocess-start-btn");
      const f = await settledFooter(page, (s) => s.error !== "");
      if (f.error !== BEING_EDITED) fail(`f: a 409 being_edited reads ${JSON.stringify(f.error)}`);
      if (!f.open) fail("f: a 409 closed the dialog");
      if (starts.at(-1)?.body.lock_token !== "tok-1") fail(`f: Start sent lock_token ${JSON.stringify(starts.at(-1)?.body.lock_token)}`);

      // f: the preview's refusal is a sentence, and Start stays disabled.
      previewRefusal = "archived";
      await page.click("#diarize-pill");
      const fr = await settledFooter(page, (s) => s.error === ARCHIVED);
      if (fr.error !== ARCHIVED) fail(`f: the preview's "archived" reads ${JSON.stringify(fr.error)}`);
      if (fr.start) fail("f: Start is enabled under a refusal");
      if (fr.hint !== "") fail(`f: a refusal shows with the hint ${JSON.stringify(fr.hint)}`);
      previewRefusal = null;
      await page.click("#diarize-pill");
      await settledFooter(page, (s) => s.error === "" && s.enabled.length === 7);

      // f: run_in_progress inline; then lock_lost, after which Start stays off.
      await page.selectOption("#reprocess-stage", "prompts");
      for (const [code, text] of [["run_in_progress", RUN_IN_PROGRESS], ["lock_lost", LOCK_LOST]]) {
        startAnswer = [409, { detail: code }];
        await page.click("#reprocess-start-btn");
        const r = await settledFooter(page, (s) => s.error === text);
        if (r.error !== text) fail(`f: a 409 ${code} reads ${JSON.stringify(r.error)}`);
        if (!r.open) fail(`f: a 409 ${code} closed the dialog`);
        if (code === "run_in_progress" && !r.start) fail("f: after run_in_progress Start is disabled");
        if (code === "lock_lost" && r.start) fail("f: after lock_lost Start is enabled");
      }
      // A later change does not bring Start back, asks no preview and keeps
      // the message.
      const lostPreviews = previews.length;
      await page.click("#diarize-pill");
      await page.waitForTimeout(400);
      const after = await footer(page);
      if (after.start) fail("f: after lock_lost a settings change enabled Start again");
      if (previews.length !== lostPreviews) fail("f: after lock_lost a settings change asked for a preview");
      if (after.error !== LOCK_LOST) fail(`f: after lock_lost and a change the message reads ${JSON.stringify(after.error)}`);
      await page.keyboard.press("Escape");
      await page.waitForFunction(() => !document.getElementById("task-form").closest("#reprocess-dialog"), null, { timeout: 2000 });

      // f: a 200 (an edit applied) closes and re-reads.
      const refreshesBefore = await page.evaluate(() => window.__refreshes);
      nextToken = "tok-3";
      if (!(await openFor(page, rec(REC_DANGLING), { run: { id: "run-1", status: "queued", options: DANGLING_OPTIONS } }))) fail("f: the dialog did not open for a 200");
      await settledFooter(page, (s) => s.enabled.length === 7);
      await page.selectOption("#reprocess-stage", "prompts");
      startAnswer = [200, { applied: true }];
      await page.click("#reprocess-start-btn");
      const closed200 = await page.waitForFunction(
        () => !document.getElementById("reprocess-dialog").open && !document.getElementById("task-form").closest("#reprocess-dialog"),
        null, { timeout: 3000 },
      ).then(() => true, () => false);
      if (!closed200) fail("f: a 200 did not close the dialog");
      const reread200 = await page.waitForFunction((n) => window.__refreshes === n + 1, refreshesBefore, { timeout: 2000 }).then(() => true, () => false);
      if (!reread200) fail("f: a 200 did not re-read the page once");
      if (await page.evaluate(() => !document.getElementById("app-toast").hidden)) fail("f: a 200 showed the pending toast");
      if (errors.length) fail(`en: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- e: a 202 closes with the toast, en/ru/de ----
    for (const locale of ["en", "ru", "de"]) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_DANGLING}`, {
        allowStatus: expected,
        init: `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}`,
      });
      await page.waitForFunction(() => document.getElementById("record-header")?.hidden === false, null, { timeout: 8000 });
      // A running run asks first.
      const confirms = [];
      page.on("dialog", (d) => {
        confirms.push(d.message());
        d.accept();
      });
      nextToken = "tok-2";
      if (!(await openFor(page, rec(REC_DANGLING), { run: { id: "run-1", status: "running", options: DANGLING_OPTIONS } }))) fail(`e ${locale}: the dialog did not open`);
      if (!same(confirms, [CONFIRM_RUNNING[locale]])) fail(`e ${locale}: confirms ${JSON.stringify(confirms)}`);
      const e = await settledFooter(page, (s) => s.enabled.length === 7);
      if (!same(e.labels, LABELS[locale])) fail(`e ${locale}: stage labels ${JSON.stringify(e.labels)}`);
      const copy = await page.evaluate(() => ({
        start: document.getElementById("reprocess-start-btn").textContent.trim(),
        label: document.getElementById("reprocess-stage").labels[0]?.textContent.trim(),
        choose: document.getElementById("reprocess-stage").options[0].textContent.trim(),
        resend: document.getElementById("reprocess-resend-row").textContent.trim(),
        hint: document.getElementById("reprocess-hint").textContent.trim(),
      }));
      if (!same(copy, COPY[locale])) {
        fail(`e ${locale}: the footer reads ${JSON.stringify(copy)}`);
      }
      // f: a refusal worded in English reads in the page's language.
      for (const worded of WORDED) {
        const want = worded[locale];
        previewRefusal = worded.error;
        previewCode = worded.code;
        await page.click("#diarize-pill");
        const refused = await settledFooter(page, (s) => s.error === want);
        if (refused.error !== want) fail(`f ${locale}: the preview's ${worded.code} reads ${JSON.stringify(refused.error)}`);
        previewRefusal = null;
        previewCode = null;
        await page.click("#diarize-pill");
        await settledFooter(page, (s) => s.error === "" && s.enabled.length === 7);
        await page.selectOption("#reprocess-stage", "clean_text");
        startAnswer = [422, { detail: worded.error, code: worded.code }];
        await page.click("#reprocess-start-btn");
        const start = await settledFooter(page, (s) => s.error === want);
        if (start.error !== want) fail(`f ${locale}: Start's ${worded.code} reads ${JSON.stringify(start.error)}`);
        if (!start.open) fail(`f ${locale}: Start's ${worded.code} closed the dialog`);
      }
      const untold = await page.evaluate((codes) => codes.filter((code) => reprocessRefusalText(code) === code), OTHER_CODES);
      if (untold.length) fail(`f ${locale}: no sentence for ${JSON.stringify(untold)}`);
      await page.selectOption("#reprocess-stage", "clean_text");
      startAnswer = [202, { applied: false, pending: true }];
      await page.click("#reprocess-start-btn");
      const toast = await page.waitForFunction(() => {
        const el = document.getElementById("app-toast");
        return el && !el.hidden && el.textContent.trim();
      }, null, { timeout: 3000 }).then((h) => h.jsonValue(), () => "");
      if (toast !== TOAST[locale]) fail(`e ${locale}: the toast reads ${JSON.stringify(toast)}`);
      if (await page.evaluate(() => document.getElementById("reprocess-dialog").open)) fail(`e ${locale}: a 202 left the dialog open`);
      // A refusal of that run's change (record/live.js) replaces the line.
      await page.evaluate(() => showToast("refused", { key: "edit:run-1" }));
      const lines = await page.evaluate(() => Array.from(document.querySelectorAll("#app-toast .app-toast-line"), (n) => n.textContent));
      if (!same(lines, ["refused"])) fail(`e ${locale}: after the refusal the toast shows ${JSON.stringify(lines)}`);
      if (errors.length) fail(`e ${locale}: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- g: a failed load is retried on the next open ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_DANGLING}`, { allowStatus: expected });
      await page.waitForFunction(() => document.getElementById("record-header")?.hidden === false, null, { timeout: 8000 });
      const loads0 = promptLoads;
      const previews0 = previews.length;
      failPromptsOnce = true;
      if (!(await openFor(page, rec(REC_DANGLING)))) fail("g: the dialog did not open after a failed load");
      const failed = await settledFooter(page, (s) => s.error !== "");
      if (failed.error !== FORM_DATA) fail(`g: a failed load reads ${JSON.stringify(failed.error)}`);
      await page.selectOption("#reprocess-stage", "prompts").catch(() => {});
      if ((await footer(page)).start) fail("g: Start is enabled after a failed load");
      await page.waitForTimeout(400);
      if (previews.length !== previews0) fail("g: a dialog whose data failed to load asked for a preview");
      // A settings change asks no preview either, and keeps the message.
      await page.click("#diarize-pill");
      await page.waitForTimeout(400);
      if (previews.length !== previews0) fail("g: a settings change after a failed load asked for a preview");
      const changed = await footer(page);
      if (changed.error !== FORM_DATA) fail(`g: after a settings change the message reads ${JSON.stringify(changed.error)}`);
      if (changed.start) fail("g: Start is enabled after a settings change following a failed load");
      await page.keyboard.press("Escape");
      await page.waitForFunction(() => !document.getElementById("task-form").closest("#reprocess-dialog"), null, { timeout: 2000 });
      if (!(await openFor(page, rec(REC_DANGLING)))) fail("g: the dialog did not open again");
      const rows = await page.evaluate(() => document.querySelectorAll("#prompt-select .prompt-row").length);
      if (promptLoads - loads0 !== 2) fail(`g: the prompts were asked for ${promptLoads - loads0} times over two opens, expected 2`);
      if (rows !== PROMPTS.length) fail(`g: after the retry the picker has ${rows} prompts, expected ${PROMPTS.length}`);
      const retried = await settledFooter(page, (s) => s.enabled.length === 7);
      if (retried.error !== "") fail(`g: after the retry the dialog says ${JSON.stringify(retried.error)}`);
      const real = errors.filter((e) => !e.includes("Failed to load prompts"));
      if (real.length) fail(`g: ${real.join("; ")}`);
      await page.close();
    }

    // ---- h: short viewports ----
    for (const viewport of [{ width: 375, height: 375 }, { width: 1100, height: 450 }, { width: 1100, height: 700 }]) {
      const at = `${viewport.width}x${viewport.height}`;
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_DELIVERED}`, {
        // The longest texts of the three.
        viewport, init: 'try { localStorage.setItem("vts_locale", "de"); } catch {}',
      });
      await page.waitForFunction(() => document.getElementById("record-header")?.hidden === false, null, { timeout: 8000 });
      if (!(await openFor(page, rec(REC_DELIVERED)))) fail(`${at}: the dialog did not open`);
      await settledFooter(page, (s) => s.enabled.length === 7);
      // Reachable: scrolled into view (the dialog's body may scroll), the
      // element is what the point hits.
      const reach = (sel) => page.evaluate((s) => {
        const el = document.querySelector(s);
        el.scrollIntoView({ block: "nearest" });
        const r = el.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(r.height / 2, 8));
        return Boolean(hit && (hit === el || el.contains(hit)));
      }, sel);
      // The first row's bubbles are not cut off at the top of a dialog that clips.
      const bubble = await page.evaluate(() => {
        const d = document.getElementById("reprocess-dialog");
        if (getComputedStyle(d).overflowY === "visible") return 0;
        const tops = Array.from(d.querySelectorAll(".option-pill[data-tooltip]")).filter((pill) => pill.getClientRects().length)
          .map((pill) => pill.getBoundingClientRect().top + parseFloat(getComputedStyle(pill, "::after").top));
        return Math.min(...tops) - d.getBoundingClientRect().top;
      });
      if (bubble < 0) fail(`${at}: a pill's tooltip starts ${-bubble}px above the dialog`);
      for (const sel of ["#preset-pill", "#reprocess-stage", "#reprocess-start-btn", "#reprocess-resend", "#reprocess-close-btn"]) {
        if (!(await reach(sel))) fail(`${at}: ${sel} cannot be reached`);
      }
      const pickers = [
        ["preset menu", "#preset-pill", "#preset-menu", ".pick-row"],
        ["prompt picker", "#prompt-select .prompt-select-toggle", "#prompt-select .prompt-select-popover", ".prompt-row"],
        ["delivery picker", "#delivery-select .prompt-select-toggle", "#delivery-select .prompt-select-popover", "label, .menu-item"],
      ];
      // Each picker opened with its toggle at the top and at the bottom of
      // the dialog's visible box: below, a picker may open upwards.
      for (const [label, toggle, pop, rowSel, block] of pickers.flatMap((p) => [[...p, "start"], [...p, "end"]])) {
        await page.evaluate(([s, b]) => document.querySelector(s).scrollIntoView({ block: b }), [toggle, block]);
        await page.click(toggle);
        const m = await page.evaluate(([popSel, rs]) => {
          const d = document.getElementById("reprocess-dialog");
          const p = document.querySelector(popSel);
          const list = p ? Array.from(p.querySelectorAll(rs)) : [];
          const hits = [list[0], list[list.length - 1]].filter(Boolean).map((row) => {
            row.scrollIntoView({ block: "nearest" });
            const r = row.getBoundingClientRect();
            const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return Boolean(hit && p.contains(hit));
          });
          // A dialog that does not clip lets a picker hang out of it; the
          // page's own width is checked below.
          const clips = getComputedStyle(d).overflowX !== "visible";
          return { hits, sideways: clips ? d.scrollWidth - d.clientWidth : 0 };
        }, [pop, rowSel]);
        const hits = m.hits;
        if (hits.length !== 2 || hits.includes(false)) fail(`${at}: the ${label} (toggle at the ${block}) has its first or last row clipped (${JSON.stringify(hits)})`);
        if (m.sideways > 0) fail(`${at}: with the ${label} open the dialog scrolls sideways by ${m.sideways}px`);
        await page.keyboard.press("Escape");
        if (!(await page.evaluate(() => document.getElementById("reprocess-dialog").open))) {
          fail(`${at}: Escape on the ${label} closed the dialog`);
          await openFor(page, rec(REC_DELIVERED));
        }
      }
      const wide = await page.evaluate(() => document.documentElement.scrollWidth);
      if (wide > viewport.width) fail(`${at}: the page scrolls sideways (${wide})`);
      if (errors.length) fail(`${at}: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
