// vts-j7f6: "Don't stop for review" goes to the server with a file upload, as it
// does with a link, on all three upload paths.
import { startStubServer, launch, openPage, openTaskSettings } from "../harness.mjs";

export const name = "upload-speaker-stop";

const HUGE = 52428800;
const PATHS = [
  { label: "single-shot", url: "**/api/tasks/upload", files: 1, threshold: HUGE },
  { label: "chunked", url: "**/api/uploads/init", files: 1, threshold: 1 },
  { label: "set", url: "**/api/uploads/init", files: 2, threshold: HUGE },
];

// The value in a multipart or a JSON body, as a string; null when not sent.
function sentFlag(request) {
  const body = request.postData() || "";
  const found = body.match(/name="speaker_no_manual_stop"\r\n\r\n(\w+)/)
    || body.match(/"speaker_no_manual_stop":\s*(\w+)/);
  return found ? found[1] : null;
}

async function submit(browser, { url, files, threshold }, keepDiarize) {
  const { server, baseUrl } = await startStubServer({
    "/api/uploads/config": {
      chunked_threshold_bytes: threshold, chunk_bytes: 8388608, max_upload_bytes: 2147483648,
    },
  });
  try {
    const { page } = await openPage(browser, baseUrl, { width: 1100, height: 900 });
    await openTaskSettings(page);
    let flag;
    const sent = new Promise((resolve) => { flag = resolve; });
    await page.route(url, async (route) => {
      flag(sentFlag(route.request()));
      // The body is all this needs: end the upload here.
      await route.fulfill({ status: 422, contentType: "application/json", body: '{"detail":"stub"}' });
    });
    await page.click("label:has(#source-type-file)");
    await page.setInputFiles("#file-input", ["a.mp3", "b.mp3"].slice(0, files).map(
      (n) => ({ name: n, mimeType: "audio/mpeg", buffer: Buffer.alloc(100, 1) }),
    ));
    await page.click("#diarize-pill");
    await page.click("#speaker-no-manual-stop-pill");
    // Unticking "Speakers" leaves the box ticked but dimmed.
    if (!keepDiarize) await page.click("#diarize-pill");
    await page.click("#submit-btn");
    const result = await Promise.race([
      sent, page.waitForTimeout(5000).then(() => "no request"),
    ]);
    await page.close();
    return result;
  } finally {
    server.close();
  }
}

export async function run() {
  const failures = [];
  const browser = await launch();
  try {
    for (const path of PATHS) {
      for (const [keepDiarize, expected] of [[true, "true"], [false, "false"]]) {
        const got = await submit(browser, path, keepDiarize);
        if (got !== expected) {
          failures.push(
            `${path.label} upload, speakers ${keepDiarize ? "on" : "off"}: `
            + `speaker_no_manual_stop sent as ${got}, expected ${expected}`,
          );
        }
      }
    }
  } finally {
    await browser.close();
  }
  return failures;
}
