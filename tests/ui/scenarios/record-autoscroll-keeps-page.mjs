// Autoscroll moves the transcript, not the page (vts-s7ah).
//
// The transcript scrolls in its own box. Following playback must scroll only
// that box: a reader looking at the video or the header above it must not
// have the window dragged down to every new sentence (and a scroll of the
// page does not switch autoscroll off, so it would never stop).
//
//  1. On a page taller than the window (a 16:9 video above a 70vh transcript
//     is), with the window at the top: playback that moves the active
//     sentence far down the transcript scrolls the transcript so the
//     sentence is in its box, and leaves window.scrollY at 0.
//  2. The same with the page scrolled part-way: the window stays where the
//     reader left it.
//  3. A citation is different: following a link (?t=) to a sentence far
//     down must land on it, so the cited sentence ends up inside the window
//     as well as inside the transcript box (deeplink.js: "a citation is
//     only a citation if following it lands on the passage").
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-autoscroll-keeps-page";

const REC_ID = "0d0d0d0d-2222-4222-8333-000000000001";

// 40 blocks x 2 sentences, one sentence every 2 s.
function blocks() {
  const out = [];
  for (let b = 0; b < 40; b++) {
    const sentences = [];
    for (let s = 0; s < 2; s++) {
      const n = b * 2 + s;
      sentences.push({ start: n * 2, end: n * 2 + 2, text: `sentence ${n}` });
    }
    out.push({ label: `Speaker ${b % 2 + 1}`, sentences });
  }
  return out;
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const stub = await startRecordServer({
    api: recordApi([recording(REC_ID, { duration_sec: 180 })], { [REC_ID]: blocks() }),
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(180) },
    onRequest: (req, res, { path }) => answerLookup(res, path),
  });
  const browser = await launch();
  try {
    for (const [label, startY] of [["window at the top", 0], ["window scrolled part-way", 150]]) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`, { viewport: { width: 1100, height: 700 } });
      const ready = await page.waitForFunction(() => {
        const m = document.querySelector("#record-media-slot audio");
        return m && m.readyState >= 1 && document.querySelectorAll(".cue").length === 80;
      }, null, { timeout: 8000 }).then(() => true, () => false);
      if (!ready) {
        fail(`${label}: the audio and the 80 sentences never came up`);
        await page.close();
        continue;
      }
      // Stand in for the 16:9 video a real recording shows above the
      // transcript: content above it makes the page taller than the window.
      await page.evaluate(() => {
        const filler = document.createElement("div");
        filler.style.height = "600px";
        filler.className = "test-filler";
        const slot = document.getElementById("record-media-slot");
        slot.parentElement.insertBefore(filler, slot);
      });
      await page.evaluate((y) => window.scrollTo(0, y), startY);
      await page.waitForTimeout(200);
      const before = await page.evaluate(() => ({
        y: window.scrollY,
        tall: document.documentElement.scrollHeight > window.innerHeight + 300,
      }));
      if (!before.tall) fail(`${label}: the page is not taller than the window; the check proves nothing`);
      // Playback reaches a sentence far below the transcript box's view.
      await page.evaluate(() => {
        const m = document.querySelector("#record-media-slot audio");
        m.currentTime = 120;
        m.dispatchEvent(new Event("timeupdate"));
      });
      await page.waitForFunction(() => document.querySelector(".cue.active")?.getAttribute("data-cue") === "60",
        null, { timeout: 3000 }).catch(() => fail(`${label}: sentence 60 never became active`));
      await page.waitForTimeout(1200); // the smooth scroll runs its course
      const after = await page.evaluate(() => {
        const box = document.querySelector(".transcript").getBoundingClientRect();
        const cue = document.querySelector('.cue[data-cue="60"]').getBoundingClientRect();
        return {
          y: window.scrollY,
          listScrolled: document.querySelector(".transcript").scrollTop > 0,
          cueInBox: cue.top >= box.top - 1 && cue.bottom <= box.bottom + 1,
        };
      });
      const want = { y: before.y, listScrolled: true, cueInBox: true };
      if (JSON.stringify(after) !== JSON.stringify(want)) {
        fail(`${label}: expected ${JSON.stringify(want)} after autoscroll, got ${JSON.stringify(after)}`);
      }
      if (errors.length) fail(`${label}: ${errors.join("; ")}`);
      await page.close();
    }
    // ---- 3. a citation reveals its sentence in the window ----
    {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}?t=120`, {
        viewport: { width: 1100, height: 700 },
        // The tall content above the transcript is there before the link is
        // followed, as a real video is.
        init: () => document.addEventListener("DOMContentLoaded", () => {
          const filler = document.createElement("div");
          filler.style.height = "600px";
          const slot = document.getElementById("record-media-slot");
          slot.parentElement.insertBefore(filler, slot);
        }),
      });
      const cited = await page.waitForFunction(() => document.querySelector(".cue.cited")?.getAttribute("data-cue") === "60",
        null, { timeout: 8000 }).then(() => true, () => false);
      if (!cited) fail("citation: sentence 60 was never marked cited");
      await page.waitForTimeout(1200); // the smooth scroll runs its course
      const where = await page.evaluate(() => {
        const box = document.querySelector(".transcript").getBoundingClientRect();
        const cue = document.querySelector(".cue.cited").getBoundingClientRect();
        return {
          inBox: cue.top >= box.top - 1 && cue.bottom <= box.bottom + 1,
          inWindow: cue.top >= 0 && cue.bottom <= window.innerHeight,
        };
      });
      if (JSON.stringify(where) !== JSON.stringify({ inBox: true, inWindow: true })) {
        fail(`citation: expected the cited sentence inside the transcript box and the window, got ${JSON.stringify(where)}`);
      }
      if (errors.length) fail(`citation: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
