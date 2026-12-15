// Empty lists say what is going on (vts-q4kx):
//
//   1. An empty Processing list says nothing is being processed and where the
//      finished recordings are (vts-6ybt). It used to see only the paging
//      footer "No more tasks" — under nothing.
//   2. The task footer closes a list; it is not shown under an empty one.
//   3. The library's footer speaks of recordings, not tasks.
import { startStubServer, launch, openPage, settled } from "../harness.mjs";
import { recording, startLibraryLiveServer, openLibrary } from "../library-live-stub.mjs";

export const name = "empty-states-say-what-happened";

export async function run() {
  const failures = [];
  const browser = await launch();
  try {
    // --- 1 + 2: no tasks at all ---
    const { server, baseUrl } = await startStubServer({ "/api/tasks": [] });
    try {
      const { page, errors } = await openPage(browser, baseUrl);
      await page.waitForFunction(() => !document.getElementById("task-empty")?.hidden, null, { timeout: 5000 }).catch(() => {});
      await settled(page);
      const g = await page.evaluate(() => ({
        empty: document.getElementById("task-empty")?.hidden === false ? document.getElementById("task-empty").textContent.trim() : null,
        endShown: (() => { const e = document.querySelector("#task-sentinel .task-sentinel-end"); return Boolean(e && !e.hidden && e.offsetParent); })(),
      }));
      if (g.empty !== "Nothing is being processed. Finished recordings are in the Library.") failures.push(`no tasks: empty state reads ${JSON.stringify(g.empty)}`);
      if (g.endShown) failures.push('no tasks: the "no more tasks" footer is shown under an empty list');
      failures.push(...errors);
      await page.close();
    } finally {
      server.close();
    }

    // --- 3: library footer names recordings ---
    const lib = await startLibraryLiveServer([recording("cccccccc-0000-0000-0000-0000000000e1", "dddddddd-0000-0000-0000-0000000000e1", "2026-08-20T11:00:00Z", "one")]);
    try {
      const { page } = await openLibrary(browser, lib.baseUrl);
      await page.waitForSelector("#library-list [data-recording-id]", { timeout: 8000 });
      await page.waitForFunction(() => { const e = document.querySelector("#library-sentinel .task-sentinel-end"); return e && !e.hidden; }, null, { timeout: 5000 }).catch(() => {});
      const end = await page.evaluate(() => { const e = document.querySelector("#library-sentinel .task-sentinel-end"); return e && !e.hidden ? e.textContent.trim() : null; });
      if (end !== "No more recordings") failures.push(`library footer reads ${JSON.stringify(end)}, expected "No more recordings"`);
      await page.close();
    } finally {
      lib.server.close();
    }
  } finally {
    await browser.close();
  }
  return failures;
}
