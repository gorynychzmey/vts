// A second render of the recording page's transcript must give every
// sentence the number it had on the first (vts-0ze3; ported from
// player-rebuild-numbering). `data-cue` is what a ?cue= link addresses, so a
// renderer that skipped a sentence on one render and not on the next would
// send the link to another sentence. Each block below carries a sentence the
// renderer has to skip.
//
// The second render comes from the page's own re-read: after the event
// stream drops and reconnects, the page reads the recording and its
// transcript again. The second answer adds one sentence, so the re-render is
// observable.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-rebuild-numbering";

const REC_ID = "0d0d0d0d-3333-4222-8333-000000000001";

const BLOCKS = [
  { label: "A", sentences: [
    { start: 0, text: "alpha" },
    { start: 1, text: "   " },
    { start: 2, text: "bravo" },
  ] },
  { label: "B", sentences: [
    { start: null, text: "no start" },
    { start: 4, text: "charlie" },
  ] },
  { label: "C", sentences: [{ start: 6, text: "" }] },
  { label: "D", sentences: [{ start: 8, text: "delta" }] },
];

export async function run() {
  const failures = [];
  let entriesCalls = 0;
  const stub = await startRecordServer({
    api: recordApi([recording(REC_ID)]),
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(20) },
    onRequest: (req, res, { path }) => {
      if (path === `/api/recordings/${REC_ID}/entries`) {
        entriesCalls += 1;
        const blocks = entriesCalls === 1
          ? BLOCKS
          : [...BLOCKS, { label: "E", sentences: [{ start: 10, text: "echo" }] }];
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify({ blocks }));
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  const numbering = (page) => page.evaluate(() =>
    Object.fromEntries(Array.from(document.querySelectorAll(".cue"))
      .map((c) => [c.textContent, c.getAttribute("data-cue")])));
  try {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`);
    await page.waitForFunction(() => document.querySelectorAll(".cue").length === 4, null, { timeout: 8000 })
      .catch(() => failures.push("the transcript never rendered"));
    const first = await numbering(page);
    const expected = { alpha: "0", bravo: "1", charlie: "2", delta: "3" };
    if (JSON.stringify(first) !== JSON.stringify(expected)) {
      failures.push(`first render: ${JSON.stringify(first)}, expected ${JSON.stringify(expected)}`);
    }

    stub.dropEvents();
    await page.waitForFunction(() => Array.from(document.querySelectorAll(".cue")).some((c) => c.textContent === "echo"),
      null, { timeout: 8000 }).catch(() => failures.push(`the page never rendered again (entries asked ${entriesCalls}x)`));
    const rebuilt = await numbering(page);
    const expectedRebuilt = { ...expected, echo: "4" };
    if (JSON.stringify(rebuilt) !== JSON.stringify(expectedRebuilt)) {
      failures.push(`after the second render: ${JSON.stringify(rebuilt)}, expected ${JSON.stringify(expectedRebuilt)}`);
    }
    // Re-rendered sentences are wired: a click seeks, the highlight follows.
    if (rebuilt.echo) {
      await page.locator(".cue", { hasText: /^echo$/ }).click({ timeout: 3000 });
      await page.waitForFunction(() => document.querySelector(".cue.active")?.textContent === "echo", null, { timeout: 3000 })
        .catch(() => {});
      const after = await page.evaluate(() => {
        const m = document.querySelector("#record-media-slot audio");
        if (m && !m.paused) m.pause();
        return { t: m ? m.currentTime : null, active: document.querySelector(".cue.active")?.textContent ?? null };
      });
      if (after.t === null || Math.abs(after.t - 10) > 0.5 || after.active !== "echo") {
        failures.push(`a re-rendered sentence should seek to 10 s and be highlighted, got ${JSON.stringify(after)}`);
      }
    }
    if (errors.length) failures.push(errors.join("; "));
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
