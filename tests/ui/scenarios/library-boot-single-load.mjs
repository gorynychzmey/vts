// Opening the library while the page is still booting loads it once
// (vts-h96t).
//
// refreshAll() resets the library and reloads it if the tab is on screen —
// that is the user-switch path, where the old user's recordings must go. It
// also runs at boot, after `await loadTasks()`. A click on the Library tab
// that landed before the task list answered started a load, and then the boot
// refreshAll() threw it away and loaded the list a second time. CI hit it as
// a flake in library-state-updates-live ("fetched from scratch 2 times");
// here the task list is held back on purpose so the order is certain.
import { launch } from "../harness.mjs";
import { recording, startLibraryLiveServer, fullLoads, waitUntil } from "../library-live-stub.mjs";

export const name = "library-boot-single-load";

const REC = "cccccccc-0000-0000-0000-0000000000b1";
const TASK = "dddddddd-0000-0000-0000-0000000000b1";

export async function run() {
  const failures = [];
  const { server, baseUrl, requests } = await startLibraryLiveServer([
    recording(REC, TASK, "2026-08-20T11:00:00Z", "boot"),
  ]);
  const browser = await launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1100, height: 800 } });
    const errors = [];
    page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    let releaseTasks;
    const tasksHeld = new Promise((ok) => { releaseTasks = ok; });
    let tasksAsked = false;
    await page.route("**/api/tasks*", async (route) => {
      tasksAsked = true;
      await tasksHeld;
      await route.continue();
    });
    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
    await page.waitForSelector("#main-tab-library", { timeout: 8000 });
    if (!(await waitUntil(() => tasksAsked, 5000))) {
      failures.push("setup: the page never asked for the task list");
      return failures;
    }
    // The boot is parked inside loadTasks(); the user opens the library now.
    await page.click("#main-tab-library");
    await page.waitForSelector(`#library-list [data-recording-id="${REC}"]`, { timeout: 8000 });
    releaseTasks();
    // Let the boot finish: the task list request completes, refreshAll()
    // reaches its library step.
    await page.waitForFunction(() => !document.querySelector(".task-sentinel-spinner:not([hidden])"), null, { timeout: 5000 }).catch(() => {});
    await waitUntil(() => false, 800);

    const loads = fullLoads(requests).length;
    if (loads !== 1) failures.push(`the library list was fetched from scratch ${loads} times during boot, expected 1`);
    const shown = await page.$$eval("#library-list [data-recording-id]", (els) => els.length);
    if (shown !== 1) failures.push(`the library shows ${shown} cards, expected 1`);
    failures.push(...errors);
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
