// Menu actions and the share dialog work by id, with no card on screen
// (vts-0ze3). The recording page has no task card, yet it offers the same
// delete and share as the card menu; both must be callable with nothing but
// an id (or a share source) and must not reach into the task list.
//
//  1. deleteTaskConfirmed(id) confirms, sends exactly one DELETE, resolves
//     true on an answer of "deleted", and does not rebuild the task list
//     afterwards (that is the card's aftermath, not the action's).
//  2. openShareDialog(source) renders the source's options; with a pageUrl it
//     shows a "Copy link" button that puts that URL on the clipboard. Without
//     one (every card) the button stays hidden.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";

export const name = "actions-by-id";

const TASK_ID = "t1";
const PAGE_URL = "http://h/r/1";

export async function run() {
  const failures = [];
  const calls = []; // [method, path] of every /api/tasks* call
  const stub = await startRecordServer({
    api: {
      "/api/tasks": [],
      "/api/tasks/count": { count: 0 },
      "/api/tasks/queue-positions": {},
      "/api/tags": [],
      "/api/presets": [],
      "/api/me/default_preset": {},
      "/api/delivery-adapters": [],
      "/api/delivery-credentials": [],
      "/api/delivery-targets": [],
      "/api/progress-weights": {},
      "/api/uploads/config": {},
    },
    onRequest(req, res, { path }) {
      if (path === "/api/tasks" || path.startsWith("/api/tasks/")) calls.push([req.method, path]);
      if (req.method === "DELETE" && path === "/api/tasks") {
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify({ results: { [TASK_ID]: "deleted" } }));
        return true;
      }
      return false;
    },
  });
  const browser = await launch();
  try {
    const context = await browser.newContext({
      viewport: { width: 1100, height: 700 },
      permissions: ["clipboard-read", "clipboard-write"],
    });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    page.on("dialog", (d) => d.accept());
    // Not networkidle: the held-open event stream keeps the network busy.
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await waitUntil(() => calls.some(([m, p]) => m === "GET" && p === "/api/tasks"), 8000);
    // Let the boot's own list requests settle before counting.
    await page.waitForTimeout(500);

    // ---- 1. delete by id ----
    const before = calls.length;
    const deleted = await page
      .evaluate((id) => (typeof deleteTaskConfirmed === "function"
        ? deleteTaskConfirmed(id)
        : "deleteTaskConfirmed is not defined"), TASK_ID)
      .catch((e) => "threw: " + e.message);
    if (deleted !== true) failures.push(`deleteTaskConfirmed: expected true, got ${JSON.stringify(deleted)}`);
    await page.waitForTimeout(500);
    const after = calls.slice(before);
    const deletes = after.filter(([m, p]) => m === "DELETE" && p === "/api/tasks").length;
    if (deletes !== 1) failures.push(`DELETE /api/tasks: expected exactly 1, got ${deletes}`);
    const listGets = after.filter(([m, p]) => m === "GET" && p === "/api/tasks").length;
    if (listGets !== 0) failures.push(`GET /api/tasks after delete: expected 0, got ${listGets}`);

    // ---- 2. share by source, with a page link ----
    const opened = await page
      .evaluate((pageUrl) => {
        if (typeof openShareDialog !== "function") return "openShareDialog is not defined";
        openShareDialog({
          key: "x",
          options: [{ tab: "summary", label: "Summary" }],
          loadText: async () => "hello",
          fileBase: "x",
          pageUrl,
        });
        return "ok";
      }, PAGE_URL)
      .catch((e) => "threw: " + e.message);
    if (opened !== "ok") failures.push(`openShareDialog(source): ${opened}`);
    const shown = await page.evaluate(() => {
      const dialog = document.getElementById("share-dialog");
      const btn = document.getElementById("share-copy-link-btn");
      return {
        open: Boolean(dialog && dialog.open),
        options: [...document.querySelectorAll('#share-options input[name="share-choice"]')]
          .map((i) => i.closest("label")?.textContent || ""),
        copyVisible: Boolean(btn && !btn.hidden && btn.getClientRects().length > 0),
        copyLabel: btn ? btn.textContent.trim() : null,
      };
    });
    const expected = { open: true, options: ["Summary"], copyVisible: true, copyLabel: "Copy link" };
    if (JSON.stringify(shown) !== JSON.stringify(expected)) {
      failures.push(`share dialog with pageUrl: expected ${JSON.stringify(expected)}, got ${JSON.stringify(shown)}`);
    }
    // The prepared text must come from the source's loadText.
    const submitEnabled = await page
      .waitForFunction(() => document.getElementById("share-submit-btn")?.disabled === false, null, { timeout: 3000 })
      .then(() => true, () => false);
    if (!submitEnabled) failures.push("share submit stayed disabled: source.loadText() not used");

    if (shown.copyVisible) {
      await page.click("#share-copy-link-btn");
      await page.waitForTimeout(200);
      const clip = await page.evaluate(() => navigator.clipboard.readText()).catch((e) => "threw: " + e.message);
      if (clip !== PAGE_URL) failures.push(`clipboard after Copy link: expected ${JSON.stringify(PAGE_URL)}, got ${JSON.stringify(clip)}`);
      const status = await page.evaluate(() => {
        const el = document.getElementById("share-link-status");
        return el && !el.hidden ? el.textContent.trim() : null;
      });
      if (status !== "Link copied") failures.push(`copy-link notice: expected "Link copied", got ${JSON.stringify(status)}`);
    }

    // ---- 3. a source without pageUrl (every card) hides the button ----
    await page.evaluate(() => {
      document.getElementById("share-dialog")?.close();
      if (typeof openShareDialog === "function") {
        openShareDialog({
          key: "y",
          options: [{ tab: "summary", label: "Summary" }],
          loadText: async () => "hello",
          fileBase: "y",
        });
      }
    }).catch(() => {});
    const noLink = await page.evaluate(() => {
      const btn = document.getElementById("share-copy-link-btn");
      const status = document.getElementById("share-link-status");
      return {
        open: document.getElementById("share-dialog")?.open === true,
        copyHidden: Boolean(btn && btn.hidden),
        statusHidden: Boolean(status && status.hidden),
      };
    });
    const expectedNoLink = { open: true, copyHidden: true, statusHidden: true };
    if (JSON.stringify(noLink) !== JSON.stringify(expectedNoLink)) {
      failures.push(`share dialog without pageUrl: expected ${JSON.stringify(expectedNoLink)}, got ${JSON.stringify(noLink)}`);
    }

    failures.push(...errors);
    await context.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
