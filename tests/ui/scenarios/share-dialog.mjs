// vts-qv6l / VOS-127: sharing a result.
//
// The dialog asks ONE question — which artifact — and hands it to the OS share
// sheet as a FILE. There is no "via Telegram / WhatsApp / mail" axis on purpose:
// navigator.share({files}) opens the system sheet where the user picks the app,
// and t.me/wa.me/mailto take text in a URL and cannot carry a file (transcripts
// run 83-159 KB on prod).
//
// Both branches are asserted, because the fallback is the one users on desktop
// will actually hit:
//   - a browser that CAN share files gets navigator.share({files}) with a real
//     File, and no download;
//   - a browser that CANNOT gets a download, and is told so BEFORE pressing
//     Share rather than being surprised afterwards.
import { launch, isVisible } from "../harness.mjs";
import { RECORDING_ID, startFinishedRecording, openFinished } from "../record-page-stub.mjs";

export const name = "share-dialog";

const PROMPT_ID = "u1";

// Replace navigator.share/canShare before the app runs, and record the calls.
// Runs as an init script; `ok: false` models a desktop browser without file
// sharing.
function shareSpy(ok) {
  {
    window.__shareCalls = [];
    window.__downloads = [];
    Object.defineProperty(navigator, "canShare", {
      configurable: true,
      value: () => ok,
    });
    Object.defineProperty(navigator, "share", {
      configurable: true,
      value: async (data) => {
        const files = (data && data.files) || [];
        window.__shareCalls.push({
          title: data && data.title,
          files: files.map((f) => ({ name: f.name, type: f.type, size: f.size })),
        });
      },
    });
    // Downloads go through an <a download>.click(); record instead of navigating.
    const nativeClick = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function patched() {
      if (this.hasAttribute("download")) {
        window.__downloads.push(this.getAttribute("download"));
        return;
      }
      return nativeClick.apply(this, arguments);
    };
  }
}

// Share is on the recording page (the task card's Share button left the list
// with the cards, vts-6ybt).
async function openShareDialog(page) {
  await page.click("#record-actions .record-share-btn");
  await page.waitForFunction(
    () => document.getElementById("share-dialog")?.open === true,
    null,
    { timeout: 5000 },
  );
}

function recordingSetup() {
  return {
    recordingOverrides: {
      has_redacted: true,
      prompt_results: [{ source: "user", id: PROMPT_ID, name: "Memo", status: "completed" }],
    },
    api: {
      "/api/prompts": [{ source: "user", id: PROMPT_ID, name: "Memo", editable: true }],
      [`/api/recordings/${RECORDING_ID}/text/redacted`]: "redacted text",
      [`/api/recordings/${RECORDING_ID}/results/user/${PROMPT_ID}`]: "memo body",
    },
  };
}

export async function run() {
  const failures = [];

  // ---- Branch 1: the browser CAN share files.
  {
    const { stub, url } = await startFinishedRecording(recordingSetup());
    const browser = await launch();
    try {
      const { page, errors, ready } = await openFinished(browser, url, { init: shareSpy, initArg: true });
      if (!ready) failures.push("the recording page never came up");
      await openShareDialog(page);

      // The dialog offers the artifacts, and NOT the log (diagnostics, not a
      // result a person is shared).
      const labels = await page.$$eval("#share-options .share-option span",
        (els) => els.map((e) => (e.textContent || "").trim()));
      if (labels.length < 2) {
        failures.push(`share dialog listed too few options: ${JSON.stringify(labels)}`);
      }
      if (labels.some((l) => /^log$/i.test(l))) {
        failures.push(`the log is offered as a share option: ${JSON.stringify(labels)}`);
      }
      if (!labels.some((l) => /memo/i.test(l))) {
        failures.push(`the user prompt's result is missing from the options: ${JSON.stringify(labels)}`);
      }

      // No axis of messenger buttons — that choice belongs to the system sheet.
      const svcButtons = await page.$$eval("#share-dialog button",
        (els) => els.map((e) => (e.textContent || "").trim()).join(" "));
      if (/telegram|whatsapp/i.test(svcButtons)) {
        failures.push("the dialog offers per-service buttons, which cannot carry a file");
      }

      // The download note must be hidden when real sharing is available.
      if (await isVisible(page, "#share-note")) {
        failures.push("download fallback note is shown even though the browser can share files");
      }

      await page.click("#share-submit-btn");
      await page.waitForFunction(() => (window.__shareCalls || []).length > 0, null, { timeout: 5000 })
        .catch(() => {});
      const calls = await page.evaluate(() => window.__shareCalls || []);
      const downloads = await page.evaluate(() => window.__downloads || []);
      if (!calls.length) {
        failures.push("pressing Share did not call navigator.share");
      } else {
        const f = calls[0].files[0];
        if (!f) {
          failures.push(`navigator.share was called without a file: ${JSON.stringify(calls[0])}`);
        } else if (!f.size) {
          failures.push("the shared file is empty");
        }
      }
      if (downloads.length) {
        failures.push(`fell back to a download even though sharing succeeded: ${JSON.stringify(downloads)}`);
      }
      // The dialog closes once the artifact has been handed off.
      const stillOpen = await page.evaluate(() => document.getElementById("share-dialog")?.open === true);
      if (stillOpen) failures.push("share dialog stayed open after sharing");

      if (errors.length) failures.push("JS errors (share branch): " + JSON.stringify(errors));
    } finally {
      await browser.close();
      stub.close();
    }
  }

  // ---- Branch 2: the browser CANNOT share files (typical desktop).
  {
    const { stub, url } = await startFinishedRecording(recordingSetup());
    const browser = await launch();
    try {
      const { page, errors, ready } = await openFinished(browser, url, { init: shareSpy, initArg: false });
      if (!ready) failures.push("the recording page never came up");
      await openShareDialog(page);

      // Told BEFORE pressing Share, not surprised after.
      if (!(await isVisible(page, "#share-note"))) {
        failures.push("no download-fallback note on a browser that cannot share files");
      }

      await page.click("#share-submit-btn");
      await page.waitForFunction(() => (window.__downloads || []).length > 0, null, { timeout: 5000 })
        .catch(() => {});
      const downloads = await page.evaluate(() => window.__downloads || []);
      const calls = await page.evaluate(() => window.__shareCalls || []);
      if (!downloads.length) {
        failures.push("no download fallback where file sharing is unsupported");
      }
      if (calls.length) {
        failures.push("navigator.share was called even though canShare({files}) said no");
      }

      if (errors.length) failures.push("JS errors (fallback branch): " + JSON.stringify(errors));
    } finally {
      await browser.close();
      stub.close();
    }
  }

  return failures;
}
