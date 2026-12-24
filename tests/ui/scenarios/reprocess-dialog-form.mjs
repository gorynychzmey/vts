// The reprocess dialog hosts the real new-task form (vts-6ybt, Stage 3b
// Task 3): #task-form itself moves into the dialog, not a copy of it.
//
//  a. Opened for a recording, the dialog shows the recording's options:
//     the exact checkbox states, the selected prompts, the destinations and
//     the language. The URL row, the file input, the tags row and the
//     submit button are hidden; preset saving is not offered.
//  b. The preset pill names the preset whose options equal the pre-filled
//     ones, "Custom" after one toggle, and the preset again when toggled
//     back. The match goes through the vendor prompt's historical ref (the
//     Default preset stores {system, summary}; the recording names the row's
//     uuid). An unfinished run pre-fills from the run's own options.
//  c. Enter in a control does not create a task. Escape closes the dialog
//     and the close button does too; either way the form goes back to its
//     place with its previous values and preset state, and after the in-app
//     "← Library" navigation the list's form has its URL and tags rows.
//  d. There is exactly one #task-form in the DOM throughout.
//  f. Whether the list's form had its settings collapsed or open, the dialog
//     shows all of them without the button and the summary, and gives the
//     form back as it was (vts-esuy).
//  e. ru/de copy; at 375 px in light and dark nothing scrolls sideways.
import { launch, openTaskSettings } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "reprocess-dialog-form";

const REC_A = "0c0c0c0c-3333-4222-8333-000000000001";
const REC_B = "0c0c0c0c-3333-4222-8333-000000000002";
const VENDOR = "9a9a9a9a-0000-4000-8000-000000000001";

const PROMPTS = [
  // The vendor prompt as the server serves it since vts-kujy: an ordinary row
  // with a uuid, flagged is_system.
  { source: "user", id: VENDOR, name: "Summary", is_system: true, editable: true },
  { source: "user", id: "memo", name: "Memo", is_system: false, editable: true },
  { source: "user", id: "notes", name: "Notes", is_system: false, editable: true },
  // A realistic list, so the pickers are taller than the room under them.
  ...["Action items", "Decisions", "Questions", "Glossary", "Follow-ups"].map((n, i) => (
    { source: "user", id: `extra-${i}`, name: n, is_system: false, editable: true }
  )),
];

const PRESETS = [
  {
    source: "system", id: "default", name: "Default", editable: false,
    // The historical ref every stored preset carries.
    options: { language: "", audio_only: false, transcript: true, diarize: false, prompts: [{ source: "system", id: "summary" }] },
  },
  {
    source: "user", id: "p-meet", name: "Meeting", editable: true,
    options: {
      language: "de", audio_only: false, transcript: true, diarize: true, speaker_no_manual_stop: true,
      prompts: [{ source: "user", id: "memo" }], delivery: [{ deliver_to: "d1" }], tags: [],
    },
  },
  {
    // Carries a tag: picked inside the dialog, it must leave the tag field be.
    source: "user", id: "p-tagged", name: "Tagged", editable: true,
    options: {
      language: "en", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
      prompts: [{ source: "user", id: "notes" }], delivery: [], tags: ["t1"],
    },
  },
  ...["Lecture", "Podcast"].map((n, i) => ({
    source: "user", id: `p-extra-${i}`, name: n, editable: true,
    options: { language: "en", transcript: true, prompts: [{ source: "user", id: `extra-${i}` }] },
  })),
];

const A_OPTIONS = {
  language: "de", audio_only: false, transcript: true, diarize: true, speaker_no_manual_stop: true,
  prompts: [{ source: "user", id: "memo" }], delivery: [{ deliver_to: "d1" }],
};
// Made from Default: the form posted the vendor row's own ref.
const B_OPTIONS = {
  language: "", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
  prompts: [{ source: "user", id: VENDOR }], delivery: [],
};
const RUN_OPTIONS = {
  language: "ru", audio_only: true, transcript: true, diarize: false, speaker_no_manual_stop: false,
  prompts: [{ source: "user", id: "notes" }], delivery: [],
};

// What the list's form holds once the Default preset is applied.
const DEFAULT_FORM = {
  language: "", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
  prompts: [{ source: "user", id: VENDOR }], delivery: [],
};

function api() {
  const blocks = [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }];
  const routes = recordApi([
    recording(REC_A, { options: A_OPTIONS, has_media: false, seen_at: "2026-12-12T11:00:00Z" }),
    recording(REC_B, { options: B_OPTIONS, has_media: false, seen_at: "2026-12-12T11:00:00Z" }),
  ], { [REC_A]: blocks, [REC_B]: blocks });
  return {
    ...routes,
    "/api/prompts": PROMPTS,
    "/api/presets": PRESETS,
    "/api/me/default_preset": { source: "system", id: "default" },
    "/api/delivery-adapters": {
      adapters: [{ name: "webdav", label: "WebDAV", fields: [] }],
      incompatible: {},
      variants: [{ value: "summary", label: "delivery.variant.summary" }],
    },
    "/api/delivery-targets": ["Nextcloud", "Archive", "Team share", "Backup", "Inbox"].map((n, i) => (
      { id: `d${i + 1}`, name: n, adapter: "webdav", credential_id: "c1", config: {} }
    )),
    "/api/delivery-credentials": [{ id: "c1", name: "nc", adapter: "webdav", config: {} }],
    "/api/tags": [{ id: "t1", name: "work" }],
    "/api/recordings": { items: [], total: 0, next_cursor: null },
    "/api/tasks/count": { total: 0 },
    // What the list page reads after "← Library".
    "/api/progress-weights": {},
    "/api/uploads/config": { chunked_threshold_bytes: 52428800, chunk_bytes: 8388608, max_upload_bytes: 2147483648 },
  };
}

// The form's state as the page sees it.
function formState(page) {
  return page.evaluate(() => {
    const f = document.getElementById("task-form");
    const shown = (el) => Boolean(el && el.getClientRects().length && getComputedStyle(el).visibility !== "hidden");
    const sel = (id) => Array.from(document.querySelectorAll(`#${id} input[type="checkbox"]:checked`))
      .map((cb) => `${cb.dataset.source || ""}:${cb.dataset.id || cb.value || ""}`);
    return {
      forms: document.querySelectorAll("#task-form").length,
      inDialog: Boolean(f?.closest("#reprocess-dialog")),
      mode: Boolean(f?.classList.contains("reprocess-mode")),
      hidden: Boolean(f?.hidden),
      parentId: f?.parentElement?.closest("[id]")?.id || null,
      nextIsSibling: f?.previousElementSibling?.classList.contains("new-task-header") || false,
      language: f?.language.value,
      audio_only: f?.audio_only.checked,
      transcript: f?.transcript.checked,
      diarize: f?.diarize.checked,
      speaker_no_manual_stop: f?.speaker_no_manual_stop.checked,
      prompts: sel("prompt-select"),
      delivery: Array.from(document.querySelectorAll("#delivery-select input[type=checkbox]:checked")).map((cb) => cb.value || cb.dataset.id),
      pill: document.getElementById("preset-pill-label")?.textContent.trim(),
      dirty: shown(document.getElementById("preset-dirty-badge")),
      urlRow: shown(f?.querySelector(".url-row")),
      fileInput: shown(document.getElementById("file-input")),
      tagsRow: shown(f?.querySelector(".tags-row")),
      settings: shown(document.getElementById("task-settings")),
      settingsExpanded: document.getElementById("task-settings-toggle")?.getAttribute("aria-expanded"),
      settingsExtras: ["task-settings-toggle", "task-settings-summary", "task-settings-changed"]
        .filter((id) => shown(document.getElementById(id))),
      submit: shown(document.getElementById("submit-btn")),
      promptsShown: shown(document.getElementById("prompt-select")),
      deliveryShown: shown(document.getElementById("delivery-select-field")),
      dialogOpen: Boolean(document.getElementById("reprocess-dialog")?.open),
      title: document.querySelector("#reprocess-dialog h2")?.textContent.trim(),
      tags: typeof formTagField !== "undefined" && formTagField ? formTagField.getNames() : null,
    };
  });
}

const OPEN = (args) => import("/static/js/record/reprocess-dialog.js").then((m) => m.openReprocessDialog(...args));

async function openFor(page, rec, run = null) {
  const ctx = { recording: rec, task: null, runs: [] };
  await page.evaluate(OPEN, [ctx, { run }]);
  return page.waitForFunction(() => document.getElementById("reprocess-dialog")?.open, null, { timeout: 3000 })
    .then(() => true, () => false);
}

// The dialog's `close` event, which gives the form back, is queued after
// close(): wait for the form, not for the dialog.
function formBack(page) {
  return page.waitForFunction(
    () => !document.getElementById("reprocess-dialog").open && !document.getElementById("task-form").closest("#reprocess-dialog"),
    null, { timeout: 2000 },
  ).then(() => true, () => false);
}

async function pageUp(page) {
  return page.waitForFunction(() => document.getElementById("record-header")?.hidden === false, null, { timeout: 8000 })
    .then(() => true, () => false);
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const taskPosts = [];
  const routes = api();
  const recA = routes[`/api/recordings/${REC_A}`];
  const recB = routes[`/api/recordings/${REC_B}`];
  const stub = await startRecordServer({
    api: routes,
    async onRequest(req, res, { path }) {
      if (req.method === "POST" && (path === "/api/tasks" || path.startsWith("/api/tasks/upload"))) taskPosts.push(path);
      if (req.method === "GET" && path === "/api/recordings") {
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify({ items: [], total: 0, next_cursor: null }));
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  try {
    // ---- a, b, c, d (en) ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_A}?from=library`);
      if (!(await pageUp(page))) fail("en: the page never came up");
      const start = await formState(page);
      if (start.forms !== 1) fail(`d: ${start.forms} #task-form before opening`);

      // The form's state before the dialog: loaded, so the Default preset is
      // applied; a hand-typed tag on top.
      // A destination picked on top too, so the restore has something to
      // restore (the Default preset names none).
      await page.evaluate(async () => {
        await ensureFormData();
        formTagField.setNames(["handmade"]);
        renderDeliveryMultiselect(deliverySelect, [{ deliver_to: "d2" }]);
      });
      const before = await formState(page);
      const wantBefore = { ...DEFAULT_FORM, prompts: [`user:${VENDOR}`], delivery: [] };
      for (const k of ["language", "audio_only", "transcript", "diarize", "speaker_no_manual_stop"]) {
        if (before[k] !== wantBefore[k]) fail(`before: ${k} is ${JSON.stringify(before[k])}, expected ${JSON.stringify(wantBefore[k])}`);
      }
      if (JSON.stringify(before.prompts) !== JSON.stringify(wantBefore.prompts)) fail(`before: prompts ${JSON.stringify(before.prompts)}`);
      if (before.pill !== "Default") fail(`before: the pill reads ${JSON.stringify(before.pill)}, expected "Default"`);
      const deliveryOf = () => page.evaluate(() => selectedDeliveryRefs(deliverySelect).map((r) => r.deliver_to));
      if (JSON.stringify(await deliveryOf()) !== JSON.stringify(["d2"])) fail(`before: delivery ${JSON.stringify(await deliveryOf())}, expected ["d2"]`);
      if (!before.hidden) fail("before: the list's form shows on the recording page");

      // a
      if (!(await openFor(page, recA))) fail("a: the dialog did not open");
      const a = await formState(page);
      if (a.forms !== 1) fail(`d: ${a.forms} #task-form with the dialog open`);
      if (!a.inDialog) fail("a: #task-form is not inside the dialog");
      if (!a.mode) fail("a: the form is not in .reprocess-mode");
      if (a.hidden) fail("a: the form is hidden inside the dialog");
      if (a.title !== "Process again") fail(`a: title ${JSON.stringify(a.title)}`);
      const wantA = { language: "de", audio_only: false, transcript: true, diarize: true, speaker_no_manual_stop: true };
      for (const [k, v] of Object.entries(wantA)) {
        if (a[k] !== v) fail(`a: ${k} is ${JSON.stringify(a[k])}, expected ${JSON.stringify(v)}`);
      }
      if (JSON.stringify(a.prompts) !== JSON.stringify(["user:memo"])) fail(`a: prompts ${JSON.stringify(a.prompts)}, expected ["user:memo"]`);
      if (!a.promptsShown) fail("a: the prompt picker is not shown");
      if (!a.deliveryShown) fail("a: the delivery picker is not shown although a destination exists");
      const deliveryPicked = await page.evaluate(() => selectedDeliveryRefs(deliverySelect).map((r) => r.deliver_to));
      if (JSON.stringify(deliveryPicked) !== JSON.stringify(["d1"])) fail(`a: delivery ${JSON.stringify(deliveryPicked)}, expected ["d1"]`);
      if (a.urlRow) fail("a: the URL row shows in the dialog");
      if (a.fileInput) fail("a: the file input shows in the dialog");
      if (a.tagsRow) fail("a: the tags row shows in the dialog");
      if (a.submit) fail("a: the new-task submit button shows in the dialog");
      if (before.settingsExpanded !== "false") fail(`f: before the dialog the settings are not collapsed (${before.settingsExpanded})`);
      if (!a.settings) fail("f: opened from a collapsed form, the settings are not shown in the dialog");
      if (a.settingsExtras.length) fail(`f: in the dialog these show: ${a.settingsExtras.join(", ")}`);
      if (JSON.stringify(a.tags) !== JSON.stringify(["handmade"])) fail(`a: the form's tags became ${JSON.stringify(a.tags)}`);

      // b
      if (a.pill !== "Meeting") fail(`b: the pill reads ${JSON.stringify(a.pill)}, expected "Meeting"`);
      if (a.dirty) fail("b: the dirty badge shows on a pre-filled form");
      await page.click("#preset-pill");
      const saveShown = await page.evaluate(() => {
        const b = document.getElementById("preset-save-btn");
        return Boolean(b && b.getClientRects().length);
      });
      if (saveShown) fail("b: the preset menu offers saving inside the dialog");
      await page.keyboard.press("Escape");
      if (!(await page.evaluate(() => document.getElementById("reprocess-dialog").open))) {
        fail("b: Escape on the open preset menu closed the dialog too");
        await openFor(page, recA);
      }
      await page.click("#diarize-pill");
      const toggled = await formState(page);
      if (toggled.diarize !== false) fail("b: clicking Speakers did not untick it");
      if (toggled.pill !== "Custom") fail(`b: after one toggle the pill reads ${JSON.stringify(toggled.pill)}, expected "Custom"`);
      if (toggled.dirty) fail("b: a toggle in the dialog marks the preset changed");
      await page.click("#diarize-pill");
      const back = await formState(page);
      if (back.pill !== "Meeting") fail(`b: toggled back, the pill reads ${JSON.stringify(back.pill)}, expected "Meeting"`);
      await page.click("#diarize-pill");

      // b: a preset picked inside the dialog fills the settings only.
      await page.click("#preset-pill");
      await page.click('#preset-menu-list .pick-row:has-text("Tagged")').catch(() => fail('b: no "Tagged" row in the preset menu'));
      const picked = await formState(page);
      const wantPicked = { language: "en", diarize: false, pill: "Tagged", dirty: false, dialogOpen: true };
      for (const [k, v] of Object.entries(wantPicked)) {
        if (picked[k] !== v) fail(`b: after picking Tagged, ${k} is ${JSON.stringify(picked[k])}, expected ${JSON.stringify(v)}`);
      }
      if (JSON.stringify(picked.prompts) !== JSON.stringify(["user:notes"])) fail(`b: after picking Tagged, prompts ${JSON.stringify(picked.prompts)}`);
      if (JSON.stringify(picked.tags) !== JSON.stringify(["handmade"])) fail(`b: picking a preset in the dialog changed the tags to ${JSON.stringify(picked.tags)}`);
      if (await page.isVisible("#preset-dangling-hint")) fail("b: the dangling-prompt hint shows in the dialog");

      // c: nothing in the dialog creates a task. A URL is in the (hidden)
      // field, so a submit that got through would pass validation and post.
      await page.evaluate(() => { document.getElementById("url").value = "https://example.com/v"; });
      await page.focus("#transcript");
      await page.keyboard.press("Enter");
      await page.focus("#diarize");
      await page.keyboard.press("Enter");
      const submitted = await page.evaluate(() => {
        let reached = false;
        const seen = () => { reached = true; };
        window.addEventListener("submit", seen);
        document.getElementById("task-form").requestSubmit();
        window.removeEventListener("submit", seen);
        return reached;
      });
      if (submitted) fail("c: a submit from inside the dialog reached the page");
      // A request sent after the keys and the submit: once the stub has it, a
      // task POST they caused would have been sent before it.
      await page.evaluate(() => fetch("/api/version?after-submit"));
      if (taskPosts.length) fail(`c: the dialog created a task: ${JSON.stringify(taskPosts)}`);
      if (!(await page.evaluate(() => document.getElementById("reprocess-dialog").open))) fail("c: the dialog closed on Enter");
      await page.evaluate(() => { document.getElementById("url").value = ""; });
      await page.keyboard.press("Escape");
      if (!(await formBack(page))) fail("c: Escape did not close the dialog and give the form back");
      const after = await formState(page);
      if (after.forms !== 1) fail(`d: ${after.forms} #task-form after closing`);
      if (after.inDialog) fail("c: the form stayed in the dialog");
      if (!after.nextIsSibling || after.parentId !== "view-tasks") fail(`c: the form is not back in its place (parent ${after.parentId}, after header ${after.nextIsSibling})`);
      if (after.mode) fail("c: .reprocess-mode stayed on the form");
      if (!after.hidden) fail("c: the form shows on the recording page after closing");
      if (after.settingsExpanded !== "false") fail("f: the collapsed form came back open");
      for (const k of ["language", "audio_only", "transcript", "diarize", "speaker_no_manual_stop", "pill"]) {
        if (after[k] !== before[k]) fail(`c: ${k} is ${JSON.stringify(after[k])} after closing, expected ${JSON.stringify(before[k])}`);
      }
      if (JSON.stringify(after.prompts) !== JSON.stringify(before.prompts)) fail(`c: prompts ${JSON.stringify(after.prompts)} after closing`);
      if (JSON.stringify(after.tags) !== JSON.stringify(["handmade"])) fail(`c: tags ${JSON.stringify(after.tags)} after closing`);
      // The dialog showed ["d1"]; the list's form had ["d2"].
      if (JSON.stringify(await deliveryOf()) !== JSON.stringify(["d2"])) fail(`c: delivery ${JSON.stringify(await deliveryOf())} after closing, expected ["d2"]`);
      const presetState = await page.evaluate(() => ({ ref: presetRefStr(selectedPresetRef), dirty: presetDirty, select: presetSelect.value }));
      if (JSON.stringify(presetState) !== JSON.stringify({ ref: "system:default", dirty: false, select: "system:default" })) {
        fail(`c: the preset state after closing is ${JSON.stringify(presetState)}`);
      }

      // b: Default matches through the historical ref; the close button.
      await page.evaluate(() => setTaskSettingsOpen(true));
      if (!(await openFor(page, recB))) fail("b: the dialog did not open for the second recording");
      const b2 = await formState(page);
      if (b2.pill !== "Default") fail(`b: a recording made from Default shows the pill ${JSON.stringify(b2.pill)}`);
      if (!b2.settings || b2.settingsExtras.length) {
        fail(`f: opened from an open form: ${JSON.stringify({ settings: b2.settings, extras: b2.settingsExtras })}`);
      }
      if (JSON.stringify(b2.prompts) !== JSON.stringify([`user:${VENDOR}`])) fail(`b: prompts ${JSON.stringify(b2.prompts)}`);
      // A second open while one is open changes nothing.
      await page.evaluate(OPEN, [{ recording: recA, task: null, runs: [] }, { run: null }]);
      const twice = await formState(page);
      if (twice.forms !== 1 || twice.pill !== "Default") fail(`b: a second open changed the dialog: ${JSON.stringify({ forms: twice.forms, pill: twice.pill })}`);
      await page.click("#reprocess-close-btn");
      if (!(await formBack(page))) fail("c: the close button did not close the dialog and give the form back");
      const after2 = await formState(page);
      if (after2.settingsExpanded !== "true") fail("f: the open form came back collapsed");
      if (after2.inDialog || after2.mode || after2.pill !== "Default" || after2.diarize !== false) {
        fail(`c: after the close button ${JSON.stringify({ inDialog: after2.inDialog, mode: after2.mode, pill: after2.pill, diarize: after2.diarize })}`);
      }

      // An unfinished run: its own options.
      if (!(await openFor(page, recA, { id: "run-1", status: "paused", options: RUN_OPTIONS }))) fail("run: the dialog did not open");
      const r = await formState(page);
      const wantR = { language: "ru", audio_only: true, transcript: true, diarize: false, speaker_no_manual_stop: false, pill: "Custom" };
      for (const [k, v] of Object.entries(wantR)) {
        if (r[k] !== v) fail(`run: ${k} is ${JSON.stringify(r[k])}, expected ${JSON.stringify(v)}`);
      }
      if (JSON.stringify(r.prompts) !== JSON.stringify(["user:notes"])) fail(`run: prompts ${JSON.stringify(r.prompts)}`);
      await page.keyboard.press("Escape");
      if (!(await formBack(page))) fail("run: Escape did not give the form back");

      // c: "← Library" in the same tab.
      await Promise.all([page.waitForURL(`${stub.baseUrl}/`, { timeout: 5000 }), page.click("#record-back")]);
      const listUp = await page.waitForFunction(
        () => document.getElementById("preset-pill-label")?.textContent.trim() === "Default", null, { timeout: 8000 },
      ).then(() => true, () => false);
      if (!listUp) fail("c: the list page did not apply its preset after ← Library");
      // "← Library" opens the Library view; the form lives on Processing.
      await page.click("#main-tab-tasks").catch(() => fail("c: no Processing tab on the list"));
      await page.waitForFunction(() => document.getElementById("view-tasks")?.hidden === false, null, { timeout: 3000 })
        .catch(() => fail("c: the Processing view did not open"));
      await openTaskSettings(page).catch(() => fail("c: the list's settings cannot be opened"));
      const list = await formState(page);
      if (list.forms !== 1) fail(`d: ${list.forms} #task-form on the list`);
      if (list.hidden || list.mode || list.inDialog) fail(`c: the list's form ${JSON.stringify({ hidden: list.hidden, mode: list.mode, inDialog: list.inDialog })}`);
      if (!list.urlRow) fail("c: the list's URL row is not visible");
      if (!list.tagsRow) fail("c: the list's tags row is not visible");
      if (!list.submit) fail("c: the list's submit button is not visible");
      for (const [k, v] of Object.entries({ language: "", audio_only: false, transcript: true, diarize: false })) {
        if (list[k] !== v) fail(`c: the list's ${k} is ${JSON.stringify(list[k])}, expected ${JSON.stringify(v)}`);
      }
      if (errors.length) fail(`en: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- e: ru and de copy ----
    for (const [locale, title, custom] of [["ru", "Изменить настройки", "Свои настройки"], ["de", "Einstellungen ändern", "Eigene Einstellungen"]]) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_A}`, {
        init: `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}`,
      });
      if (!(await pageUp(page))) fail(`${locale}: the page never came up`);
      if (!(await openFor(page, recA, { id: "run-1", status: "paused", options: RUN_OPTIONS }))) fail(`${locale}: the dialog did not open`);
      const s = await formState(page);
      if (s.title !== title) fail(`${locale}: title ${JSON.stringify(s.title)}, expected ${JSON.stringify(title)}`);
      if (s.pill !== custom) fail(`${locale}: pill ${JSON.stringify(s.pill)}, expected ${JSON.stringify(custom)}`);
      const closeLabel = await page.getAttribute("#reprocess-close-btn", "aria-label");
      if (!closeLabel || closeLabel === "Close") fail(`${locale}: the close button's label is ${JSON.stringify(closeLabel)}`);
      if (errors.length) fail(`${locale}: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- e: every picker opens fully inside the dialog, wide and narrow ----
    for (const viewport of [{ width: 1100, height: 700 }, { width: 375, height: 740 }]) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_A}`, { viewport });
      const at = `${viewport.width}px`;
      if (!(await pageUp(page))) fail(`${at}: the page never came up`);
      if (!(await openFor(page, recA))) fail(`${at}: the dialog did not open`);
      const pickers = [
        ["preset menu", "#preset-pill", "#preset-menu", ".pick-row"],
        ["prompt picker", "#prompt-select .prompt-select-toggle", "#prompt-select .prompt-select-popover", ".prompt-row"],
        ["delivery picker", "#delivery-select .prompt-select-toggle", "#delivery-select .prompt-select-popover", "label, .menu-item"],
      ];
      for (const [label, toggle, pop, rows] of pickers) {
        await page.click(toggle);
        const m = await page.evaluate(([popSel, rowSel]) => {
          const d = document.getElementById("reprocess-dialog");
          const p = document.querySelector(popSel);
          const list = p ? Array.from(p.querySelectorAll(rowSel)) : [];
          const hits = [list[0], list[list.length - 1]].filter(Boolean).map((row) => {
            // A long list scrolls inside the popover, as on the list page.
            row.scrollIntoView({ block: "nearest" });
            const r = row.getBoundingClientRect();
            const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return Boolean(hit && p.contains(hit));
          });
          return {
            open: Boolean(p && !p.hidden && !p.classList.contains("hidden")),
            rows: list.length,
            hits,
            // The dialog itself must not have scrolled to show the popover.
            dialogScrolled: d.scrollTop !== 0,
            doc: document.documentElement.scrollWidth,
          };
        }, [pop, rows]);
        if (!m.open) fail(`${at}: the ${label} did not open`);
        if (m.rows < 2) fail(`${at}: the ${label} has ${m.rows} rows`);
        if (m.hits.includes(false)) fail(`${at}: the ${label}'s first or last row is clipped (${JSON.stringify(m.hits)})`);
        if (m.dialogScrolled) fail(`${at}: the ${label} scrolled the dialog`);
        if (m.doc > viewport.width) fail(`${at}: the ${label} widens the page (${m.doc})`);
        await page.keyboard.press("Escape");
        if (!(await page.evaluate(() => document.getElementById("reprocess-dialog").open))) {
          fail(`${at}: Escape on the ${label} closed the dialog`);
          await openFor(page, recA);
        }
      }
      if (errors.length) fail(`${at}: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- e: 375 px, light and dark ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_A}`, { viewport: { width: 375, height: 740 } });
      if (!(await pageUp(page))) fail("375: the page never came up");
      if (!(await openFor(page, recA))) fail("375: the dialog did not open");
      const backgrounds = [];
      for (const theme of ["light", "dark"]) {
        await page.evaluate((t) => document.documentElement.setAttribute("data-theme", t), theme);
        const m = await page.evaluate(() => {
          const d = document.getElementById("reprocess-dialog");
          const row = d.querySelector(".options-row");
          const box = d.getBoundingClientRect();
          return {
            doc: document.documentElement.scrollWidth,
            dialogScroll: d.scrollWidth,
            dialogClient: d.clientWidth,
            left: box.left,
            right: box.right,
            rowRight: row ? row.getBoundingClientRect().right : null,
            bg: getComputedStyle(d).backgroundColor,
            ink: getComputedStyle(d.querySelector("h2")).color,
          };
        });
        backgrounds.push(m.bg);
        if (m.doc > 375) fail(`375 ${theme}: the page scrolls sideways (${m.doc})`);
        if (m.dialogScroll > m.dialogClient) fail(`375 ${theme}: the dialog scrolls sideways (${m.dialogScroll} > ${m.dialogClient})`);
        if (m.left < 0 || m.right > 375) fail(`375 ${theme}: the dialog sits outside the viewport (${m.left}..${m.right})`);
        if (m.rowRight !== null && m.rowRight > m.right) fail(`375 ${theme}: the options row overflows the dialog (${m.rowRight} > ${m.right})`);
        if (m.bg === m.ink) fail(`375 ${theme}: the title has the dialog's background colour`);
      }
      if (backgrounds[0] === backgrounds[1]) fail(`themes: the dialog's background is ${backgrounds[0]} in both themes`);
      // The prompt picker opens inside the dialog without widening the page.
      await page.click("#prompt-select .prompt-select-toggle");
      const pop = await page.evaluate(() => {
        const p = document.querySelector("#prompt-select .prompt-select-popover");
        const r = p.getBoundingClientRect();
        return { hidden: p.hidden, left: r.left, right: r.right, doc: document.documentElement.scrollWidth };
      });
      if (pop.hidden) fail("375: the prompt picker did not open in the dialog");
      if (pop.left < 0 || pop.right > 375 || pop.doc > 375) fail(`375: the prompt picker overflows (${JSON.stringify(pop)})`);
      if (errors.length) fail(`375: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
