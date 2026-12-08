// Keyboard behaviour from the global UI review (vts-q4kx):
//
//   1. Escape closes the task kebab and the header burger. They had no Escape
//      at all — only an outside click closed them.
//   2. Closing a menu or popover with Escape puts focus back on the button
//      that opened it, instead of dropping it on <body>.
//   3. Closing a dialog opened from a menu entry returns focus to that menu's
//      button. The browser restores focus to the entry, but the entry's menu
//      is hidden by then, so focus fell to <body>.
import { startStubServer, launch, openPage, settled } from "../harness.mjs";

export const name = "keyboard-escape-and-focus-return";

const iso = new Date().toISOString();
const TASKS = [{
  id: "t0", status: "completed",
  source_url: "https://y/t0", source_title: "Meeting", display_name: "Meeting",
  created_at: iso, updated_at: iso, media_path: "/m.mp4", summary_path: "/x/summary/final.md",
  options: { transcript: true, prompts: [] },
  steps: [{ name: "summarize_final", status: "completed", started_at: iso, finished_at: iso }],
  capabilities: { can_restart_summary: false, can_restart_final_summary: false },
}];

const focused = (page) =>
  page.evaluate(() => {
    const a = document.activeElement;
    if (!a || a === document.body) return "<body>";
    return a.id ? `#${a.id}` : `.${[...a.classList].join(".")}`;
  });

export async function run() {
  const { server, baseUrl } = await startStubServer({ "/api/tasks": TASKS });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    const card = '.task[data-task-id="t0"]';
    await page.waitForSelector(`${card} .task-menu-btn`, { state: "visible" });

    // --- task kebab: Escape closes, focus returns to the kebab button ---
    await page.focus(`${card} .task-menu-btn`);
    await page.keyboard.press("Enter");
    await page.waitForSelector(`${card} .task-menu.open`, { state: "visible" });
    await page.keyboard.press("Escape");
    await settled(page);
    if (await page.$(`${card} .task-menu.open`)) failures.push("Escape left the task menu open");
    const afterKebab = await focused(page);
    if (!afterKebab.includes("task-menu-btn")) failures.push(`after Escape on the task menu focus is on ${afterKebab}, expected the kebab button`);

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
    await page.focus("#prompt-select .prompt-select-toggle");
    await page.keyboard.press("Enter");
    await page.waitForSelector("#prompt-select .prompt-select-popover", { state: "visible" });
    await page.keyboard.press("Escape");
    await settled(page);
    const afterPicker = await focused(page);
    if (!afterPicker.includes("prompt-select-toggle")) failures.push(`after Escape on the prompt picker focus is on ${afterPicker}, expected its toggle`);

    // --- dialog opened from a menu entry: focus returns to the menu button ---
    await page.focus(`${card} .task-menu-btn`);
    await page.keyboard.press("Enter");
    await page.waitForSelector(`${card} .task-menu.open .task-about-btn`, { state: "visible" });
    await page.click(`${card} .task-menu.open .task-about-btn`);
    await page.waitForFunction(() => document.getElementById("task-about-dialog")?.open);
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => !document.getElementById("task-about-dialog")?.open);
    await settled(page);
    const afterDialog = await focused(page);
    if (!afterDialog.includes("task-menu-btn")) failures.push(`after closing About focus is on ${afterDialog}, expected the task's kebab button`);

    failures.push(...errors);
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
