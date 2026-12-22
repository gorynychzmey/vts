// The prompt and delivery pickers of the reprocess dialog (vts-6ybt): measured
// against the area they can really use (the window: a dialog that scrolls must
// not clip them; below the pill it ends at the dialog's footer, whose "Start
// from" and "Start" an open list never covers, vts-em3p), down when that fits, up when only that does, and scrolling
// inside when neither does. Every row can be reached and nothing is cut off at
// the right, for 2 and 6 destinations, in ru and de, at 1100x450, 1100x600 and
// 1100x800, and at 375x667 and 375x375. A picker follows its pill when the
// dialog scrolls under it.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "picker-placement";

const REC = "0b0b0b0b-9999-4222-8333-000000000001";
const NAMES = ["Nextcloud — team folder “Meetings”", "Outline wiki", "Team share", "Backup", "Inbox", "Archive"];
const STAGES = ["download", "transcription", "diarization", "speaker_matching", "clean_text", "prompts", "delivery"];
const PROMPTS = ["Memo", "Decisions made in the meeting, with the reasons given for each", "Open questions", "Glossary",
  "Follow-up e-mail draft", "Meeting minutes (formal)", "Risks", "Numbers", "Quotes", "Timeline"]
  .map((n, i) => ({ source: "user", id: `p${i}`, name: n, is_system: false, editable: true }));

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const options = {
    language: "en", audio_only: false, transcript: true, diarize: true, speaker_no_manual_stop: true,
    prompts: [{ source: "user", id: "p0" }, { source: "user", id: "p1" }], delivery: [{ deliver_to: "d1" }],
  };
  let targets = [];
  const stub = await startRecordServer({
    api: {
      ...recordApi([recording(REC, { has_media: true, seen_at: "2026-12-12T11:00:00Z", options })], {
        [REC]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "sentence 0" }] }],
      }),
      "/api/prompts": PROMPTS,
      "/api/presets": [],
      "/api/me/default_preset": {},
      "/api/delivery-adapters": { adapters: [{ name: "webdav", label: "WebDAV", fields: [] }], incompatible: {}, variants: [{ value: "summary", label: "delivery.variant.summary" }] },
      "/api/delivery-credentials": [{ id: "c1", name: "nc", adapter: "webdav", config: {} }],
    },
    async onRequest(req, res, { path }) {
      const json = (body) => {
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify(body));
        return true;
      };
      if (path === "/api/delivery-targets") return json(targets);
      if (/\/reprocess\/preview$/.test(path)) {
        return json({ first_changed: null, stages: STAGES.map((stage) => ({ stage, selectable: true })), error: null });
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  // Where the open picker stands: its box, its pill's, and whether every row
  // is under the pointer once scrolled to inside the picker.
  const measure = (page, host) => page.evaluate((h) => {
    const pop = document.querySelector(`${h} .prompt-select-popover`);
    const pill = document.querySelector(`${h} .prompt-select-toggle`);
    const dialog = document.getElementById("reprocess-dialog");
    const scrolled = dialog.scrollTop;
    const box = pop.getBoundingClientRect();
    const at = pill.getBoundingClientRect();
    const cut = [];
    for (const row of pop.querySelectorAll("label, .menu-item")) {
      // Only the picker scrolls: a row out of the window is out of reach.
      const r0 = row.getBoundingClientRect();
      pop.scrollTop += r0.top - pop.getBoundingClientRect().top - 40;
      const r = row.getBoundingClientRect();
      for (const x of [r.left + 6, r.right - 6]) {
        const hit = document.elementFromPoint(x, r.top + r.height / 2);
        if (!hit || !row.contains(hit)) cut.push(`${row.textContent.trim().slice(0, 20)}@${Math.round(x)}`);
      }
    }
    pop.scrollTop = 0;
    return {
      top: box.top, bottom: box.bottom, left: box.left, right: box.right, height: box.height,
      full: pop.scrollHeight + pop.offsetHeight - pop.clientHeight,
      most: parseFloat(getComputedStyle(document.documentElement).fontSize) * 18,
      pillTop: at.top, pillBottom: at.bottom, floor: document.querySelector("#reprocess-dialog .reprocess-footer").getBoundingClientRect().top, up: pop.classList.contains("drop-up"), cut,
      moved: dialog.scrollTop - scrolled, w: document.documentElement.clientWidth, h: window.innerHeight,
    };
  }, host);
  try {
    for (const locale of ["ru", "de"]) {
      for (const count of [2, 6]) {
        targets = NAMES.slice(0, count).map((n, i) => ({ id: `d${i + 1}`, name: n, adapter: "webdav", credential_id: "c1", config: {} }));
        for (const [width, height] of [[1100, 450], [1100, 600], [1100, 800], [375, 667], [375, 375]]) {
          const at = `${locale} ${count} destinations ${width}x${height}`;
          const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC}`, {
            viewport: { width, height }, allowStatus: (p) => p.endsWith("/media"),
            init: `try { localStorage.setItem("vts_locale", "${locale}"); } catch {}`,
          });
          await page.waitForFunction(() => document.getElementById("record-header")?.hidden === false, null, { timeout: 8000 });
          await page.click("#record-actions .record-menu-btn");
          await page.click('#record-actions .btn-menu.open [data-action="reprocess"]');
          await page.waitForFunction(() => document.getElementById("reprocess-dialog").open, null, { timeout: 3000 });
          await page.waitForFunction(() => document.getElementById("reprocess-dialog").dataset.previewing === "false", null, { timeout: 3000 });
          for (const host of ["#delivery-select", "#prompt-select"]) {
            await page.click(`${host} .prompt-select-toggle`);
            const m = await measure(page, host);
            const say = `${at} ${host}`;
            if (m.top < 0 || m.bottom > m.h || m.left < 0 || m.right > m.w) fail(`${say}: outside the window ${JSON.stringify(m)}`);
            if (m.cut.length) fail(`${say}: rows out of reach: ${m.cut.join(", ")}`);
            // It never covers its own pill, and hangs right at it.
            const gap = m.up ? m.pillTop - m.bottom : m.top - m.pillBottom;
            if (gap < 0 || gap > 12) fail(`${say}: ${gap}px between the picker and its pill`);
            const wants = Math.min(m.full, m.most);
            const floor = m.floor >= m.pillBottom ? Math.min(m.floor, m.h) : m.h;
            const below = floor - m.pillBottom;
            const above = m.pillTop;
            const margin = 16;
            // Under 120px on both sides there is no list to speak of, and the
            // footer is given up.
            if (Math.max(below, above) >= 120 && !m.up && m.bottom > floor) fail(`${say}: ${Math.round(m.bottom - floor)}px over the footer`);
            if (below >= wants + margin && m.up) fail(`${say}: opened upwards although it fits below`);
            if (below < wants && above >= wants + margin && !m.up) fail(`${say}: opened downwards although only up fits`);
            if (Math.max(below, above) >= wants + margin && m.height < wants - 1) fail(`${say}: ${m.height}px high although ${wants}px fit`);
            await page.keyboard.press("Escape");
          }
          // Scrolled under an open picker, the dialog takes the pill along.
          if (height === 450) {
            await page.click("#delivery-select .prompt-select-toggle");
            await page.evaluate(() => {
              const d = document.getElementById("reprocess-dialog");
              d.style.maxHeight = "200px";
              d.scrollTop = 40;
            });
            const followed = await page.waitForFunction(() => {
              const pop = document.querySelector("#delivery-select .prompt-select-popover").getBoundingClientRect();
              const pill = document.querySelector("#delivery-select .prompt-select-toggle").getBoundingClientRect();
              const gap = Math.min(Math.abs(pop.top - pill.bottom), Math.abs(pill.top - pop.bottom));
              return document.getElementById("reprocess-dialog").scrollTop > 0 && gap <= 12;
            }, null, { timeout: 3000 }).then(() => true, () => false);
            if (!followed) fail(`${at}: the picker did not follow its pill`);
          }
          if (errors.length) fail(`${at}: ${errors.join("; ")}`);
          await page.close();
        }
      }
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
