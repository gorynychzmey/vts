// A recording without diarization on the recording page (vts-0ze3, spec:
// "No diarization → no speakers column"):
//
//  1. No side column: #record-side is hidden, the layout is marked
//     .no-side, and the main column takes the full width of the body.
//  2. About becomes a tab (the last one), with the recording's facts; there
//     is no Speakers tab.
//  3. The actions slot (#record-actions, where Share and ⋮ mount) sits in
//     the header's title row.
//  4. The meta line shows no speaker count.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-no-diarization";

const REC_ID = "0d0d0d0d-4444-4222-8333-000000000001";

function blocks() {
  const out = [];
  for (let b = 0; b < 6; b++) {
    out.push({ label: "", sentences: [{ start: b * 2, end: b * 2 + 2, text: `sentence ${b}` }] });
  }
  return out;
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const stub = await startRecordServer({
    api: recordApi([recording(REC_ID)], { [REC_ID]: blocks() }, { [REC_ID]: { diarized: false, speakers: [] } }),
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(30) },
    onRequest: (req, res, { path }) => answerLookup(res, path),
  });
  const browser = await launch();
  try {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`);
    const ready = await page.waitForFunction(
      () => document.querySelectorAll(".cue").length === 6 && document.querySelector('#record-tabs .tab-btn[data-tab="about"]'),
      null, { timeout: 8000 },
    ).then(() => true, () => false);
    if (!ready) fail("the transcript and an About tab never came up");

    // 1. No column; the main column is as wide as the body.
    const geo = await page.evaluate(() => {
      const body = document.getElementById("record-body");
      const side = document.getElementById("record-side");
      const main = document.getElementById("record-main");
      return {
        noSide: body.classList.contains("record-layout") && body.classList.contains("no-side"),
        sideShown: !side.hidden && side.getBoundingClientRect().width > 0,
        mainWidth: Math.round(main.getBoundingClientRect().width),
        bodyWidth: Math.round(body.getBoundingClientRect().width),
      };
    });
    if (!geo.noSide || geo.sideShown || geo.mainWidth !== geo.bodyWidth) {
      fail(`expected no column and a full-width main column, got ${JSON.stringify(geo)}`);
    }

    // 2. The tabs: About last, no Speakers; its panel holds the facts.
    const tabs = await page.evaluate(() => [...document.querySelectorAll("#record-tabs .tab-btn")].map((b) => [b.dataset.tab, b.textContent]));
    if (JSON.stringify(tabs) !== JSON.stringify([["transcript", "Transcript"], ["about", "About"]])) {
      fail(`tabs: expected transcript and About, got ${JSON.stringify(tabs)}`);
    }
    await page.click('#record-tabs .tab-btn[data-tab="about"]').catch(() => {});
    const about = await page.evaluate(() => {
      const panel = document.getElementById("record-panel-about");
      if (!panel || panel.hidden) return null;
      return [...panel.querySelectorAll(".about-row .about-label")].map((el) => el.textContent);
    });
    if (JSON.stringify(about) !== JSON.stringify(["ID", "Created", "Duration", "Language", "Source"])) {
      fail(`the About tab should show the facts, got ${JSON.stringify(about)}`);
    }

    // 3. The actions slot in the title row.
    const slot = await page.evaluate(() => {
      const el = document.getElementById("record-actions");
      return el ? { row: Boolean(el.closest("#record-header .record-title-row")), side: Boolean(el.closest("#record-side")) } : null;
    });
    if (!slot || !slot.row || slot.side) fail(`#record-actions should sit in the header's title row, got ${JSON.stringify(slot)}`);

    // 4. No speaker count.
    const count = await page.evaluate(() => {
      const el = document.querySelector("#record-meta .record-speakers");
      return el && !el.hidden ? el.textContent : null;
    });
    if (count !== null) fail(`no speaker count without diarization, got ${JSON.stringify(count)}`);

    if (errors.length) fail(errors.join("; "));
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
