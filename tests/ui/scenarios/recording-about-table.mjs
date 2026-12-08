// The recording's About dialog lays its facts out as a label/value table, the
// same as the task's (vts-q4kx).
//
// The table rules were scoped to #task-about-dialog, so the recording dialog
// rendered each row as two inline spans with nothing between them — the user
// read "Идентификатор2b00…", "Создано05.12…". Measured on the cells: every
// value starts in one shared column, clear of the widest label.
import { launch } from "../harness.mjs";
import { recording, startLibraryLiveServer, openLibrary } from "../library-live-stub.mjs";

export const name = "recording-about-table";

const REC = "cccccccc-0000-0000-0000-0000000000a1";
const TASK = "dddddddd-0000-0000-0000-0000000000a1";

export async function run() {
  const failures = [];
  const { server, baseUrl } = await startLibraryLiveServer([
    { ...recording(REC, TASK, "2026-08-20T11:00:00Z", "about"), source_url: "https://example.com/a/very/long/source/url/that/does/not/break/naturally/anywhere" },
  ]);
  const browser = await launch();
  try {
    for (const width of [1100, 390]) {
      const { page, errors } = await openLibrary(browser, baseUrl, { width, height: 900 });
      const sel = `#library-list [data-recording-id="${REC}"]`;
      await page.waitForSelector(sel, { timeout: 8000 });
      await page.click(`${sel} .task-menu-btn`);
      await page.waitForSelector(`${sel} .task-menu.open .task-about-btn`, { state: "visible" });
      await page.click(`${sel} .task-menu.open .task-about-btn`);
      await page.waitForFunction(() => document.getElementById("recording-about-dialog")?.open, null, { timeout: 5000 });
      await page.waitForSelector("#recording-about-grid .about-row", { state: "visible" });
      const g = await page.evaluate(() => {
        const d = document.getElementById("recording-about-dialog");
        const rows = [...d.querySelectorAll("#recording-about-grid .about-row")].map((r) => {
          const l = r.querySelector(".about-label").getBoundingClientRect();
          const ve = r.querySelector(".about-value");
          const v = ve.getBoundingClientRect();
          // Where the value's TEXT starts: the gap is padding inside the cell.
          const textLeft = v.left + parseFloat(getComputedStyle(ve).paddingLeft || "0");
          return { label: r.querySelector(".about-label").textContent, lRight: l.right, vLeft: textLeft, vTop: v.top, lTop: l.top };
        });
        return { rows, side: d.scrollWidth - d.clientWidth };
      });
      if (g.rows.length < 3) { failures.push(`${width}px: only ${g.rows.length} fact rows`); }
      const widest = Math.max(...g.rows.map((r) => r.lRight));
      const lefts = new Set(g.rows.map((r) => Math.round(r.vLeft)));
      if (lefts.size !== 1) failures.push(`${width}px: values start at ${[...lefts].join(", ")}px — not one column`);
      for (const r of g.rows) {
        if (r.vLeft - widest < 8) failures.push(`${width}px: "${r.label}" value text starts ${Math.round(r.vLeft - widest)}px after the label column, glued to it`);
      }
      if (g.side > 1) failures.push(`${width}px: dialog scrolls sideways by ${g.side}px`);
      failures.push(...errors.map((e) => `${width}px: ${e}`));
      await page.close();
    }
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
