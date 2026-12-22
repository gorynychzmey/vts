// "Start from" and "Start" stay reachable with a picker of the reprocess
// dialog open (vts-em3p). The open "Deliver to" list used to lie over them,
// and a press meant for Start ticked a destination instead. The press is made
// where the button is, with the mouse, so whatever lies on top receives it.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, answerLookup } from "../record-media-fixture.mjs";
import { json, readJson } from "../journey-kit.mjs";

export const name = "reprocess-picker-keeps-start";

const REC = "0b0b0b0b-9999-4222-8333-000000000002";
const STAGES = ["download", "transcription", "diarization", "speaker_matching", "clean_text", "prompts", "delivery"];
const OPTIONS = {
  language: "", audio_only: false, transcript: true, diarize: false, speaker_no_manual_stop: false,
  prompts: [], delivery: [{ deliver_to: "d1" }],
};
const TARGETS = ["Notes app", "Team share"].map((n, i) => ({ id: `d${i + 1}`, name: n, adapter: "webdav", adapter_available: true, credential_id: "c1", config: {} }));

async function walk(browser, width, height, fail, locale) {
  const starts = [];
  const stub = await startRecordServer({
    api: {
      ...recordApi([recording(REC, { has_media: true, seen_at: "2026-12-12T11:00:00Z", options: OPTIONS })], {
        [REC]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }],
      }),
      "/api/prompts": [], "/api/presets": [], "/api/me/default_preset": {},
      "/api/delivery-adapters": { adapters: [{ name: "webdav", label: "WebDAV", fields: [] }], incompatible: {}, variants: [] },
      "/api/delivery-credentials": [{ id: "c1", name: "nc", adapter: "webdav", config: {} }],
      "/api/delivery-targets": TARGETS,
    },
    async onRequest(req, res, { path }) {
      if (path.endsWith("/reprocess/preview")) {
        return json(res, { first_changed: "delivery", stages: STAGES.map((stage) => ({ stage, selectable: true })), error: null });
      }
      if (req.method === "POST" && path === `/api/recordings/${REC}/reprocess`) {
        starts.push(await readJson(req));
        return json(res, { id: "run-2" }, 201);
      }
      return answerLookup(res, path);
    },
  });
  try {
    const { page } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC}`, { viewport: { width, height }, allowStatus: () => true, init: `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}` });
    await page.waitForFunction(() => document.getElementById("record-header")?.hidden === false, null, { timeout: 8000 });
    await page.locator("#record-actions .record-menu-btn").click();
    await page.locator('#record-actions .btn-menu.open [data-action="reprocess"]').click();
    const dialog = page.locator("#reprocess-dialog");
    await dialog.locator("#delivery-select .prompt-select-toggle").click();
    await dialog.locator("#delivery-select label.delivery-row").filter({ hasText: "Team share" }).click();
    await page.waitForFunction(() => {
      const d = document.getElementById("reprocess-dialog");
      return d.dataset.previewing === "false" && !document.getElementById("reprocess-start-btn").disabled;
    }, null, { timeout: 4000 });
    for (const id of ["reprocess-stage", "reprocess-start-btn", "reprocess-close-btn"]) {
      const hit = await page.evaluate((target) => {
        const el = document.getElementById(target);
        const r = el.getBoundingClientRect();
        const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        // The close button is pressed anywhere on it, so its corners count too.
        for (const [fx, fy] of target === "reprocess-close-btn" ? [[0.15, 0.2], [0.15, 0.8], [0.5, 0.5]] : []) {
          const corner = document.elementFromPoint(r.left + r.width * fx, r.top + r.height * fy);
          if (el !== corner && !el.contains(corner)) return (corner?.closest("label")?.textContent || corner?.className?.baseVal || corner?.className || "something").trim();
        }
        return el === top || el.contains(top) ? null : (top?.closest("label")?.textContent || top?.id || top?.className || "nothing").trim();
      }, id);
      if (hit) fail(`#${id} is covered by ${JSON.stringify(hit)}`);
    }
    const start = await page.locator("#reprocess-start-btn").boundingBox();
    await page.mouse.click(start.x + start.width / 2, start.y + start.height / 2);
    await waitUntil(() => starts.length > 0, 3000);
    const sent = JSON.stringify(starts[0]?.options?.delivery);
    if (sent !== JSON.stringify([{ deliver_to: "d1" }, { deliver_to: "d2" }])) fail(`pressing Start with the list open sent ${sent}`);
    await page.close();
  } finally {
    stub.close();
  }
}

export async function run() {
  const failures = [];
  const browser = await launch();
  try {
    for (const [width, height, locale] of [[1100, 900, "en"], [1100, 800, "ru"], [1100, 700, "de"], [375, 900, "en"], [375, 667, "de"]]) {
      const fail = (msg) => failures.push(`${locale} ${width}x${height}: ${msg}`);
      await walk(browser, width, height, fail, locale).catch((err) => fail("threw: " + err.message.split("\n")[0]));
    }
  } finally {
    await browser.close();
  }
  return failures;
}
