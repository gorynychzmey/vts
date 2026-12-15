// Following a citation to the recording page must land on the passage
// (vts-0ze3; ported from player-deeplink and player-deeplink-late-transcript).
//
//  1. ?t=, #t=, ?cue= and #cue= mark the sentence they name, visibly; a
//     page opened without one, or with a malformed ?t=abc, marks nothing;
//     ?cue= wins over a conflicting ?t=.
//  2. ?t= seeks the media there without playing.
//  3. A transcript that arrives a second late still gets the citation,
//     scrolled into view; a second render (after the event stream
//     reconnects, the page re-reads the recording) keeps the mark but does
//     not scroll back to it.
//  4. A search hit starts where its turn starts, which can be in the pause
//     before the turn's first sentence (the previous sentence has ended):
//     ?t= there cites that first sentence, the hit's own, not the one before
//     it; so does a time before the first sentence of the recording. A time
//     inside a sentence still cites that sentence (vts-f7cz).
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-deeplink";

const REC_ID = "0d0d0d0d-2222-4222-8333-000000000001";
const LATE_ID = "0d0d0d0d-2222-4222-8333-000000000002";
const GAP_ID = "0d0d0d0d-2222-4222-8333-000000000003";

// Two turns; each first sentence starts after its turn does, the way inner
// ASR sentences do after a pause.
const GAPPED = [
  { label: "Speaker 1", start: 0, sentences: [
    { start: 0.6, end: 4, text: "sentence 0" }, { start: 4, end: 9.8, text: "sentence 1" },
  ] },
  { label: "Speaker 2", start: 10, sentences: [{ start: 10.4, end: 14, text: "sentence 2" }] },
];

const SHORT = [{
  sentences: [[0, 0], [1, 12.5], [2, 30]].map(([i, s]) => ({ start: s, text: `sentence ${i}` })),
}];

// One sentence per block, 2 s apart: far taller than the transcript box.
const LONG = Array.from({ length: 30 }, (_, i) => ({
  label: `Speaker ${i % 2 + 1}`,
  sentences: [{ start: i * 2, text: `sentence ${i}` }],
}));

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const wav = silentWav(90);
  let lateEntries = 0;
  const stub = await startRecordServer({
    api: recordApi([recording(REC_ID), recording(LATE_ID), recording(GAP_ID)], { [REC_ID]: SHORT, [GAP_ID]: GAPPED }),
    media: {
      [`/api/recordings/${REC_ID}/media`]: wav, [`/api/recordings/${LATE_ID}/media`]: wav,
      [`/api/recordings/${GAP_ID}/media`]: wav,
    },
    onRequest: async (req, res, { path }) => {
      if (path === `/api/recordings/${LATE_ID}/entries`) {
        lateEntries += 1;
        await new Promise((r) => setTimeout(r, 1000));
        res.setHeader("Content-Type", "application/json");
        // The second answer has one more sentence, so the page renders again.
        const blocks = lateEntries === 1 ? LONG : [...LONG, { sentences: [{ start: 60, text: "sentence 30" }] }];
        res.end(JSON.stringify({ blocks }));
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();

  const citedCue = (page) => page.evaluate(() => document.querySelector(".cue.cited")?.getAttribute("data-cue") ?? null);

  async function check(label, query, expectedCue) {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}${query}`);
    const rendered = await page.waitForFunction(() => document.querySelectorAll(".cue").length === 3, null, { timeout: 8000 })
      .then(() => true, () => false);
    if (!rendered) fail(`${label}: the transcript never rendered`);
    if (expectedCue !== null) {
      await page.waitForFunction(() => document.querySelector(".cue.cited"), null, { timeout: 2000 }).catch(() => {});
    } else {
      await page.waitForTimeout(300);
    }
    const cited = await citedCue(page);
    const outline = await page.evaluate(() => {
      const el = document.querySelector(".cue.cited");
      return el ? getComputedStyle(el).outlineWidth : null;
    });
    if (cited !== expectedCue) fail(`${label}: cited=${cited}, expected ${expectedCue}`);
    // A citation nobody can see is not a citation.
    if (expectedCue !== null && (!outline || outline === "0px")) {
      fail(`${label}: the cited cue has no visible outline (${outline})`);
    }
    if (errors.length) fail(`${label}: ${errors.join("; ")}`);
    return page;
  }

  try {
    // ---- 1. addressing ----
    for (const [label, query, expected] of [
      ["?t= lands on the containing cue", "?t=31", "2"],
      ["?t= earlier in the recording", "?t=13", "1"],
      ["#t= fragment form works too", "#t=31", "2"],
      ["?cue= addresses a sentence directly", "?cue=1", "1"],
      ["#cue= fragment form works too", "#cue=1", "1"],
      ["no parameter cites nothing", "", null],
      ["malformed ?t=abc cites nothing", "?t=abc", null],
      ["?cue= wins over a conflicting ?t=", "?cue=0&t=31", "0"],
    ]) {
      const page = await check(label, query, expected);
      await page.close();
    }

    // ---- 4. a hit that starts in the pause before its sentence ----
    for (const [label, query, expected] of [
      ["?t= at a turn's start, before its first sentence", "?t=10", "sentence 2"],
      ["?t= before the recording's first sentence", "?t=0", "sentence 0"],
      ["?t= inside a sentence", "?t=9.5", "sentence 1"],
    ]) {
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${GAP_ID}${query}`);
      await page.waitForFunction(() => document.querySelectorAll(".cue").length === 3, null, { timeout: 8000 })
        .catch(() => fail(`${label}: the transcript never rendered`));
      const cited = await page.waitForFunction(
        (want) => document.querySelector(".cue.cited")?.textContent === want, expected, { timeout: 2000 },
      ).then(() => expected, () => page.evaluate(() => document.querySelector(".cue.cited")?.textContent ?? null));
      if (cited !== expected) fail(`${label}: cited ${JSON.stringify(cited)}, expected ${expected}`);
      if (errors.length) fail(`${label}: ${errors.join("; ")}`);
      await page.close();
    }

    // ---- 2. ?t= seeks without playing ----
    {
      const page = await check("?t=12.5 marks its cue", "?t=12.5", "1");
      await page.waitForFunction(() => {
        const m = document.querySelector("#record-media-slot audio");
        return m && Math.abs(m.currentTime - 12.5) < 0.3;
      }, null, { timeout: 5000 }).catch(() => {});
      const media = await page.evaluate(() => {
        const m = document.querySelector("#record-media-slot audio");
        return m ? { t: m.currentTime, paused: m.paused } : null;
      });
      if (!media || Math.abs(media.t - 12.5) > 0.3) fail(`?t=12.5 should seek the media to 12.5 s, got ${JSON.stringify(media)}`);
      if (media && !media.paused) fail("a deep link must not start playback on its own");
      await page.close();
    }
    {
      // A malformed time leaves the media at the start, not "seeked to 0".
      const page = await check("?t=abc leaves the media alone", "?t=abc", null);
      const seeked = await page.evaluate(() => {
        const m = document.querySelector("#record-media-slot audio");
        return m ? { t: m.currentTime, seeking: m.seeking, paused: m.paused } : null;
      });
      if (!seeked || seeked.t !== 0 || !seeked.paused) fail(`?t=abc: media should stay at 0 and paused, got ${JSON.stringify(seeked)}`);
      await page.close();
    }

    // ---- 3. a transcript that arrives late ----
    for (const [label, query, expected] of [
      ["?t= followed before the transcript arrived", "?t=41", "sentence 20"],
      ["?cue= followed before the transcript arrived", "?cue=25", "sentence 25"],
    ]) {
      lateEntries = 0;
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${LATE_ID}${query}`);
      // Not there before the answer: the citation has to wait for it.
      await waitUntil(() => lateEntries === 1, 5000);
      const early = await page.evaluate(() => document.querySelectorAll(".cue").length);
      if (early !== 0) fail(`${label}: ${early} sentences before the delayed transcript arrived`);
      await page.waitForFunction(() => document.querySelectorAll(".cue").length === 30, null, { timeout: 5000 })
        .catch(() => fail(`${label}: the transcript never arrived`));
      const cited = await page.waitForFunction(
        (want) => document.querySelector(".cue.cited")?.textContent === want, expected, { timeout: 2000 },
      ).then(() => expected, () => page.evaluate(() => document.querySelector(".cue.cited")?.textContent ?? null));
      if (cited !== expected) fail(`${label}: cited ${JSON.stringify(cited)}, expected ${expected}`);
      const inView = () => page.evaluate(() => {
        const box = document.querySelector(".transcript")?.getBoundingClientRect();
        const el = document.querySelector(".cue.cited")?.getBoundingClientRect();
        return !!box && !!el && el.top >= box.top - 1 && el.bottom <= box.bottom + 1;
      });
      const placed = await page.waitForFunction(() => {
        const box = document.querySelector(".transcript")?.getBoundingClientRect();
        const el = document.querySelector(".cue.cited")?.getBoundingClientRect();
        return !!box && !!el && el.top >= box.top - 1 && el.bottom <= box.bottom + 1;
      }, null, { timeout: 3000 }).then(() => true, () => false);
      if (!placed) fail(`${label}: the cited sentence was not scrolled into view`);

      // The reader scrolls back to the top; a second render must not yank
      // them back to the citation, only keep its mark.
      await page.waitForTimeout(300); // let the smooth scroll finish
      await page.evaluate(() => {
        document.querySelector(".transcript").scrollTop = 0;
        window.__firstRender = document.querySelector(".cue");
      });
      if (await inView()) fail(`${label}: the cited sentence is in view at the top; the re-scroll check would prove nothing`);
      stub.dropEvents();
      const rerendered = await page.waitForFunction(() => {
        const first = document.querySelector(".cue");
        return first && first !== window.__firstRender;
      }, null, { timeout: 8000 }).then(() => true, () => false);
      if (!rerendered) {
        fail(`${label}: the transcript was not rendered again after the event stream reconnected (entries asked ${lateEntries}x)`);
      } else {
        await page.waitForTimeout(400);
        const after = await page.evaluate(() => ({
          top: document.querySelector(".transcript").scrollTop,
          cited: document.querySelector(".cue.cited")?.textContent ?? null,
        }));
        if (after.top !== 0) fail(`${label}: a second render scrolled the transcript to ${after.top}`);
        if (after.cited !== expected) fail(`${label}: after a second render cited ${JSON.stringify(after.cited)}, expected ${expected}`);
      }
      if (errors.length) fail(`${label}: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
