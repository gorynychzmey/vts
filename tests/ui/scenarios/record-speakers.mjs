// The recording page's speakers column (vts-0ze3) on a desktop:
//
//  1. Four speakers, one of them noise: exactly four rows, in the order the
//     API gives (the transcript's voices first, then the marginal voice the
//     transcript dropped), each with its name (or "Speaker N"), its share as
//     a whole percent, and the noise row dimmed and marked as noise.
//  2. One voice, one label and one colour: a transcript block's label text
//     is the list's label for the same raw label (one numbering per
//     recording), and a speaker's dot and its block labels resolve to the
//     token --speaker-((order % 8) + 1); noise uses --speaker-neutral.
//  3. The meta line counts the speakers who are not noise.
//  4. About lists the recording's facts, its source as a link; the actions
//     slot (#record-actions) sits in the column.
//  5. The column sits to the right of the media and the tabs.
//  6. A re-read (after the event stream reconnects) reads the speakers
//     again: a voice marked as noise since then is dimmed in the list, its
//     transcript labels turn neutral, and the count drops.
//  7. A re-read whose speakers request fails keeps what the page showed:
//     the column, its rows, and the transcript as it was (not re-rendered).
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import {
  silentWav, recording, recordApi, answerLookup, fourSpeakers, fourSpeakerBlocks, LONG_NAME, tokenColour,
} from "../record-media-fixture.mjs";

export const name = "record-speakers";

const REC_ID = "0d0d0d0d-3333-4222-8333-000000000001";
const SOURCE = "https://example.org/talks/recording.wav";

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const wav = silentWav(130);
  let speakersNow = fourSpeakers();
  let speakersFail = false;
  const stub = await startRecordServer({
    api: recordApi(
      [recording(REC_ID, { source_url: SOURCE })],
      { [REC_ID]: fourSpeakerBlocks() },
      { [REC_ID]: fourSpeakers() },
    ),
    media: { [`/api/recordings/${REC_ID}/media`]: wav },
    onRequest: (req, res, { path }) => {
      if (path === `/api/recordings/${REC_ID}/speakers`) {
        res.setHeader("Content-Type", "application/json");
        if (speakersFail) res.statusCode = 500;
        res.end(JSON.stringify(speakersFail ? { detail: "boom" } : speakersNow));
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  try {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`);
    const ready = await page.waitForFunction(
      () => document.querySelectorAll(".record-speaker-row").length > 0 && document.querySelectorAll(".cue").length === 60,
      null, { timeout: 8000 },
    ).then(() => true, () => false);
    if (!ready) {
      fail("the speakers list and the 60 sentences never came up");
      return failures;
    }

    // 1. The rows.
    const rows = await page.evaluate(() => [...document.querySelectorAll("#record-side .record-speaker-row")].map((row) => ({
      name: row.querySelector(".record-speaker-name")?.textContent,
      share: row.querySelector(".record-speaker-share")?.textContent,
      noise: row.classList.contains("is-noise"),
      noiseText: row.querySelector(".record-speaker-noise")?.textContent || "",
      dot: getComputedStyle(row.querySelector(".record-speaker-dot")).backgroundColor,
      dotOpacity: getComputedStyle(row.querySelector(".record-speaker-dot")).opacity,
    })));
    const names = rows.map((r) => r.name);
    const wantNames = [LONG_NAME, "Speaker 2", "Speaker 3", "Speaker 4"];
    if (JSON.stringify(names) !== JSON.stringify(wantNames)) fail(`rows: expected ${JSON.stringify(wantNames)}, got ${JSON.stringify(names)}`);
    const shares = rows.map((r) => r.share);
    if (JSON.stringify(shares) !== JSON.stringify(["50%", "37%", "10%", "3%"])) fail(`shares: got ${JSON.stringify(shares)}`);
    const noise = rows.map((r) => r.noise);
    if (JSON.stringify(noise) !== JSON.stringify([false, false, true, false])) fail(`noise flags: got ${JSON.stringify(noise)}`);
    if (rows[2] && rows[2].noiseText !== "noise") fail(`the noise row should say "noise", got ${JSON.stringify(rows[2].noiseText)}`);
    // Dimmed by its dot (record-themes checks its text keeps its contrast).
    const dims = rows.map((r) => r.dotOpacity);
    if (JSON.stringify(dims) !== JSON.stringify(["1", "1", "0.6", "1"])) fail(`dot opacities: expected the noise row's dimmed, got ${JSON.stringify(dims)}`);

    // 2. Colours: list and transcript agree, and both are the right token.
    const tok = {};
    for (const t of ["--speaker-1", "--speaker-2", "--speaker-4", "--speaker-neutral"]) tok[t] = await tokenColour(page, t);
    if (new Set(Object.values(tok)).size !== 4) fail(`the tokens should be four different colours, got ${JSON.stringify(tok)}`);
    const wantDots = [tok["--speaker-1"], tok["--speaker-2"], tok["--speaker-neutral"], tok["--speaker-4"]];
    if (JSON.stringify(rows.map((r) => r.dot)) !== JSON.stringify(wantDots)) {
      fail(`dots: expected ${JSON.stringify(wantDots)}, got ${JSON.stringify(rows.map((r) => r.dot))}`);
    }
    const labels = await page.evaluate(() => [...document.querySelectorAll("#record-panel-transcript .block-label")]
      .slice(0, 3).map((el) => ({ text: el.textContent, colour: getComputedStyle(el).color })));
    const wantLabels = [
      { text: LONG_NAME, colour: tok["--speaker-1"] },
      { text: "Speaker 2", colour: tok["--speaker-2"] },
      { text: "Speaker 3", colour: tok["--speaker-neutral"] },
    ];
    if (JSON.stringify(labels) !== JSON.stringify(wantLabels)) {
      fail(`transcript labels: expected ${JSON.stringify(wantLabels)}, got ${JSON.stringify(labels)}`);
    }
    // Joined by raw label (the DOM does not carry it, the fixture does): each
    // block's label text and colour are its speaker's row's name and dot.
    const rowIndex = Object.fromEntries(fourSpeakers().speakers.map((sp, i) => [sp.label, i]));
    fourSpeakerBlocks().slice(0, 3).forEach((block, j) => {
      const row = rows[rowIndex[block.speaker]];
      const got = labels[j];
      if (!row || !got) return fail(`no row or block for ${block.speaker}`);
      if (got.text !== row.name) fail(`${block.speaker}: block label "${got.text}" should read as its row, "${row.name}"`);
      if (got.colour !== row.dot) fail(`${block.speaker}: block colour ${got.colour} should be its row's dot ${row.dot}`);
    });

    // 3. The meta line.
    const count = await page.evaluate(() => {
      const el = document.querySelector("#record-meta .record-speakers");
      return el && !el.hidden ? el.textContent : null;
    });
    if (count !== "Speakers: 3") fail(`meta speakers count: expected "Speakers: 3", got ${JSON.stringify(count)}`);

    // 4. About and the actions slot.
    const about = await page.evaluate(() => {
      const section = document.querySelector("#record-side .record-about");
      if (!section) return null;
      const link = section.querySelector("a.record-about-link");
      return {
        rows: [...section.querySelectorAll(".about-row .about-label")].map((el) => el.textContent),
        id: [...section.querySelectorAll(".about-row")].find((r) => r.querySelector(".about-label")?.textContent === "ID")
          ?.querySelector(".about-value")?.textContent,
        href: link?.getAttribute("href"),
        linkText: link?.textContent,
        target: link?.getAttribute("target"),
        rel: link?.getAttribute("rel"),
      };
    });
    const wantAbout = {
      rows: ["ID", "Created", "Duration", "Language", "Source"],
      id: REC_ID, href: SOURCE, linkText: SOURCE, target: "_blank", rel: "noopener noreferrer",
    };
    if (JSON.stringify(about) !== JSON.stringify(wantAbout)) fail(`about: expected ${JSON.stringify(wantAbout)}, got ${JSON.stringify(about)}`);
    const slotParent = await page.evaluate(() => document.getElementById("record-actions")?.closest("#record-side, #record-header")?.id || null);
    if (slotParent !== "record-side") fail(`#record-actions should sit in the column, got ${slotParent}`);

    // 5. Geometry: a visible column to the right of the main column.
    const geo = await page.evaluate(() => {
      const side = document.getElementById("record-side");
      const main = document.getElementById("record-main");
      const s = side.getBoundingClientRect();
      const m = main.getBoundingClientRect();
      return { sideHidden: side.hidden, sideWidth: Math.round(s.width), rightOfMain: s.left >= m.right };
    });
    if (geo.sideHidden || geo.sideWidth !== 300 || !geo.rightOfMain) fail(`the column should be 300px right of the main column, got ${JSON.stringify(geo)}`);
    // No speakers / about tabs on a desktop with a column.
    const tabs = await page.evaluate(() => [...document.querySelectorAll("#record-tabs .tab-btn")].map((b) => b.dataset.tab));
    if (tabs.includes("speakers") || tabs.includes("about")) fail(`a desktop with a column has no speakers/about tabs, got ${JSON.stringify(tabs)}`);

    // 6. Marked as noise meanwhile; the page re-reads after a reconnect.
    speakersNow = fourSpeakers();
    speakersNow.speakers[1].is_noise = true;
    const asked = () => stub.requests.filter((u) => u.split("?")[0] === `/api/recordings/${REC_ID}/speakers`).length;
    const before = asked();
    stub.dropEvents();
    if (!(await waitUntil(() => asked() > before, 8000))) fail("reconnect: the page did not read the speakers again");
    await page.waitForFunction(() => document.querySelectorAll("#record-side .record-speaker-row.is-noise").length === 2, null, { timeout: 3000 }).catch(() => {});
    const after = await page.evaluate(() => ({
      noiseRows: document.querySelectorAll("#record-side .record-speaker-row.is-noise").length,
      label: getComputedStyle(document.querySelectorAll("#record-panel-transcript .block-label")[1]).color,
      count: document.querySelector("#record-meta .record-speakers")?.textContent,
    }));
    const wantAfter = { noiseRows: 2, label: tok["--speaker-neutral"], count: "Speakers: 2" };
    if (JSON.stringify(after) !== JSON.stringify(wantAfter)) fail(`after the re-read: expected ${JSON.stringify(wantAfter)}, got ${JSON.stringify(after)}`);

    // 7. The next re-read cannot read the speakers.
    await page.evaluate(() => { window.__firstCue = document.querySelector(".cue"); });
    speakersFail = true;
    const beforeFail = asked();
    stub.dropEvents();
    if (!(await waitUntil(() => asked() > beforeFail, 8000))) fail("second reconnect: the page did not try the speakers again");
    await page.waitForTimeout(400);
    const kept = await page.evaluate(() => ({
      sideShown: !document.getElementById("record-side").hidden,
      rows: document.querySelectorAll("#record-side .record-speaker-row").length,
      aboutTab: Boolean(document.querySelector('#record-tabs .tab-btn[data-tab="about"]')),
      sameTranscript: document.querySelector(".cue") === window.__firstCue,
    }));
    const wantKept = { sideShown: true, rows: 4, aboutTab: false, sameTranscript: true };
    if (JSON.stringify(kept) !== JSON.stringify(wantKept)) fail(`a failed speakers re-read: expected ${JSON.stringify(wantKept)}, got ${JSON.stringify(kept)}`);

    // The failed request is the one this step provoked.
    const others = errors.filter((e) => e !== `HTTP 500: /api/recordings/${REC_ID}/speakers`);
    if (others.length) fail(others.join("; "));
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
