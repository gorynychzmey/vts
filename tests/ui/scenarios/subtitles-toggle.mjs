// vts-fkyq / VOS-128: the raw transcript can be read as running text or as
// SUBTITLES (a WebVTT track). A toggle in the tab actions switches between the
// two views.
//
// What the assertions guard, beyond the happy path:
//   - the toggle belongs to the TRANSCRIPT tab only — other tabs are not timed
//     text, and a control that stays visible there would read as broken;
//   - switching back returns the running text, i.e. the toggle is a view
//     choice, not a one-way conversion;
//   - the pressed state is exposed via aria-pressed, since the two views are
//     only distinguishable by content otherwise.
//
// Driven on a Library card: the task card left the Processing list (vts-6ybt)
// and the recording page has no such toggle (it offers subtitles through
// Share), so the Library card is where the toggle still ships. When the
// Library's cards become rows (Task 7) the view needs a decision.
import { startStubServer, launch, openPage, isVisible } from "../harness.mjs";

export const name = "subtitles-toggle";

const REC_ID = "77777777-7777-7777-7777-777777777777";
const PLAIN = "Hello world. This is the running text view.";
const VTT = "WEBVTT\n\n00:00:00.000 --> 00:00:01.500\n<v Alice>Hello world";

const RECORDING = {
  id: REC_ID, source_task_id: null, title: "Meeting recording", title_is_custom: false,
  source_url: "file://meeting.webm", duration_sec: 90, language: "en", tags: [],
  has_transcript: true, has_redacted: false, has_summary: true, has_media: false,
  prompt_results: [], state: "complete",
  recorded_at: "2026-08-29T10:00:00Z", listed_at: "2026-08-29T10:00:00Z",
  created_at: "2026-08-29T10:00:00Z", updated_at: "2026-08-29T11:00:00Z",
};

const SEL = `#library-list [data-recording-id="${REC_ID}"]`;

export async function run() {
  const { server, baseUrl } = await startStubServer({
    "/api/recordings": { items: [RECORDING], total: 1 },
    [`/api/recordings/${REC_ID}/text/raw`]: PLAIN,
    [`/api/recordings/${REC_ID}/subtitles`]: VTT,
    [`/api/recordings/${REC_ID}/text/summary`]: "# Summary\n\nbody",
  });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    await page.click("#main-tab-library");
    await page.waitForSelector(SEL, { timeout: 5000 });

    // Expand the card: the tab strip and its actions are built on expand.
    await page.click(`${SEL} .toggle-btn`);
    await page.waitForSelector(`${SEL} .tab-content.transcript.active`, { timeout: 5000 });
    await page.waitForFunction(
      (s) => {
        const el = document.querySelector(`${s} .tab-content.transcript`);
        return el && (el.textContent || "").includes("running text");
      },
      SEL,
      { timeout: 5000 },
    );

    const btnSel = `${SEL} .tab-subtitles-btn`;

    // 1. Visible on the transcript tab.
    if (!(await isVisible(page, btnSel))) {
      failures.push("subtitles toggle is not visible on the transcript tab");
      return failures;
    }
    const pressedBefore = await page.evaluate(
      (s) => document.querySelector(s)?.getAttribute("aria-pressed"),
      btnSel,
    );
    if (pressedBefore !== "false") {
      failures.push(`toggle should start unpressed, aria-pressed=${JSON.stringify(pressedBefore)}`);
    }

    // 2. Clicking switches the pane to the WebVTT track.
    await page.click(btnSel);
    await page.waitForFunction(
      (s) => {
        const el = document.querySelector(`${s} .tab-content.transcript`);
        return el && (el.textContent || "").startsWith("WEBVTT");
      },
      SEL,
      { timeout: 5000 },
    ).catch(() => {});
    const subs = await page.evaluate(
      (s) => (document.querySelector(`${s} .tab-content.transcript`)?.textContent || "").trim(),
      SEL,
    );
    if (!subs.startsWith("WEBVTT")) {
      failures.push(`transcript pane did not switch to subtitles, got ${JSON.stringify(subs.slice(0, 60))}`);
    }
    if (!subs.includes("-->")) {
      failures.push("subtitles view has no cue timings");
    }
    const pressedAfter = await page.evaluate(
      (s) => document.querySelector(s)?.getAttribute("aria-pressed"),
      btnSel,
    );
    if (pressedAfter !== "true") {
      failures.push(`toggle should be pressed in subtitles view, aria-pressed=${JSON.stringify(pressedAfter)}`);
    }

    // 2b. The two modes must be told apart AT A GLANCE, not only by reading
    //     the tooltip. The button carries .active and aria-pressed, but until
    //     a style backed them the control looked identical in both states —
    //     the user had to click to find out which mode they were in.
    const offStyle = await page.evaluate((s) => {
      const el = document.querySelector(`${s} .tab-subtitles-btn`);
      const cs = getComputedStyle(el);
      return { bg: cs.backgroundColor, color: cs.color, border: cs.borderColor };
    }, SEL);
    // (we are currently ON — captured below and compared)
    const onStyle = offStyle;
    await page.click(btnSel);   // back to running text
    await page.waitForTimeout(250);
    const backStyle = await page.evaluate((s) => {
      const el = document.querySelector(`${s} .tab-subtitles-btn`);
      const cs = getComputedStyle(el);
      return { bg: cs.backgroundColor, color: cs.color, border: cs.borderColor };
    }, SEL);
    if (JSON.stringify(onStyle) === JSON.stringify(backStyle)) {
      failures.push(
        `the subtitles button looks identical in both modes ` +
        `(${JSON.stringify(backStyle)}) — the state is invisible`
      );
    }
    // Put it back into subtitles mode for the checks that follow.
    await page.click(btnSel);
    await page.waitForTimeout(250);

    // 3. The toggle belongs to the transcript tab only.
    await page.click(`${SEL} .tab-btn[data-tab="summary"]`);
    await page.waitForTimeout(400);
    if (await isVisible(page, btnSel)) {
      failures.push("subtitles toggle stays visible on the summary tab, where it does nothing");
    }

    // 4. Back on the transcript tab it reappears, and toggling off restores
    //    the running text — the switch is a view, not a conversion.
    await page.click(`${SEL} .tab-btn[data-tab="transcript"]`);
    await page.waitForTimeout(400);
    if (!(await isVisible(page, btnSel))) {
      failures.push("subtitles toggle did not come back on the transcript tab");
    }
    await page.click(btnSel);
    await page.waitForFunction(
      (s) => {
        const el = document.querySelector(`${s} .tab-content.transcript`);
        return el && (el.textContent || "").includes("running text");
      },
      SEL,
      { timeout: 5000 },
    ).catch(() => {});
    const back = await page.evaluate(
      (s) => (document.querySelector(`${s} .tab-content.transcript`)?.textContent || "").trim(),
      SEL,
    );
    if (!back.includes("running text")) {
      failures.push(`toggling off did not restore the running text, got ${JSON.stringify(back.slice(0, 60))}`);
    }

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
