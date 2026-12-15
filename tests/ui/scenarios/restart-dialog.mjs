// Verifies: closed restart dialog is hidden (not leaking onto the page);
// it opens from the recording page's ⋮ menu ("Apply a prompt…" — the task
// card's restart sub-menu left the list with the cards, vts-6ybt); it closes
// via the X button. This is the exact
// regression class that shipped (display:flex overrode closed <dialog> display:none).
import { launch, isVisible, dialogOpen, clickReal, screenshot } from "../harness.mjs";
import { startFinishedRecording, openFinished, openRecordMenu } from "../record-page-stub.mjs";

export const name = "restart-dialog";

export async function run() {
  const { stub, url } = await startFinishedRecording({
    api: {
      "/api/presets": [
        { source: "system", id: "default", name: "Default", editable: false,
          options: { language: null, audio_only: false, transcript: true,
                     prompts: [{ source: "system", id: "summary" }] } },
        { source: "user", id: "p1", name: "Memo preset", editable: true,
          options: { language: null, audio_only: false, transcript: true,
                     prompts: [{ source: "user", id: "u1" }] } },
      ],
      "/api/me/default_preset": { source: "system", id: "default" },
    },
  });
  const browser = await launch();
  const failures = [];
  try {
    const { page, errors, ready } = await openFinished(browser, url, { viewport: { width: 1100, height: 1000 } });
    if (!ready) failures.push("the recording page never came up");

    // CLOSED STATE (the critical assertion): the dialog must be hidden before any open.
    if (await isVisible(page, "#restart-final-dialog")) {
      failures.push("closed restart dialog is VISIBLE (should be display:none)");
    }

    if (!(await openRecordMenu(page))) {
      failures.push("the ⋮ menu did not open");
    } else {
      const applyBtn = '#record-actions .btn-menu.open [data-action="apply"]';
      if (!(await page.$(applyBtn))) {
        failures.push('no "Apply a prompt…" entry in the ⋮ menu');
      } else {
        await clickReal(page, applyBtn);
        await page.waitForFunction(() => document.getElementById("restart-final-dialog")?.open, null, { timeout: 3000 })
          .then(() => true, () => false);

        if (!(await dialogOpen(page, "restart-final-dialog"))) {
          failures.push("restart dialog did not open from the menu");
        } else {
          await screenshot(page, "restart-dialog-open");

          // Preset dropdown present and neutral by default
          const presetVal = await page.evaluate(() => {
            const el = document.getElementById("restart-final-preset");
            return el ? el.value : "__missing__";
          });
          if (presetVal !== "") failures.push(`restart preset dropdown not neutral on open (got ${JSON.stringify(presetVal)})`);

          // Selecting the user preset applies its prompts to the multiselect
          const applied = await page.evaluate(() => {
            const el = document.getElementById("restart-final-preset");
            el.value = "user:p1";
            el.dispatchEvent(new Event("change", { bubbles: true }));
            const checked = [...document.querySelectorAll('#restart-final-select input[type="checkbox"]:checked')]
              .map((c) => `${c.dataset.source}:${c.dataset.id}`);
            return checked;
          });
          if (!(applied.length === 1 && applied[0] === "user:u1")) {
            failures.push(`preset apply did not set prompts to [user:u1] (got ${JSON.stringify(applied)})`);
          }

          // CLOSE via the X button — must actually close.
          await clickReal(page, "#restart-final-close-btn");
          await page.waitForTimeout(200);
          if (await dialogOpen(page, "restart-final-dialog")) {
            failures.push("restart dialog did NOT close via the X button");
          }
          // And after closing, it must be hidden again.
          if (await isVisible(page, "#restart-final-dialog")) {
            failures.push("restart dialog visible after close");
          }
        }
      }
    }

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
