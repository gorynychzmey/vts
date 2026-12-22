// The voice resolution dialog reached from the recording page (vts-6ybt).
// The task card's speakers panel is gone with the cards; its checks run here,
// against the dialog that replaces it (ported from speaker-noise-exclusive,
// speaker-panel-creates-person, speaker-panel-live-sse and
// resolve-completed-capability).
//
//  1. "Edit voices…" on a finished run opens the dialog without "Save &
//     continue" (nothing is paused) and with Save.
//  2. Noise and a person are exclusive both ways: picking a person for a
//     noisy voice clears its noise box and dimming; marking a bound voice as
//     noise drops the binding.
//  3. A voice nobody has met can be named: "new person" plus a name sends
//     ONE save with bind_new, the name and the clip (add_fragment true).
//  4. A similarity chip binds by hand and stores the clip (bind_existing,
//     add_fragment true). The save does not continue the run, and the page
//     raises no error after it.
//  4b. Confirming an AUTO match adds no voice sample (the matcher already
//     knows the voice; a sample per confirmation piled them up): an
//     untouched auto voice saves accept_auto with add_fragment false and its
//     box unticked; an auto voice rebound to someone else is an explicit
//     bind and keeps the clip (bind_existing, add_fragment true).
//  4c. The run's summary exists: saving asks first that the changes reach the
//     summary only when it is restarted (the confirm read the task list,
//     which the page does not have, and never fired).
//  4d. Saving the dialog untouched asks nothing about the summary: there
//      are no changes for it to miss.
//  5. Live: a page open while the run diarizes shows the "Resolve voices (N)"
//     button once a task_status awaiting_input event arrives, and the button
//     opens the dialog with the run's voices and "Save & continue".
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, answerLookup, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-edit-voices";

const DONE = "0b0b0b0b-7777-4222-8333-000000000001";
const LIVE = "0b0b0b0b-7777-4222-8333-000000000002";
const DONE_T = "0b0b0b0b-7777-4222-8333-0000000000a1";
const LIVE_T = "0b0b0b0b-7777-4222-8333-0000000000a2";
const ANNA = "11111111-2222-3333-4444-555555555555";
const BORIS = "66666666-7777-8888-9999-000000000000";
const NEW_NAME = "Николай Дюдяев";

const MATCHES = {
  // Nobody known: named as a new person.
  SPEAKER_00: { outcome: "miss", candidates: [], share: 0.5, seconds: 300, display_label: "Voice 1" },
  // Near Anna: bound by her chip.
  SPEAKER_01: {
    outcome: "grey", share: 0.3, seconds: 200, display_label: "Voice 2",
    candidates: [{ speaker_id: ANNA, name: "Anna", distance: 0.3 }],
  },
  // Flagged as noise, then given to Boris.
  SPEAKER_02: {
    outcome: "grey", noise: true, share: 0.15, seconds: 90, display_label: "Voice 3",
    candidates: [{ speaker_id: BORIS, name: "Boris", distance: 0.35 }],
  },
  // Auto-bound to Anna, then marked as noise.
  SPEAKER_03: {
    outcome: "auto", speaker_id: ANNA, distance: 0.1, share: 0.05, seconds: 30, display_label: "Voice 4",
    candidates: [{ speaker_id: ANNA, name: "Anna", distance: 0.1 }],
  },
  // Auto-bound to Boris and left as it is.
  SPEAKER_04: {
    outcome: "auto", speaker_id: BORIS, distance: 0.12, share: 0.04, seconds: 25, display_label: "Voice 5",
    candidates: [{ speaker_id: BORIS, name: "Boris", distance: 0.12 }],
  },
  // Auto-bound to Anna, then given to Boris by hand.
  SPEAKER_05: {
    outcome: "auto", speaker_id: ANNA, distance: 0.15, share: 0.03, seconds: 20, display_label: "Voice 6",
    candidates: [{ speaker_id: ANNA, name: "Anna", distance: 0.15 }],
  },
};

function blocks() {
  return [{ label: "Voice 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }];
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

function json(res, body) {
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const posts = [];

  const doneTask = {
    id: DONE_T, status: "completed", options: {}, steps: [], created_at: "2026-12-12T10:00:00Z", stats: {},
    summary_path: "/a/outputs/summary.md",
    capabilities: { can_resolve_speakers: true },
  };
  let liveTask = {
    id: LIVE_T, status: "running", options: {}, steps: [], created_at: "2026-12-12T10:00:00Z", stats: {},
    capabilities: { can_resolve_speakers: false },
  };
  let liveMatches = {};
  let liveSpeakers = { diarized: false, speakers: [] };

  const api = recordApi(
    [
      recording(DONE, { source_task_id: DONE_T, has_media: false, seen_at: "2026-12-12T11:00:00Z" }),
      recording(LIVE, { source_task_id: LIVE_T, has_media: false, state: "processing" }),
    ],
    { [DONE]: blocks(), [LIVE]: blocks() },
  );
  api["/api/status-config"] = { status_flags: statusFlags() };
  api["/api/speakers"] = [
    { id: ANNA, name: "Anna", sample_count: 2 },
    { id: BORIS, name: "Boris", sample_count: 1 },
  ];
  api[`/api/tasks/${DONE_T}`] = doneTask;
  api[`/api/recordings/${DONE}/runs`] = [doneTask];
  api[`/api/tasks/${DONE_T}/speaker-matches`] = MATCHES;

  const stub = await startRecordServer({
    api,
    async onRequest(req, res, { path }) {
      if (req.method === "POST" && path === `/api/tasks/${DONE_T}/speakers`) {
        posts.push(await readBody(req));
        json(res, { results: {} });
        return true;
      }
      if (req.method !== "GET") return false;
      if (path === `/api/tasks/${LIVE_T}`) { json(res, liveTask); return true; }
      if (path === `/api/recordings/${LIVE}/runs`) { json(res, [liveTask]); return true; }
      if (path === `/api/tasks/${LIVE_T}/speaker-matches`) { json(res, liveMatches); return true; }
      if (path === `/api/recordings/${LIVE}/speakers`) { json(res, liveSpeakers); return true; }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();

  const rowOf = (label) => `#voice-list [data-speaker-label="${label}"]`;
  const rowState = (page, label) => page.evaluate((sel) => {
    const li = document.querySelector(sel);
    if (!li) return null;
    return {
      select: li.querySelector(".voice-select")?.value ?? null,
      noise: li.querySelector(".voice-row-noise-toggle input")?.checked ?? null,
      dimmed: li.classList.contains("voice-row-noise"),
    };
  }, rowOf(label));

  try {
    // ---- 1-4: a finished run ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${DONE}`);
      const asked = [];
      page.on("dialog", (d) => { asked.push(d.message()); void d.accept(); });
      const up = await page.waitForFunction(
        () => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"), null, { timeout: 8000 },
      ).then(() => true, () => false);
      if (!up) fail("finished: the page never came up");
      const menuOpen = up && await page.click("#record-actions .record-menu-btn", { timeout: 2000 }).then(() => true, () => false);
      const entry = menuOpen && await page.click('#record-actions .btn-menu.open [data-action="edit_voices"]', { timeout: 2000 })
        .then(() => true, () => false);
      if (!entry) fail("finished: no Edit voices… entry in the ⋮ menu");
      const open = entry && await page.waitForFunction(
        () => document.getElementById("voice-resolution-dialog")?.open && document.querySelectorAll("#voice-list .voice-row").length === 6,
        null, { timeout: 3000 },
      ).then(() => true, () => false);
      if (entry && !open) fail("finished: Edit voices… did not open the dialog with the run's six voices");
      if (open) {
        // 1
        if (await page.isVisible("#voice-save-continue")) fail('finished: "Save & continue" shows although nothing is paused');
        if (!(await page.isVisible("#voice-save"))) fail('finished: "Save" is not shown');

        // 2: a noisy voice given to a person stops being noise.
        const before = await rowState(page, "SPEAKER_02");
        if (!before || before.noise !== true) fail(`noise: the fixture's noisy voice shows ${JSON.stringify(before)}`);
        await page.selectOption(`${rowOf("SPEAKER_02")} .voice-select`, BORIS);
        const after = await rowState(page, "SPEAKER_02");
        if (after?.select !== BORIS) fail(`noise: picking Boris did not take, ${JSON.stringify(after)}`);
        if (after?.noise !== false) fail("noise: picking a person must clear the noise box");
        if (after?.dimmed !== false) fail("noise: a voice bound to a person must stop being dimmed");
        // ... and a bound voice marked as noise loses its person.
        await page.check(`${rowOf("SPEAKER_03")} .voice-row-noise-toggle input`);
        const noised = await rowState(page, "SPEAKER_03");
        if (noised?.select === ANNA) fail("noise: marking a bound voice as noise kept the person");

        // 3: a new person.
        await page.fill(`${rowOf("SPEAKER_00")} .voice-new-name`, NEW_NAME).catch(() => fail("new person: no name field on the unknown voice"));

        // 4: Anna's chip.
        await page.click(`${rowOf("SPEAKER_01")} .speaker-chip`, { timeout: 2000 }).catch(() => fail("chip: no similarity chip on the grey voice"));
        if ((await rowState(page, "SPEAKER_01"))?.select !== ANNA) fail("chip: Anna's chip did not bind the voice");

        // 4b
        const box = (label) => page.$eval(`${rowOf(label)} .voice-add-fragment input`, (el) => el.checked);
        if (await box("SPEAKER_04")) fail("auto: the add-fragment box is ticked on an untouched auto match");
        await page.selectOption(`${rowOf("SPEAKER_05")} .voice-select`, BORIS);
        if (!(await box("SPEAKER_05"))) fail("auto: rebinding an auto match to another person left the add-fragment box unticked");

        await page.click("#voice-save");
        await waitUntil(() => posts.length > 0, 3000);
        if (posts.length !== 1) fail(`save: expected one POST /speakers, got ${posts.length}`);
        else {
          const by = Object.fromEntries((posts[0].resolutions || []).map((r) => [r.speaker_label, r]));
          const created = by.SPEAKER_00;
          if (created?.action !== "bind_new" || created.new_name !== NEW_NAME || created.add_fragment !== true) {
            fail(`new person: expected bind_new "${NEW_NAME}" with its clip, got ${JSON.stringify(created)}`);
          }
          const chip = by.SPEAKER_01;
          if (chip?.action !== "bind_existing" || chip.speaker_id !== ANNA || chip.add_fragment !== true || chip.is_noise !== false) {
            fail(`chip: expected bind_existing Anna with its clip, got ${JSON.stringify(chip)}`);
          }
          const boris = by.SPEAKER_02;
          if (boris?.speaker_id !== BORIS || boris.is_noise !== false) fail(`noise: Boris's voice saved as ${JSON.stringify(boris)}`);
          const noise = by.SPEAKER_03;
          if (noise?.is_noise !== true || noise.action !== "leave_anonymous" || noise.speaker_id) {
            fail(`noise: a voice marked noise must drop its person, saved as ${JSON.stringify(noise)}`);
          }
          const kept = by.SPEAKER_04;
          if (kept?.action !== "accept_auto" || kept.speaker_id !== BORIS || kept.add_fragment !== false) {
            fail(`auto: confirming an auto match must not add a sample, got ${JSON.stringify(kept)}`);
          }
          const rebound = by.SPEAKER_05;
          if (rebound?.action !== "bind_existing" || rebound.speaker_id !== BORIS || rebound.add_fragment !== true) {
            fail(`auto: an auto match rebound by hand keeps its clip, got ${JSON.stringify(rebound)}`);
          }
          const summaryConfirm = "Your changes will only reach a new summary; the current one was made from the old list. "
            + "To get it, choose \u201cProcess again\u2026\u201d in the menu and start from \u201cPrompts\u201d. Continue?";
          if (JSON.stringify(asked) !== JSON.stringify([summaryConfirm])) {
            fail(`summary: saving voices of a run with a summary asked ${JSON.stringify(asked)}, expected the summary confirm once`);
          }
          if (posts[0].continue_task !== false) fail("save: Save on a finished run must not continue it");
        }
        const closed = await page.waitForFunction(() => !document.getElementById("voice-resolution-dialog").open, null, { timeout: 3000 })
          .then(() => true, () => false);
        if (!closed) fail("save: the dialog stayed open after a successful save");
      }
      if (errors.length) fail(`finished: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 4d: an untouched Save asks nothing about the summary ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${DONE}`);
      const asked = [];
      page.on("dialog", (d) => { asked.push(d.message()); void d.accept(); });
      await page.waitForFunction(
        () => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"), null, { timeout: 8000 },
      ).catch(() => fail("untouched: the page never came up"));
      await page.click("#record-actions .record-menu-btn", { timeout: 2000 }).catch(() => {});
      await page.click('#record-actions .btn-menu.open [data-action="edit_voices"]', { timeout: 2000 })
        .catch(() => fail("untouched: no Edit voices… entry"));
      const open = await page.waitForFunction(
        () => document.getElementById("voice-resolution-dialog")?.open && document.querySelectorAll("#voice-list .voice-row").length === 6,
        null, { timeout: 3000 },
      ).then(() => true, () => false);
      if (!open) fail("untouched: the dialog did not open");
      const before = posts.length;
      if (open) {
        await page.click("#voice-save");
        await waitUntil(() => posts.length > before, 3000);
        if (JSON.stringify(asked) !== "[]") fail(`untouched: a Save with no edits asked ${JSON.stringify(asked)}, expected nothing`);
      }
      if (errors.length) fail(`untouched: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 5: live ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${LIVE}`);
      const up = await page.waitForFunction(
        () => document.getElementById("record-panel-transcript")?.textContent.includes("sentence 0"), null, { timeout: 8000 },
      ).then(() => true, () => false);
      if (!up) fail("live: the page never came up");
      if (!(await waitUntil(() => stub.eventConnections() > 0, 5000))) fail("live: no event stream");
      if (!(await page.isHidden("#record-resolve-voices"))) fail("live: Resolve voices shows while the run still diarizes");
      // Diarization ends and the run pauses for voice labels.
      liveMatches = {
        SPEAKER_00: { outcome: "miss", candidates: [], share: 0.6, display_label: "Voice 1" },
        SPEAKER_01: { outcome: "grey", candidates: [{ speaker_id: ANNA, name: "Anna", distance: 0.3 }], share: 0.4, display_label: "Voice 2" },
      };
      liveSpeakers = {
        diarized: true,
        speakers: [
          { label: "SPEAKER_00", display_label: "Voice 1", name: null, share: 0.6, is_noise: false, order: 0 },
          { label: "SPEAKER_01", display_label: "Voice 2", name: null, share: 0.4, is_noise: false, order: 1 },
        ],
      };
      liveTask = { ...liveTask, status: "awaiting_input", awaiting_step: "match_speakers", capabilities: { can_resolve_speakers: true } };
      stub.push("task_status", { task_id: LIVE_T, data: { status: "awaiting_input", awaiting_step: "match_speakers" } });
      const label = await page.waitForFunction(() => {
        const btn = document.getElementById("record-resolve-voices");
        return btn && !btn.hidden ? btn.textContent.trim() : false;
      }, null, { timeout: 4000 }).then((h) => h.jsonValue(), () => null);
      if (label !== "Resolve voices (2)") fail(`live: after awaiting_input the button reads ${JSON.stringify(label)}`);
      if (label) {
        await page.click("#record-resolve-voices");
        const rows = await page.waitForFunction(() => {
          const d = document.getElementById("voice-resolution-dialog");
          const n = document.querySelectorAll("#voice-list .voice-row").length;
          return d?.open && n ? n : false;
        }, null, { timeout: 3000 }).then((h) => h.jsonValue(), () => 0);
        if (rows !== 2) fail(`live: the dialog shows ${rows} voices, expected 2`);
        if (!(await page.isVisible("#voice-save-continue"))) fail('live: a paused run offers no "Save & continue"');
      }
      if (errors.length) fail(`live: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
