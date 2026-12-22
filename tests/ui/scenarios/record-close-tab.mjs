// "Close tab" on the recording page (vts-0ze3, spec "Tabs, not history"):
//
//  1. A tab the script may not close (opened by typing the URL — here: a tab
//     with history before the page) falls back to the list in the same tab,
//     and tells the list which view to show: "tasks", or "library" when the
//     page was opened with ?from=library.
//  2. A tab opened by window.open() from another page closes.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";

export const name = "record-close-tab";

const REC_ID = "0c0c0c0c-1111-4222-8333-cccccccccccc";

const RECORDING = {
  id: REC_ID, source_task_id: null, title: "Board meeting", title_is_custom: false,
  source_url: "http://x/b", duration_sec: 60, language: "en", tags: [],
  has_transcript: true, state: "complete", has_redacted: false, has_summary: false,
  has_media: false, prompt_results: [],
  created_at: "2026-12-12T10:00:00Z", listed_at: "2026-12-12T10:05:00Z", updated_at: "2026-12-12T10:05:00Z",
};

function onRequest(req, res, { path }) {
  if (path !== "/api/recordings") return false;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify({ items: [], total: 0 }));
  return true;
}

async function waitForTitle(page) {
  await page
    .waitForFunction(() => (document.getElementById("record-title")?.textContent || "").trim() !== "", null, { timeout: 6000 })
    .catch(() => {});
}

export async function run() {
  const failures = [];
  const stub = await startRecordServer({
    api: {
      "/api/status-config": { status_flags: {} },
      "/api/tags": [],
      [`/api/recordings/${REC_ID}`]: RECORDING,
      [`/api/recordings/${REC_ID}/speakers`]: { diarized: false, speakers: [] },
    },
    onRequest,
  });
  const browser = await launch();
  try {
    // ---- 1. not script-closable: back to the list ----
    for (const { query, view } of [{ query: "", view: "tasks" }, { query: "?from=library", view: "library" }]) {
      // A page before the recording page: a top-level tab with more than one
      // history entry is not script-closable, as one opened by typing a URL
      // after browsing is not.
      const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/static/favicon.svg`);
      await page.goto(`${stub.baseUrl}/r/${REC_ID}${query}`, { waitUntil: "load" });
      await waitForTitle(page);
      await page.click("#record-close", { timeout: 5000 });
      const arrived = await page
        .waitForURL((u) => u.pathname === "/", { timeout: 3000 })
        .then(() => true, () => false);
      if (page.isClosed()) {
        failures.push(`${view}: a non-closable tab closed`);
        continue;
      }
      if (!arrived) failures.push(`${view}: Close did not fall back to the list (at ${page.url()})`);
      const stored = await page.evaluate(() => localStorage.getItem("vts.mainView"));
      // The list shows the library when told so, and that read happens at load.
      if (stored !== view) failures.push(`${view}: vts.mainView expected ${JSON.stringify(view)}, got ${JSON.stringify(stored)}`);
      const pageErrors = errors.filter((e) => e.startsWith("pageerror"));
      if (pageErrors.length) failures.push(`${view}: ${pageErrors.join("; ")}`);
      await page.close();
    }

    // ---- 2. opened by window.open(): closes ----
    const { page: opener } = await openRecordPage(browser, `${stub.baseUrl}/static/favicon.svg`);
    const popupPromise = opener.waitForEvent("popup", { timeout: 5000 });
    await opener.evaluate((url) => { window.open(url, "_blank"); }, `/r/${REC_ID}`);
    const popup = await popupPromise;
    const popupErrors = [];
    popup.on("pageerror", (e) => popupErrors.push("pageerror: " + e.message));
    await waitForTitle(popup);
    const title = await popup.evaluate(() => document.getElementById("record-title")?.textContent.trim());
    if (title !== "Board meeting") failures.push(`popup: expected the recording "Board meeting", got ${JSON.stringify(title)}`);
    const closed = popup.waitForEvent("close", { timeout: 3000 }).then(() => true, () => false);
    // The button closes the page it is clicked on. A Playwright click that
    // closes its own page is a race: the page can go away while the click's
    // last protocol call (mouse up, which fires the click) is still being
    // answered, and the click then rejects with "Target page has been
    // closed" (seen under load, with and without noWaitAfter). So the click
    // is made from inside the page, a tick after this call has returned.
    await popup.evaluate(() => {
      setTimeout(() => document.getElementById("record-close").click(), 0);
    });
    if (!(await closed) || !popup.isClosed()) failures.push("popup: Close tab did not close a tab opened by window.open()");
    if (popupErrors.length) failures.push(`popup: ${popupErrors.join("; ")}`);
    await opener.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
