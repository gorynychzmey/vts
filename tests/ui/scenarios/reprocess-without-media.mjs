// A recording whose media is gone can still be processed from its saved text
// (vts-y1g8): the menu opens the dialog, the stages that need the audio are
// off and a line says why, a change that needs the audio is refused in words,
// and Prompts starts. Without any stage left only the refusal shows. The note
// fits a phone in en, de and ru.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, answerLookup } from "../record-media-fixture.mjs";
import { json, readJson } from "../journey-kit.mjs";

export const name = "reprocess-without-media";

const REC = "0b0b0b0b-9999-4222-8333-000000000003";
const STAGES = ["download", "transcription", "diarization", "speaker_matching", "clean_text", "prompts", "delivery"];
const FROM_TEXT = STAGES.slice(3);
const OPTIONS = {
  language: "en", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
  prompts: [], delivery: [],
};
const NOTE = {
  en: "The media file is gone, so Download, Transcription and Speakers cannot run again. The later stages work from the saved text.",
  de: "Die Mediendatei fehlt, daher können Download, Transkription und Sprecher nicht erneut laufen. Die späteren Schritte arbeiten mit dem gespeicherten Text.",
  ru: "Медиафайл удалён, поэтому этапы «Загрузка», «Транскрипция» и «Спикеры» повторить нельзя. Следующие этапы работают по сохранённому тексту.",
};
const NEEDS_MEDIA = "The media file is gone, so Language, Audio only, Transcript and Speakers cannot be changed. Set them back to start.";
const NO_MEDIA = "The recording's media is gone, so there is nothing to process again.";

async function walk(browser, locale, width, fail) {
  const starts = [];
  let noText = false;
  const stub = await startRecordServer({
    api: {
      ...recordApi([recording(REC, { has_media: false, seen_at: "2026-12-12T11:00:00Z", options: OPTIONS })], {
        [REC]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }],
      }),
      "/api/prompts": [], "/api/presets": [], "/api/me/default_preset": {},
      "/api/delivery-adapters": { adapters: [] }, "/api/delivery-credentials": [], "/api/delivery-targets": [],
    },
    async onRequest(req, res, { path }) {
      if (path.endsWith("/reprocess/preview")) {
        const { options } = await readJson(req);
        const changed = options.language !== "en";
        const on = changed || noText ? [] : FROM_TEXT;
        return json(res, {
          first_changed: changed ? "transcription" : null, media_gone: true, error_code: null,
          stages: STAGES.map((stage) => ({ stage, selectable: on.includes(stage) })),
          error: noText ? "no_media" : changed ? "needs_media" : null,
        });
      }
      if (req.method === "POST" && path === `/api/recordings/${REC}/reprocess`) {
        starts.push(await readJson(req));
        return json(res, { id: "run-2" }, 201);
      }
      return answerLookup(res, path);
    },
  });
  const { page } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC}`, {
    viewport: { width, height: 800 }, allowStatus: () => true,
    init: `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}`,
  });
  try {
    await page.waitForFunction(() => document.getElementById("record-header")?.hidden === false, null, { timeout: 8000 });
    const open = async () => {
      await page.locator("#record-actions .record-menu-btn").click();
      await page.locator('#record-actions .btn-menu.open [data-action="reprocess"]').click();
    };
    const settled = () => page.waitForFunction(
      () => document.getElementById("reprocess-dialog").dataset.previewing === "false", null, { timeout: 4000 });
    const state = () => page.evaluate(() => {
      const line = (id) => {
        const el = document.getElementById(id);
        return el.getClientRects().length ? el.textContent.trim() : "";
      };
      const dialog = document.getElementById("reprocess-dialog");
      return {
        note: line("reprocess-media-gone"), error: line("reprocess-error"),
        on: Array.from(document.getElementById("reprocess-stage").options)
          .filter((o) => o.value && !o.disabled).map((o) => o.value),
        start: !document.getElementById("reprocess-start-btn").disabled,
        overflow: dialog.scrollWidth - dialog.clientWidth,
      };
    });
    const expect = async (what, want) => {
      await settled();
      const { overflow, ...got } = await state();
      if (JSON.stringify(got) !== JSON.stringify(want)) fail(`${what}: ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`);
      if (overflow > 0) fail(`${what}: the dialog scrolls sideways by ${overflow}px`);
    };
    await open();
    await page.waitForFunction(() => document.querySelector('#reprocess-stage option[value="prompts"]')?.disabled === false, null, { timeout: 4000 });
    await expect("opened", { note: NOTE[locale], error: "", on: FROM_TEXT, start: false });
    if (locale !== "en") return;

    const language = page.locator('#reprocess-dialog select[name="language"]');
    await language.selectOption("de");
    await expect("language changed", { note: NOTE.en, error: NEEDS_MEDIA, on: [], start: false });
    await language.selectOption("en");
    await expect("language put back", { note: NOTE.en, error: "", on: FROM_TEXT, start: false });

    await page.locator("#reprocess-close-btn").click();
    noText = true;
    await open();
    await page.waitForFunction(() => !document.getElementById("reprocess-error").hidden, null, { timeout: 4000 });
    await expect("no text either", { note: "", error: NO_MEDIA, on: [], start: false });
    await page.locator("#reprocess-close-btn").click();
    noText = false;

    await open();
    await page.waitForFunction(() => document.querySelector('#reprocess-stage option[value="prompts"]')?.disabled === false, null, { timeout: 4000 });
    await page.locator("#reprocess-stage").selectOption("prompts");
    await page.locator("#reprocess-start-btn").click();
    await waitUntil(() => starts.length > 0, 3000);
    if (starts[0]?.start_stage !== "prompts") fail(`Start sent ${JSON.stringify(starts[0])}`);
  } finally {
    await page.close();
    await stub.close();
  }
}

export async function run() {
  const failures = [];
  const browser = await launch();
  try {
    await Promise.all([["en", 1280], ["en", 375], ["de", 375], ["ru", 375]].map(async ([locale, width]) => {
      try {
        await walk(browser, locale, width, (msg) => failures.push(`${locale} ${width}: ${msg}`));
      } catch (err) {
        failures.push(`${locale} ${width}: ${err.message.split("\n")[0]}`);
      }
    }));
  } finally {
    await browser.close();
  }
  return failures;
}
