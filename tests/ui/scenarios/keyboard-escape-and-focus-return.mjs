// Keyboard behaviour from the global UI review (vts-q4kx):
//
//   1. Escape closes the menu of actions and the header burger. They had no
//      Escape at all — only an outside click closed them.
//   2. Closing a menu or popover with Escape puts focus back on the button
//      that opened it, instead of dropping it on <body>.
//   3. Closing a dialog opened from a menu entry returns focus to that menu's
//      button. The browser restores focus to the entry, but the entry's menu
//      is hidden by then, so focus fell to <body>.
//
// The menu of actions was the task card's kebab; with the Processing list's
// rows (vts-6ybt) it is the recording page's ⋮, and the dialog opened from it
// is "Process again…". The header burger and the prompt picker are checked
// on the list, as before.
import { startStubServer, launch, openPage, settled, openTaskSettings } from "../harness.mjs";
import { startFinishedRecording, openFinished } from "../record-page-stub.mjs";

export const name = "keyboard-escape-and-focus-return";

const focused = (page) =>
  page.evaluate(() => {
    const a = document.activeElement;
    if (!a || a === document.body) return "<body>";
    return a.id ? `#${a.id}` : `.${[...a.classList].join(".")}`;
  });

export async function run() {
  const { server, baseUrl } = await startStubServer({ "/api/tasks": [] });
  const { stub, url } = await startFinishedRecording();
  const browser = await launch();
  const failures = [];
  try {
    // --- recording page ⋮: Escape closes, focus returns to the ⋮ button ---
    const rec = await openFinished(browser, url);
    if (!rec.ready) failures.push("the recording page never came up");
    const menuBtn = "#record-actions .record-menu-btn";
    const recPage = rec.page;
    await recPage.focus(menuBtn);
    await recPage.keyboard.press("Enter");
    await recPage.waitForSelector("#record-actions .btn-menu.open", { state: "visible" });
    await recPage.keyboard.press("Escape");
    await settled(recPage);
    if (await recPage.$("#record-actions .btn-menu.open")) failures.push("Escape left the record menu open");
    const afterKebab = await focused(recPage);
    if (!afterKebab.includes("record-menu-btn")) failures.push(`after Escape on the record menu focus is on ${afterKebab}, expected the ⋮ button`);

    // --- dialog opened from a menu entry: focus returns to the menu button ---
    await recPage.focus(menuBtn);
    await recPage.keyboard.press("Enter");
    await recPage.waitForSelector('#record-actions .btn-menu.open [data-action="reprocess"]', { state: "visible" });
    await recPage.click('#record-actions .btn-menu.open [data-action="reprocess"]');
    await recPage.waitForFunction(() => document.getElementById("reprocess-dialog")?.open);
    await recPage.keyboard.press("Escape");
    await recPage.waitForFunction(() => !document.getElementById("reprocess-dialog")?.open);
    await settled(recPage);
    const afterDialog = await focused(recPage);
    if (!afterDialog.includes("record-menu-btn")) failures.push(`after closing "Process again…" focus is on ${afterDialog}, expected the ⋮ button`);
    failures.push(...rec.errors);

    const { page, errors } = await openPage(browser, baseUrl);

    // --- header burger: same ---
    await page.focus("#header-menu-btn");
    await page.keyboard.press("Enter");
    await page.waitForSelector("#header-menu.open", { state: "visible" });
    await page.keyboard.press("Escape");
    await settled(page);
    if (await page.$("#header-menu.open")) failures.push("Escape left the header menu open");
    const afterHeader = await focused(page);
    if (afterHeader !== "#header-menu-btn") failures.push(`after Escape on the header menu focus is on ${afterHeader}, expected #header-menu-btn`);

    // --- prompt picker: Escape returns focus to its toggle ---
    await openTaskSettings(page);
    await page.focus("#prompt-select .prompt-select-toggle");
    await page.keyboard.press("Enter");
    await page.waitForSelector("#prompt-select .prompt-select-popover", { state: "visible" });
    await page.keyboard.press("Escape");
    await settled(page);
    const afterPicker = await focused(page);
    if (!afterPicker.includes("prompt-select-toggle")) failures.push(`after Escape on the prompt picker focus is on ${afterPicker}, expected its toggle`);

    failures.push(...errors);
  } finally {
    await browser.close();
    server.close();
    stub.close();
  }
  return failures;
}
