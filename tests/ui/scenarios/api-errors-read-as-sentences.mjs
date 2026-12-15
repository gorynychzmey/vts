// API errors read as sentences, not as the raw response (vts-q4kx).
//
// api() throws "NNN: <body>" and several places printed it as it was: a tab
// whose file was gone showed '404: {"detail":"Not Found"}', and a failed
// URL submission said "Upload failed: 500: …" although nothing was uploaded.
//
// The tab half is measured on the recording page (vts-6ybt: the task card's
// tabs left the Processing list): a finished recording's summary whose file
// is gone.
import { startStubServer, launch, openPage } from "../harness.mjs";
import { RECORDING_ID, startFinishedRecording, openFinished } from "../record-page-stub.mjs";

export const name = "api-errors-read-as-sentences";

const RAW = /^\d{3}:|\{"detail"|<html/i;

export async function run() {
  const { server, baseUrl } = await startStubServer({ "/api/tasks": [] });
  const { stub, url } = await startFinishedRecording({
    // The summary's file is gone: the server answers 404 as JSON.
    onRequest(req, res, { path }) {
      if (path !== `/api/recordings/${RECORDING_ID}/text/summary`) return false;
      res.statusCode = 404;
      res.setHeader("Content-Type", "application/json");
      res.end('{"detail":"Not Found"}');
      return true;
    },
  });
  const browser = await launch();
  const failures = [];
  try {
    // --- a tab whose file is gone ---
    const rec = await openFinished(browser, url);
    if (!rec.ready) failures.push("the recording page never came up");
    await rec.page.click('#record-tabs .tab-btn[data-tab="summary"]');
    const tab = await rec.page.waitForFunction(
      () => document.getElementById("record-panel-summary")?.textContent.trim() || "",
      null, { timeout: 5000 },
    ).then((h) => h.jsonValue(), () => "");
    if (RAW.test(tab)) failures.push(`missing summary tab shows the raw response: ${JSON.stringify(tab)}`);
    if (tab !== "Not found: the file is not ready yet or was removed.") failures.push(`missing summary tab reads ${JSON.stringify(tab)}`);

    const { page } = await openPage(browser, baseUrl);
    await page.route("**/api/tasks", (r) =>
      r.request().method() === "POST"
        ? r.fulfill({ status: 500, contentType: "text/html", body: "<html><body>Internal Server Error</body></html>" })
        : r.continue());

    // --- a URL task the server refuses ---
    await page.fill("#url", "https://example.com/video");
    await page.press("#url", "Enter");
    await page.waitForFunction(() => { const e = document.getElementById("task-form-error"); return e && !e.classList.contains("hidden") && e.textContent.trim(); }, null, { timeout: 5000 });
    const formErr = await page.$eval("#task-form-error", (el) => el.textContent.trim());
    if (RAW.test(formErr.replace(/^[^:]*:\s*/, "")) || /html/i.test(formErr)) failures.push(`failed URL submit shows the raw response: ${JSON.stringify(formErr)}`);
    if (formErr !== "Could not create the task: Server error (500). Please try again later.") failures.push(`failed URL submit reads ${JSON.stringify(formErr)}`);
  } finally {
    await browser.close();
    server.close();
    stub.close();
  }
  return failures;
}
