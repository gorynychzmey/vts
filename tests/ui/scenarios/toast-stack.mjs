// A second toast within the first one's six seconds must not swallow it
// (vts-6ybt): the lines stack, each goes after its own six seconds, and the
// same text shown again is one line with a fresh timer. A line with the key of
// one still shown replaces it.
import { startStubServer, launch, openPage } from "../harness.mjs";

export const name = "toast-stack";

const lines = (page) => page.evaluate(() => {
  const el = document.getElementById("app-toast");
  return {
    shown: !el.hidden && el.matches(":popover-open"),
    lines: Array.from(el.querySelectorAll(".app-toast-line")).map((n) => n.textContent),
  };
});

export async function run() {
  const { server, baseUrl } = await startStubServer();
  const browser = await launch();
  const failures = [];
  const fail = (m) => failures.push(m);
  const expect = async (page, want, label) => {
    const ok = await page.waitForFunction((w) => {
      const el = document.getElementById("app-toast");
      const got = Array.from(el.querySelectorAll(".app-toast-line")).map((n) => n.textContent);
      return JSON.stringify(got) === JSON.stringify(w) && (w.length === 0 ? el.hidden : !el.hidden && el.matches(":popover-open"));
    }, want, { timeout: 3000 }).then(() => true, () => false);
    if (!ok) fail(`${label}: ${JSON.stringify(await lines(page))}, expected ${JSON.stringify(want)}`);
  };
  try {
    const { page, errors } = await openPage(browser, baseUrl);
    await page.clock.install();
    await page.evaluate(() => showToast("first"));
    await page.clock.runFor(3000);
    await page.evaluate(() => showToast("second"));
    await expect(page, ["first", "second"], "two toasts within 6 s");
    await page.clock.runFor(3100);
    await expect(page, ["second"], "the first goes after its own 6 s");
    await page.evaluate(() => showToast("second"));
    await expect(page, ["second"], "the same text is one line");
    await page.clock.runFor(5000);
    await expect(page, ["second"], "the repeated text got a fresh timer");
    await page.clock.runFor(1100);
    await expect(page, [], "all gone");
    // A line that answers an earlier one of the same key takes its place.
    await page.evaluate(() => { showToast("waits", { key: "run-1" }); showToast("other"); });
    await page.clock.runFor(4000);
    await page.evaluate(() => showToast("refused", { key: "run-1" }));
    await expect(page, ["refused", "other"], "the answer takes the place of what it answers");
    await page.clock.runFor(2100);
    await expect(page, ["refused"], "with a fresh timer");
    await page.clock.runFor(4000);
    await expect(page, [], "all gone again");
    if (errors.length) fail(`errors: ${errors.join("; ")}`);
    await page.close();
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
