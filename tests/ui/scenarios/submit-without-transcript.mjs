// A task without a transcript (download only) must not send prompts or
// diarization (vts-8tjk). The form dims the prompt picker and the diarize pill
// when transcript is off but keeps their values (vts-86k: clearing them would
// mark a preset dirty), so the submit boundary has to drop them: the API
// answers 422 "prompts require transcript" / "diarize requires transcript".
import { startStubServer, launch, openPage, openTaskSettings } from "../harness.mjs";

export const name = "submit-without-transcript";

export async function run() {
  const { server, baseUrl } = await startStubServer({
    "/api/uploads/config": { chunked_threshold_bytes: 1000000, chunk_bytes: 8388608, max_upload_bytes: 2147483648 },
  });
  const browser = await launch();
  const failures = [];
  try {
    // Playwright does not expose multipart XHR bodies, so record the fields as
    // the page appends them to the FormData it sends.
    const ctx = await browser.newContext({ viewport: { width: 1100, height: 700 } });
    await ctx.addInitScript(() => {
      window.__fd = {};
      const orig = FormData.prototype.append;
      FormData.prototype.append = function (k, v, ...rest) {
        if (typeof v === "string") window.__fd[k] = v;
        return orig.call(this, k, v, ...rest);
      };
    });
    const { page, errors } = await openPage(ctx, baseUrl);
    await openTaskSettings(page);
    const posts = [];
    page.on("request", (req) => {
      if (req.method() !== "POST") return;
      const u = new URL(req.url()).pathname;
      if (u === "/api/tasks") posts.push({ type: "json", body: JSON.parse(req.postData() || "{}") });
    });

    // Select a prompt and diarize while transcript is still on.
    await page.click("#prompt-select .prompt-select-toggle");
    await page.waitForSelector("#prompt-select .prompt-select-popover", { state: "visible" });
    await page.check('#prompt-select input[type="checkbox"] >> nth=0');
    await page.keyboard.press("Escape");
    await page.evaluate(() => {
      const d = document.getElementById("diarize");
      d.checked = true;
      d.dispatchEvent(new Event("change", { bubbles: true }));
      document.getElementById("speaker_no_manual_stop").checked = true;
    });
    const selectedBefore = await page.evaluate(() => getSelectedPrompts());
    if (selectedBefore.length !== 1) failures.push(`setup: expected 1 selected prompt, got ${JSON.stringify(selectedBefore)}`);

    // Transcript off: values stay in the (dimmed) controls.
    await page.evaluate(() => {
      const t = document.getElementById("transcript");
      t.checked = false;
      t.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await page.fill("#url", "https://example.com/video");
    await page.click("#submit-btn", { force: true });
    await page.waitForTimeout(400);

    const urlPost = posts.find((p) => p.type === "json");
    if (!urlPost) {
      failures.push("no POST /api/tasks captured for the URL submit");
    } else {
      const b = urlPost.body;
      if (JSON.stringify(b.prompts) !== "[]") failures.push(`URL body prompts = ${JSON.stringify(b.prompts)}, expected []`);
      if (b.diarize !== false) failures.push(`URL body diarize = ${JSON.stringify(b.diarize)}, expected false`);
      if (b.speaker_no_manual_stop !== false) failures.push(`URL body speaker_no_manual_stop = ${JSON.stringify(b.speaker_no_manual_stop)}, expected false`);
      if (b.transcript !== false) failures.push(`URL body transcript = ${JSON.stringify(b.transcript)}, expected false`);
    }

    // The form state itself is untouched by the boundary rule: after a failed
    // submit the user turns transcript back on and finds the prompt selected.
    // (A successful submit resets the form, so check on a fresh selection.)
    await page.click("#prompt-select .prompt-select-toggle", { force: true }).catch(() => {});
    await page.waitForTimeout(100);
    await page.keyboard.press("Escape");
    await page.check('#prompt-select input[type="checkbox"] >> nth=0', { force: true });
    await page.evaluate(() => {
      const t = document.getElementById("transcript");
      t.checked = false;
      t.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const keptOff = await page.evaluate(() => getSelectedPrompts());
    await page.evaluate(() => {
      const t = document.getElementById("transcript");
      t.checked = true;
      t.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const keptOn = await page.evaluate(() => getSelectedPrompts());
    if (keptOff.length !== 1 || keptOn.length !== 1)
      failures.push(`toggling transcript changed the prompt selection: off=${JSON.stringify(keptOff)} on=${JSON.stringify(keptOn)}`);

    // File upload, single-shot: the multipart `prompts` field.
    await page.evaluate(() => {
      const t = document.getElementById("transcript");
      t.checked = false;
      t.dispatchEvent(new Event("change", { bubbles: true }));
      document.getElementById("diarize").checked = true;
      const r = document.getElementById("source-type-file");
      r.checked = true;
      r.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await page.waitForTimeout(150);
    await page.setInputFiles("#file-input", { name: "clip.mp4", mimeType: "video/mp4", buffer: Buffer.from("0123456789") });
    await page.click("#submit-btn", { force: true });
    await page.waitForTimeout(500);
    const fd = await page.evaluate(() => window.__fd);
    if (fd.prompts !== "[]") failures.push(`upload prompts field = ${JSON.stringify(fd.prompts)}, expected "[]"`);
    if (fd.diarize !== "false") failures.push(`upload diarize field = ${JSON.stringify(fd.diarize)}, expected "false"`);
    if (fd.transcript !== "false") failures.push(`upload transcript field = ${JSON.stringify(fd.transcript)}, expected "false"`);
    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
