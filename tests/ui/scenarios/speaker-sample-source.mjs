// A voice sample names the recording it came from (vts-pfdy). Two fragments of
// one person used to read "from task…" and looked like duplicates; each row now
// shows its recording's name and date, linking to /r/<id> in a new tab, with
// the full name in a tooltip only when the row cut it short, and says so when
// the recording was deleted (the sample stays in the profile).
import { startStubServer, launch, openPage, dialogOpen, clickReal, openFromHeaderMenu } from "../harness.mjs";

export const name = "speaker-sample-source";

const REC_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa";
const REC_B = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb";
const LONG_TITLE = "Quarterly planning call with the whole platform team and the invited contractors, part two of three";

const SAMPLES = [
  { id: "sa", duration_sec: 5, source_task_id: null, source_recording_id: REC_A,
    source_recording_title: "Звонок Насти", source_recording_url: "file://x.m4a",
    source_recorded_at: "2026-10-16T09:30:00Z", created_at: "2026-10-16T10:00:00Z" },
  { id: "sb", duration_sec: 4, source_task_id: null, source_recording_id: REC_B,
    source_recording_title: LONG_TITLE, source_recording_url: null,
    source_recorded_at: "2026-11-20T09:30:00Z", created_at: "2026-11-20T10:00:00Z" },
  { id: "sc", duration_sec: 3, source_task_id: null, source_recording_id: null,
    source_recording_title: null, source_recording_url: null,
    source_recorded_at: null, created_at: "2026-11-21T10:00:00Z" },
  { id: "sd", duration_sec: 2, source_task_id: null, source_recording_id: "cccccccc-3333-4333-8333-cccccccccccc",
    source_recording_title: null, source_recording_url: "file://19.05.2026 22.10.m4a",
    source_recorded_at: "2026-05-19T20:10:00Z", created_at: "2026-11-22T10:00:00Z" },
];

export async function run() {
  const { server, baseUrl } = await startStubServer({
    "/api/speakers": [{ id: "s1", name: "Vasya", sample_count: 4 }],
    "/api/speakers/s1/samples": SAMPLES,
  });
  const browser = await launch();
  const failures = [];
  try {
    const { page } = await openPage(browser, baseUrl);
    // Narrow viewport so the long title is cut by the row.
    await page.setViewportSize({ width: 560, height: 800 });
    await openFromHeaderMenu(page, "#speaker-registry-btn");
    await page.waitForTimeout(250);
    if (!(await dialogOpen(page, "speaker-registry-dialog"))) return ["registry dialog did not open"];
    await clickReal(page, '#speaker-list .speaker-row[data-speaker-id="s1"]');
    await page.waitForTimeout(300);

    const rows = await page.$$eval(".speaker-samples-list .sample-row-name", (els) =>
      els.map((el) => {
        const a = el.querySelector("a");
        return {
          text: a ? a.textContent : el.textContent.trim(),
          href: a ? a.getAttribute("href") : null,
          target: a ? a.target : null,
          rel: a ? a.rel : null,
          date: el.querySelector(".sample-row-date")?.textContent || null,
        };
      })
    );
    if (rows.length !== 4) return [`expected 4 rows, got ${rows.length}`];
    const [a, b, c, d] = rows;
    if (a.text !== "Звонок Насти" || a.href !== `/r/${REC_A}`) failures.push(`row A wrong: ${JSON.stringify(a)}`);
    if (b.text !== LONG_TITLE || b.href !== `/r/${REC_B}`) failures.push(`row B wrong: ${JSON.stringify(b)}`);
    if (a.text === b.text) failures.push("two different recordings must not read the same");
    for (const r of [a, b, d]) {
      if (r.target !== "_blank") failures.push(`link must open a new tab: ${JSON.stringify(r)}`);
      if (r.rel !== "opener") failures.push(`link rel must be opener: ${JSON.stringify(r)}`);
      if (!r.date) failures.push(`row shows no date: ${JSON.stringify(r)}`);
    }
    if (d.text !== "19.05.2026 22.10.m4a") failures.push(`untitled recording must be named from its file: ${JSON.stringify(d.text)}`);
    if (c.href !== null || c.text !== "source recording deleted") {
      failures.push(`deleted recording must read as such, no link: ${JSON.stringify(c)}`);
    }
    if (rows.some((r) => /from task/i.test(r.text))) failures.push("\"from task…\" must be gone");

    // Tooltip: the cut-off title gets one on hover, the short one does not.
    const tip = async (id) => {
      const sel = `.speaker-samples-list .sample-row:nth-child(${id}) .speaker-sample-source-link`;
      await page.hover(sel);
      return page.$eval(sel, (el) => ({ title: el.getAttribute("title"), cut: el.scrollWidth > el.clientWidth }));
    };
    const tb = await tip(2);
    if (!tb.cut) failures.push("test setup: the long title should be cut by the row");
    if (tb.title !== LONG_TITLE) failures.push(`cut title needs the full name as tooltip, got ${JSON.stringify(tb.title)}`);
    const ta = await tip(1);
    if (ta.title) failures.push(`a title that fits needs no tooltip, got ${JSON.stringify(ta.title)}`);

    // An admin acting as another user: the link opens as that user, like
    // every other recording link (vts-sfzf).
    const admin = await browser.newPage({ viewport: { width: 1100, height: 800 } });
    await admin.addInitScript(() => localStorage.setItem("vts_as_user", "other@example.com"));
    await admin.goto(baseUrl, { waitUntil: "networkidle" });
    await openFromHeaderMenu(admin, "#speaker-registry-btn");
    await clickReal(admin, '#speaker-list .speaker-row[data-speaker-id="s1"]');
    const asUser = await admin.waitForSelector(".speaker-samples-list .speaker-sample-source-link", { timeout: 5000 })
      .then((el) => el.getAttribute("href"));
    if (asUser !== `/r/${REC_A}?as_user=other%40example.com`) failures.push(`acting as another user the link is ${JSON.stringify(asUser)}`);
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
