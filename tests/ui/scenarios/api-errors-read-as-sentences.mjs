// API errors read as sentences, not as the raw response (vts-q4kx).
//
// api() throws "NNN: <body>" and several places printed it as it was: a tab
// whose file was gone showed '404: {"detail":"Not Found"}', and a failed
// URL submission said "Upload failed: 500: …" although nothing was uploaded.
import { startStubServer, launch, openPage, settled } from "../harness.mjs";

export const name = "api-errors-read-as-sentences";

const iso = new Date().toISOString();
const TASKS = [{
  id: "t0", status: "completed",
  source_url: "https://y/t0", source_title: "Meeting", display_name: "Meeting",
  created_at: iso, updated_at: iso, media_path: "/m.mp4",
  transcript_path: "/x/transcript.txt", summary_path: "/x/summary/final.md",
  options: { transcript: true, prompts: [] },
  steps: [{ name: "summarize_final", status: "completed", started_at: iso, finished_at: iso }],
  capabilities: { can_restart_summary: false, can_restart_final_summary: false },
}];

const RAW = /^\d{3}:|\{"detail"|<html/i;

export async function run() {
  const { server, baseUrl } = await startStubServer({ "/api/tasks": TASKS });
  const browser = await launch();
  const failures = [];
  try {
    const { page } = await openPage(browser, baseUrl);
    await page.route("**/api/tasks/t0/transcript*", (r) =>
      r.fulfill({ status: 404, contentType: "application/json", body: '{"detail":"Not Found"}' }));
    await page.route("**/api/tasks", (r) =>
      r.request().method() === "POST"
        ? r.fulfill({ status: 500, contentType: "text/html", body: "<html><body>Internal Server Error</body></html>" })
        : r.continue());

    // --- a tab whose file is gone ---
    const card = '.task[data-task-id="t0"]';
    await page.waitForSelector(`${card} .toggle-btn`, { state: "visible" });
    await page.click(`${card} .toggle-btn`);
    await page.waitForFunction((s) => (document.querySelector(`${s} pre.tab-content.transcript`)?.textContent || "").trim().length > 0, card, { timeout: 5000 });
    const tab = await page.$eval(`${card} pre.tab-content.transcript`, (el) => el.textContent.trim());
    if (RAW.test(tab)) failures.push(`missing transcript tab shows the raw response: ${JSON.stringify(tab)}`);
    if (tab !== "Not found: the file is not ready yet or was removed.") failures.push(`missing transcript tab reads ${JSON.stringify(tab)}`);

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
  }
  return failures;
}
