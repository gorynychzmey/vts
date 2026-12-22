// A rerun that starts late (vts-6ybt): one more prompt, started from Prompts.
// Everything before is there, so the page must not say otherwise:
//
//  1. The new prompt's tab and the Summary (being written again) say the
//     result is being prepared: the transcript they wait for elsewhere is
//     there. Without a transcript they say, as before, when they appear.
//     In en, ru and de.
//  2. The queued run stands at its first step that is not done, on the page's
//     strip and for the Processing row alike, not at step 1.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-late-rerun";

const REC = "0a0a0a0a-8888-4222-8333-000000000001";
const RUN = "0a0a0a0a-8888-4222-8333-0000000000a1";
const REC_EARLY = "0a0a0a0a-8888-4222-8333-000000000002";
const RUN_EARLY = "0a0a0a0a-8888-4222-8333-0000000000a2";
const PREPARING = {
  en: "This result is being prepared.", ru: "Результат готовится.", de: "Das Ergebnis wird vorbereitet.",
};
const SUMMARY_LATER = {
  en: "The summary appears once the transcript is finished.",
  ru: "Сводка появится, когда транскрипт будет готов.",
  de: "Die Zusammenfassung erscheint, sobald das Transkript fertig ist.",
};
const STEP = { en: "Step 13 of 14: ", ru: "Шаг 13 из 14: ", de: "Schritt 13 von 14: " };
const DONE = ["download", "extract_audio", "trim_initial_silence", "segment_audio", "detect_language", "transcribe_segments",
  "diarize", "merge_transcript", "match_speakers", "prepare_llama_model", "prepare_summary_chunks", "summarize_windows", "pack_window_notes"];

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const options = { transcript: true, diarize: true, prompts: [{ source: "system", id: "summary" }, { source: "user", id: "memo" }] };
  const step = (name, status) => ({ name, status, attempt: 1, started_at: null, finished_at: null, message: null });
  const run = (id, rec, steps) => ({
    id, status: "queued", recording_id: rec, options, steps, stats: {}, created_at: "2026-12-12T10:00:00Z",
    updated_at: "2026-12-12T10:00:00Z", capabilities: {}, source_title: "Talk", source_url: "file://a.wav",
  });
  const late = run(RUN, REC, [
    ...DONE.map((n) => step(n, "completed")), step("summarize_final", "pending"), step("finalize:user:memo", "pending"),
  ]);
  const early = run(RUN_EARLY, REC_EARLY, []);
  const stub = await startRecordServer({
    api: {
      ...recordApi([
        recording(REC, { source_task_id: RUN, state: "processing", has_transcript: true }),
        recording(REC_EARLY, { source_task_id: RUN_EARLY, state: "processing", has_transcript: false }),
      ], { [REC]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }], [REC_EARLY]: [] }),
      [`/api/tasks/${RUN}`]: late, [`/api/recordings/${REC}/runs`]: [late],
      [`/api/tasks/${RUN_EARLY}`]: early, [`/api/recordings/${REC_EARLY}/runs`]: [early],
      "/api/tasks": [late], "/api/tasks/count": { total: 1 }, "/api/tasks/queue-positions": {},
      "/api/prompts": [{ source: "user", id: "memo", name: "Memo", is_system: false, editable: true }],
    },
    media: { [`/api/recordings/${REC}/media`]: silentWav(4), [`/api/recordings/${REC_EARLY}/media`]: silentWav(4) },
    onRequest: (req, res, { path }) => answerLookup(res, path),
  });
  const browser = await launch();
  const open = async (url, locale) => openRecordPage(browser, `${stub.baseUrl}${url}`, {
    allowStatus: (p, s) => s === 404 && p.startsWith("/api/recordings/"),
    init: `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}`,
  });
  const says = async (page, tab, want, label) => {
    await page.click(`#record-tabs .tab-btn[data-tab="${tab}"]`);
    const sel = `.record-panel[data-tab="${tab}"]`;
    const ok = await page.waitForFunction(([s, w]) => document.querySelector(s)?.textContent === w, [sel, want], { timeout: 3000 })
      .then(() => true, () => false);
    if (!ok) fail(`${label} ${tab}: ${JSON.stringify(await page.textContent(sel))}, expected ${JSON.stringify(want)}`);
  };
  try {
    for (const locale of ["en", "ru", "de"]) {
      const { page, errors } = await open(`/r/${REC}`, locale);
      await page.waitForFunction(() => document.getElementById("record-progress")?.hidden === false, null, { timeout: 8000 });
      await says(page, "prompt_user-memo", PREPARING[locale], locale);
      await says(page, "summary", PREPARING[locale], locale);
      const line = await page.textContent("#record-progress .record-progress-step");
      if (!line.startsWith(STEP[locale])) fail(`${locale}: the strip reads ${JSON.stringify(line)}, expected ${JSON.stringify(STEP[locale])}…`);
      if (errors.length) fail(`${locale}: ${errors.join("; ")}`);
      await page.close();

      const first = await open(`/r/${REC_EARLY}`, locale);
      await first.page.waitForFunction(() => document.getElementById("record-progress")?.hidden === false, null, { timeout: 8000 });
      await says(first.page, "summary", SUMMARY_LATER[locale], `${locale} early`);
      await first.page.close();

      const list = await open("/", locale);
      const row = await list.page.waitForFunction((id) => {
        const el = document.querySelector(`#task-list [data-task-id="${id}"]`);
        return el && el._runtime ? rowStepLine(el._runtime) : false;
      }, RUN, { timeout: 8000 }).then((h) => h.jsonValue(), () => null);
      if (row !== line) fail(`${locale}: the Processing row stands at ${JSON.stringify(row)}, the page at ${JSON.stringify(line)}`);
      await list.page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
