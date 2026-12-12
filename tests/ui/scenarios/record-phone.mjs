// The recording page on a phone (vts-0ze3, spec: "Phone: the column's parts
// become tabs, the player becomes a sticky mini-player"), at 375x740:
//
//  1. No side column; Speakers and About are tabs after the result tabs,
//     and their panels hold the list (four rows) and the facts.
//  2. The actions slot (#record-actions) sits in the header's title row.
//  3. Nothing scrolls sideways: a long title, a long speaker name and a long
//     source URL still fit in 375px, on every tab.
//  4. The player sticks at the top once its place scrolls away.
//  5. Widening the window to a desktop brings the column back and drops the
//     two tabs (and narrowing it again brings them back).
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import {
  silentWav, recording, recordApi, answerLookup, fourSpeakers, fourSpeakerBlocks,
} from "../record-media-fixture.mjs";

export const name = "record-phone";

const REC_ID = "0d0d0d0d-5555-4222-8333-000000000001";
const LONG_TITLE = "Quarterly-planning-meeting-with-the-whole-infrastructure-team-and-guests";
const LONG_SOURCE = "https://example.org/a/very/long/path/that/keeps/going/and/going/without/any/break/recording.wav";

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const stub = await startRecordServer({
    api: recordApi(
      [recording(REC_ID, { title: LONG_TITLE, title_is_custom: true, source_url: LONG_SOURCE, has_summary: true })],
      { [REC_ID]: fourSpeakerBlocks() },
      { [REC_ID]: fourSpeakers() },
    ),
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(130) },
    onRequest: (req, res, { path }) => {
      if (path === `/api/recordings/${REC_ID}/text/summary`) {
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify("A summary."));
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  try {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`, { viewport: { width: 375, height: 740 } });
    const ready = await page.waitForFunction(
      () => document.querySelectorAll(".cue").length === 60 && document.querySelector('#record-tabs .tab-btn[data-tab="speakers"]'),
      null, { timeout: 8000 },
    ).then(() => true, () => false);
    if (!ready) fail("the transcript and a Speakers tab never came up");

    const tabNames = () => page.evaluate(() => [...document.querySelectorAll("#record-tabs .tab-btn")].map((b) => b.dataset.tab));
    const scrollWidth = () => page.evaluate(() => document.documentElement.scrollWidth);

    // 1. The tabs, and what their panels hold.
    const tabs = await tabNames();
    if (JSON.stringify(tabs) !== JSON.stringify(["transcript", "summary", "speakers", "about"])) {
      fail(`tabs: expected transcript, summary, speakers, about, got ${JSON.stringify(tabs)}`);
    }
    const sideShown = await page.evaluate(() => {
      const side = document.getElementById("record-side");
      return !side.hidden && side.getBoundingClientRect().height > 0;
    });
    if (sideShown) fail("a phone shows no side column");
    let width = await scrollWidth();
    if (width > 375) fail(`transcript tab: scrollWidth ${width} > 375`);

    await page.click('#record-tabs .tab-btn[data-tab="speakers"]').catch(() => {});
    const rows = await page.evaluate(() => {
      const panel = document.getElementById("record-panel-speakers");
      return panel && !panel.hidden ? panel.querySelectorAll(".record-speaker-row").length : null;
    });
    if (rows !== 4) fail(`the Speakers tab should list 4 speakers, got ${rows}`);
    width = await scrollWidth();
    if (width > 375) fail(`speakers tab: scrollWidth ${width} > 375`);

    await page.click('#record-tabs .tab-btn[data-tab="about"]').catch(() => {});
    const href = await page.evaluate(() => {
      const panel = document.getElementById("record-panel-about");
      return panel && !panel.hidden ? panel.querySelector("a.record-about-link")?.getAttribute("href") : null;
    });
    if (href !== LONG_SOURCE) fail(`the About tab should link the source, got ${JSON.stringify(href)}`);
    width = await scrollWidth();
    if (width > 375) fail(`about tab: scrollWidth ${width} > 375`);

    // 2. The actions slot in the title row.
    const inRow = await page.evaluate(() => Boolean(document.getElementById("record-actions")?.closest("#record-header .record-title-row")));
    if (!inRow) fail("#record-actions should sit in the header's title row on a phone");

    // 4. The sticky mini-player, from the transcript tab.
    await page.click('#record-tabs .tab-btn[data-tab="transcript"]').catch(() => {});
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await page.waitForFunction(() => document.querySelector(".record-media").classList.contains("is-mini"), null, { timeout: 2000 }).catch(() => {});
    const bar = await page.evaluate(() => {
      const box = document.querySelector(".record-media");
      const r = box.getBoundingClientRect();
      return { scrolled: window.scrollY > 0, mini: box.classList.contains("is-mini"), position: getComputedStyle(box).position, top: Math.round(r.top) };
    });
    if (!bar.scrolled || !bar.mini || bar.position !== "fixed" || bar.top !== 0) {
      fail(`after scrolling the player should stick at the top, got ${JSON.stringify(bar)}`);
    }
    width = await scrollWidth();
    if (width > 375) fail(`scrolled: scrollWidth ${width} > 375`);
    await page.evaluate(() => window.scrollTo(0, 0));

    // 5. Desktop and back.
    await page.click('#record-tabs .tab-btn[data-tab="speakers"]').catch(() => {});
    await page.setViewportSize({ width: 1100, height: 740 });
    await page.waitForFunction(() => !document.querySelector('#record-tabs .tab-btn[data-tab="speakers"]'), null, { timeout: 2000 }).catch(() => {});
    const wide = await page.evaluate(() => ({
      tabs: [...document.querySelectorAll("#record-tabs .tab-btn")].map((b) => b.dataset.tab),
      active: document.querySelector("#record-tabs .tab-btn.active")?.dataset.tab,
      rows: document.querySelectorAll("#record-side:not([hidden]) .record-speaker-row").length,
      slotInSide: Boolean(document.getElementById("record-actions")?.closest("#record-side")),
    }));
    const wantWide = { tabs: ["transcript", "summary"], active: "transcript", rows: 4, slotInSide: true };
    if (JSON.stringify(wide) !== JSON.stringify(wantWide)) fail(`widened to 1100: expected ${JSON.stringify(wantWide)}, got ${JSON.stringify(wide)}`);
    await page.setViewportSize({ width: 375, height: 740 });
    await page.waitForFunction(() => document.querySelector('#record-tabs .tab-btn[data-tab="speakers"]'), null, { timeout: 2000 }).catch(() => {});
    const narrow = await tabNames();
    if (JSON.stringify(narrow) !== JSON.stringify(["transcript", "summary", "speakers", "about"])) {
      fail(`narrowed again: expected the speakers and about tabs back, got ${JSON.stringify(narrow)}`);
    }

    if (errors.length) fail(errors.join("; "));
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
