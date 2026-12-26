// A voice sample's recording name stays readable on a phone (vts-9q0k). The row
// held play, name, duration and delete on one line, and the fixed parts left
// the name, the only flexible one, with no width at all.
import { startStubServer, launch, openFromHeaderMenu, clickReal, settled } from "../harness.mjs";

export const name = "sample-name-on-phone";

const MIN_NAME_WIDTH = 120;

export async function run() {
  const { server, baseUrl } = await startStubServer({
    "/api/speakers": [{ id: "s1", name: "Vasya", sample_count: 1 }],
    "/api/speakers/s1/samples": [{
      id: "sa", duration_sec: 125, source_task_id: null,
      source_recording_id: "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa",
      source_recording_title: "Quarterly planning call with the whole platform team",
      source_recording_url: null,
      source_recorded_at: "2026-11-20T09:30:00Z", created_at: "2026-11-20T10:00:00Z",
    }],
  });
  const browser = await launch();
  const failures = [];
  try {
    for (const [width, locale] of [[360, "de"], [360, "ru"], [320, "de"], [320, "ru"]]) {
      const page = await browser.newPage({ viewport: { width, height: 800 } });
      await page.addInitScript((l) => localStorage.setItem("vts_locale", l), locale);
      await page.goto(baseUrl, { waitUntil: "networkidle" });
      await openFromHeaderMenu(page, "#speaker-registry-btn");
      await clickReal(page, '#speaker-list .speaker-row[data-speaker-id="s1"]');
      // Attached, not visible: a zero-width name counts as hidden.
      await page.waitForSelector(".sample-row-name", { state: "attached", timeout: 5000 });
      await page.evaluate(() => document.fonts.ready);
      await settled(page);
      const got = await page.$eval(".sample-row-name", (el) => el.getBoundingClientRect().width);
      if (got < MIN_NAME_WIDTH) {
        failures.push(`${width}px ${locale}: the sample name is ${got.toFixed(1)}px wide, needs ${MIN_NAME_WIDTH}`);
      }
      await page.close();
    }
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
