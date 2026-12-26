// A recording announced while the "New recordings" banner is loading the ones
// before it stays announced: that load does not hold it (vts-li5u). The next
// click brings it.
import { launch } from "../harness.mjs";
import {
  recording, startLibraryLiveServer, waitUntil, openLibrary,
} from "../library-live-stub.mjs";

export const name = "library-banner-during-load";

const rec = (n) => `aaaaaaaa-0000-0000-0000-${String(n).padStart(12, "0")}`;
const run_ = (n) => `bbbbbbbb-0000-0000-0000-${String(n).padStart(12, "0")}`;
const listed = (n) => recording(rec(n), run_(n), `2026-08-20T${10 + n}:00:00Z`, `talk-${n}`);

export async function run() {
  const failures = [];
  const library = [listed(1)];
  let release = null;
  let hold = false;
  const holdAnswer = async (p) => {
    if (!hold || !p.get("after_ts")) return;
    hold = false;
    await new Promise((r) => { release = r; });
  };
  const { server, baseUrl, emit, connected } = await startLibraryLiveServer(library, { holdAnswer });
  const browser = await launch();
  try {
    const { page, errors } = await openLibrary(browser, baseUrl);
    const rowsAre = async (label, want) => {
      const ok = await page.waitForFunction(
        (w) => JSON.stringify([...document.querySelectorAll("#library-list .task")].map((el) => el.dataset.recordingId)) === w,
        JSON.stringify(want.map(rec)), { timeout: 4000 },
      ).then(() => true, () => false);
      if (!ok) {
        const seen = await page.$$eval("#library-list .task", (els) => els.map((el) => Number(el.dataset.recordingId.slice(-12))));
        failures.push(`${label}: the library shows ${JSON.stringify(seen)}, expected ${JSON.stringify(want)}`);
      }
    };
    // The banner's count, null when it is hidden.
    const bannerIs = async (label, want) => {
      const read = () => {
        const b = document.getElementById("new-recordings-banner");
        return b.hidden ? null : document.getElementById("new-recordings-count").textContent;
      };
      const end = Date.now() + 4000;
      let seen = await page.evaluate(read);
      while (seen !== want && Date.now() < end) {
        await page.waitForTimeout(50);
        seen = await page.evaluate(read);
      }
      if (seen !== want) failures.push(`${label}: the banner reads ${JSON.stringify(seen)}, expected ${JSON.stringify(want)}`);
    };

    await rowsAre("at first", [1]);
    if (!(await waitUntil(connected, 5000))) {
      failures.push("setup: the page never opened the SSE stream");
      return failures;
    }
    library.push(listed(2));
    emit("task_status", { task_id: run_(2), data: { status: "completed" } });
    await bannerIs("one announced", "(1)");

    hold = true;
    await page.click("#new-recordings-banner");
    if (!(await waitUntil(() => Boolean(release), 4000))) {
      failures.push("the banner's click loaded nothing");
      return failures;
    }
    library.push(listed(3));
    emit("task_status", { task_id: run_(3), data: { status: "completed" } });
    await bannerIs("another during the load", "(2)");
    release();
    await rowsAre("after the load", [2, 1]);
    await bannerIs("after the load", "(1)");
    await page.click("#new-recordings-banner");
    await rowsAre("after the second click", [3, 2, 1]);
    await bannerIs("after the second click", null);
    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } catch (err) {
    failures.push(`threw: ${err.message.split("\n")[0]}`);
  } finally {
    release?.();
    await browser.close();
    server.closeAllConnections?.();
    server.close();
  }
  return failures;
}
