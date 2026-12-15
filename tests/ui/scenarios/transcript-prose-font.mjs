// Transcripts and results read as prose; only the log stays monospace
// (vts-p4s0).
//
// The text panels were IBM Plex Mono at the browser's 16px — body had no
// font-size, so anything without its own size fell back to 16px against a
// 13.5px interface. On a phone the transcript wrapped to 3-4 words a line.
// Measured on computed styles of the real panels, which is what the reader
// gets; the log keeps the monospace face because its columns line up.
//
// Ported to the recording page (vts-6ybt: the task card's panels left the
// Processing list): the transcript's sentences, the clean text, the summary
// and the log in About processing there.
import { launch } from "../harness.mjs";
import { RECORDING_ID, startFinishedRecording, openFinished } from "../record-page-stub.mjs";

export const name = "transcript-prose-font";

const MONO = /mono/i;

export async function run() {
  const { stub, url } = await startFinishedRecording({
    recordingOverrides: { has_redacted: true },
    api: { [`/api/recordings/${RECORDING_ID}/text/redacted`]: "the clean text" },
  });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors, ready } = await openFinished(browser, url);
    if (!ready) {
      failures.push("the recording page never came up; nothing below proves anything");
      return failures;
    }
    // Each panel renders when its tab opens.
    const style = async (tab, sel) => {
      await page.click(`#record-tabs .tab-btn[data-tab="${tab}"]`);
      const shown = await page.waitForFunction(
        ([t, s]) => !!document.querySelector(`#record-panel-${t} ${s}`)?.textContent.trim(),
        [tab, sel], { timeout: 4000 },
      ).then(() => true, () => false);
      if (!shown) return null;
      return page.$eval(`#record-panel-${tab} ${sel}`, (el) => {
        const cs = getComputedStyle(el);
        return { family: cs.fontFamily, size: cs.fontSize };
      });
    };
    const got = {
      body: await page.evaluate(() => getComputedStyle(document.body).fontSize),
      transcript: await style("transcript", ".block-body"),
      redacted: await style("redacted", ".record-pre"),
      summary: await style("summary", ".record-prose"),
      log: await style("processing", ".record-log"),
    };

    if (got.body !== "13.5px") failures.push(`body font-size is ${got.body}, expected the 13.5px interface size`);
    for (const panel of ["transcript", "summary", "redacted"]) {
      const s = got[panel];
      if (!s) { failures.push(`no ${panel} text on the recording page`); continue; }
      if (MONO.test(s.family)) failures.push(`${panel} panel is monospace (${s.family}), expected the prose face`);
    }
    for (const panel of ["summary", "redacted"]) {
      const s = got[panel];
      if (s && s.size !== "13.5px") failures.push(`${panel} panel is ${s.size}, expected 13.5px`);
    }
    if (!got.log) failures.push("no log text on the recording page");
    else if (!MONO.test(got.log.family)) failures.push(`log panel lost its monospace face (${got.log.family})`);

    failures.push(...errors);
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
