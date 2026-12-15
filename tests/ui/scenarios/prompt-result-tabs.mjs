// Diana's feedback (vts-z6c8): user prompt results used to hide behind a
// dropdown inside the "Summary" tab, so nothing hinted that a recording had
// anything besides a summary. Each user prompt gets its own tab.
//
// Ported to the recording page (vts-6ybt: the task card and its tabs left the
// Processing list). What record-tabs.mjs already asserts there is not repeated
// here: the vendor summary has no second tab, the summary renders as a
// document, a result that is not there yet says when it appears (tabs are
// never disabled on the page, so the card's "pending tab is disabled" rule has
// no counterpart). What is left and pinned here:
//
//  - "About processing" (which holds the log) stays LAST of the result tabs
//    (Victor's requirement for the log): prompt tabs
//    are added before it, never to its right.
//  - Every user prompt gets a tab, labelled with the prompt's own name.
//  - A prompt tab shows ITS result, not the summary's or another prompt's.
//  - The old dropdown is gone.
import { launch } from "../harness.mjs";
import { RECORDING_ID, startFinishedRecording, openFinished } from "../record-page-stub.mjs";

export const name = "prompt-result-tabs";

const RESULTS = [
  { source: "user", id: "summary-vendor", name: "Summary", status: "completed", is_system: true },
  { source: "user", id: "u-actions", name: "Поручения", status: "completed" },
  { source: "user", id: "u-protocol", name: "Протокол", status: "completed" },
];

export async function run() {
  const failures = [];
  const { stub, url } = await startFinishedRecording({
    recordingOverrides: { prompt_results: RESULTS },
    api: {
      "/api/prompts": [
        { source: "user", id: "summary-vendor", name: "Summary", editable: false, is_system: true },
        { source: "user", id: "u-actions", name: "Поручения", editable: true },
        { source: "user", id: "u-protocol", name: "Протокол", editable: true },
      ],
      [`/api/recordings/${RECORDING_ID}/results/user/u-actions`]: "- позвонить в банк",
      [`/api/recordings/${RECORDING_ID}/results/user/u-protocol`]: "Протокол встречи",
    },
  });
  const browser = await launch();
  try {
    const { page, errors, ready } = await openFinished(browser, url);
    if (!ready) {
      failures.push("the recording page never came up; nothing below proves anything");
      return failures;
    }

    const strip = await page.$$eval("#record-tabs .tab-btn", (els) =>
      els.map((b) => ({ name: b.dataset.tab, label: b.textContent.trim() })));
    const names = strip.map((s) => s.name);
    const labels = strip.map((s) => s.label);

    for (const want of ["Поручения", "Протокол"]) {
      if (!labels.includes(want)) failures.push(`no prompt tab labelled "${want}" (got: ${labels.join(", ")})`);
    }
    const logAt = names.indexOf("processing");
    if (logAt < 0) failures.push(`a recording with a run has no About processing tab: ${JSON.stringify(names)}`);
    const lastResult = Math.max(...["transcript", "redacted", "summary"].map((n) => names.indexOf(n)),
      ...strip.filter((s) => s.label === "Поручения" || s.label === "Протокол").map((s) => names.indexOf(s.name)));
    if (logAt >= 0 && logAt < lastResult) {
      failures.push(`About processing is not after every result tab: ${JSON.stringify(labels)}`);
    }

    if (await page.$(".result-prompt-bar")) failures.push("the old .result-prompt-bar dropdown is still in the DOM");

    // A prompt tab shows its own result.
    const actions = strip.find((s) => s.label === "Поручения");
    if (actions) {
      await page.click(`#record-tabs .tab-btn[data-tab="${actions.name}"]`);
      const shown = await page.waitForFunction(
        (n) => document.getElementById(`record-panel-${n}`)?.textContent.includes("позвонить в банк"),
        actions.name, { timeout: 4000 },
      ).then(() => true, () => false);
      if (!shown) {
        const text = await page.$eval(`#record-panel-${actions.name}`, (p) => p.textContent.trim().slice(0, 80)).catch(() => null);
        failures.push(`the "Поручения" tab does not show its result: ${JSON.stringify(text)}`);
      }
    }
    failures.push(...errors);
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
