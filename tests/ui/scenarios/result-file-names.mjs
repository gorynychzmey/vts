// What a saved or shared result is called (vts-r00m): the recording's title
// and the tab's name, never ids, and a name Windows, macOS and Android all
// accept. The names asserted are the ones the page hands over (the anchor's
// `download`, the shared File's name): a browser cleans up a bad name itself
// and would hide a missing rule.
import { launch } from "../harness.mjs";
import { startFinishedRecording, openFinished, RECORDING_ID } from "../record-page-stub.mjs";
import { spies } from "../journey-kit.mjs";

export const name = "result-file-names";

const TITLE = 'Müller: Встреча 1/2? <план> "Q3" | a*b\\c\tend. ';
const CLEAN = "Müller Встреча 1-2 план Q3 - a b-c end";
const PROMPT_ID = "11111111-2222-4333-8444-555555555555";
const bytes = (s) => new TextEncoder().encode(s).length;

async function walk(browser, title, fail) {
  const { stub, url } = await startFinishedRecording({
    recordingOverrides: {
      title, has_redacted: true,
      prompt_results: [{ source: "user", id: PROMPT_ID, name: "Задачи: кто/когда", status: "completed" }],
    },
    api: {
      "/api/prompts": [{ source: "user", id: PROMPT_ID, name: "Задачи: кто/когда", editable: true }],
      [`/api/recordings/${RECORDING_ID}/text/redacted`]: "clean",
      [`/api/recordings/${RECORDING_ID}/results/user/${PROMPT_ID}`]: "body",
    },
  });
  const got = {};
  try {
    const { page, errors, ready } = await openFinished(browser, url, { init: spies });
    if (!ready) fail("the recording page never came up");
    for (const tab of ["transcript", "redacted", "summary", `prompt_user-${PROMPT_ID}`]) {
      await page.click(`#record-tabs .tab-btn[data-tab="${tab}"]`);
      await page.waitForFunction(() => !document.querySelector('[data-tool="save"]').disabled, null, { timeout: 5000 });
      const before = await page.evaluate(() => window.__saved.length);
      await page.click('[data-tool="save"]');
      await page.waitForFunction((n) => window.__saved.length > n, before, { timeout: 4000 });
      got[tab.startsWith("prompt") ? "prompt" : tab] = await page.evaluate(() => window.__saved.at(-1).name);
    }
    for (const [key, label] of [["shared", "Verbatim transcript"], ["subtitles", "Subtitles"], ["sharedPrompt", "Задачи: кто/когда"]]) {
      await page.getByRole("button", { name: "Share" }).first().click();
      await page.locator("#share-options .share-option").filter({ hasText: label }).first().click();
      await page.waitForFunction(() => !document.getElementById("share-submit-btn").disabled, null, { timeout: 4000 });
      const before = await page.evaluate(() => window.__shared.length);
      await page.click("#share-submit-btn");
      await page.waitForFunction((n) => window.__shared.length > n, before, { timeout: 4000 });
      got[key] = await page.evaluate(() => window.__shared.at(-1).name);
      await page.waitForFunction(() => !document.getElementById("share-dialog").open, null, { timeout: 4000 });
    }
    if (errors.length) fail("JS errors: " + JSON.stringify(errors));
    await page.close();
  } finally {
    stub.close();
  }
  return got;
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const browser = await launch();
  try {
    const got = await walk(browser, TITLE, fail);
    const want = {
      transcript: `${CLEAN} - Transcript.txt`,
      redacted: `${CLEAN} - Clean text.txt`,
      summary: `${CLEAN} - Summary.md`,
      prompt: `${CLEAN} - Задачи кто-когда.md`,
      shared: `${CLEAN} - Transcript.txt`,
      subtitles: `${CLEAN} - Subtitles.vtt`,
      sharedPrompt: `${CLEAN} - Задачи кто-когда.md`,
    };
    for (const [key, value] of Object.entries(want)) {
      if (got[key] !== value) fail(`${key}: ${JSON.stringify(got[key])}, wanted ${JSON.stringify(value)}`);
    }

    // A long title: cut by bytes (Cyrillic is two each), on a whole character,
    // with the tab's name and the extension kept.
    const long = await walk(browser, "Совещание 🎙 ".repeat(40), fail);
    for (const [key, value] of Object.entries(long)) {
      if (bytes(value) > 200) fail(`${key}: ${bytes(value)} bytes: ${value}`);
      if (!value.startsWith("Совещание") || !/ - .+\.(txt|md|vtt)$/.test(value)) fail(`${key}: ${JSON.stringify(value)}`);
      if (/\p{Surrogate}/u.test(value)) fail(`${key}: a character cut in half`);
    }

    // The corners, asked of the rule itself.
    const { stub, url } = await startFinishedRecording();
    try {
      const { page } = await openFinished(browser, url);
      const cases = [
        [["", "Summary", "md"], "Summary.md"],
        [["...", "???", "md"], "result.md"],
        [[".hidden. .", "Summary", "md"], "hidden - Summary.md"],
        [["", "CON", "md"], "_CON.md"],
        [["com1.backup", "", "txt"], "_com1.backup.txt"],
        [["a\u202Egnp.exe", "Summary", "md"], "agnp.exe - Summary.md"],
        [["u\u0308ber", "Summary", "md"], "über - Summary.md"],
        [["https://www.example.com/watch?v=1", "Summary", "md"], "example.com-watch v=1 - Summary.md"],
      ];
      for (const [args, value] of cases) {
        const made = await page.evaluate((a) => resultFileName(...a), args).catch((e) => e.message.split("\n")[0]);
        if (made !== value) fail(`${JSON.stringify(args)}: ${JSON.stringify(made)}, wanted ${JSON.stringify(value)}`);
      }
      await page.close();
    } finally {
      stub.close();
    }
  } catch (err) {
    fail("threw: " + err.message.split("\n")[0]);
  } finally {
    await browser.close();
  }
  return failures;
}
