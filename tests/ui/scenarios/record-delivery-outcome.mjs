// The recording page on a run's deliveries that did not (yet) arrive
// (vts-zhg6):
//  a. A failed one is told under the header without opening any tab, names the
//     destination and the reason, and offers "Try again".
//  b. About processing lists every delivery with its state and, where there is
//     something to say, a sentence; never the adapter's text.
//  c. "Try again" (reached with the keyboard) posts the retry for that
//     delivery; the row and the notice follow, and focus stays on the row.
//  d. A later delivery to the same destination settles the earlier failure.
//  e. One waiting for its adapter is not a failure: no notice, no button.
//  f. A javascript: address from an adapter is no link.
//  g. German and Russian, 375 px: nothing scrolls sideways.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { silentWav, recording, recordApi } from "../record-media-fixture.mjs";
import { json, readJson, taskOf } from "../journey-kit.mjs";

export const name = "record-delivery-outcome";

const REC_ID = "0d0d0d0d-aaaa-4000-8000-000000000001";
const RUN = "0d0d0d0d-aaaa-4000-8000-0000000000a1";
const LATER = "0d0d0d0d-aaaa-4000-8000-0000000000a2";
const TITLE = "Board call";

const delivery = (target_id, target_name, state, extra = {}) => ({
  id: `del-${target_id}-${state}`, target_id, target_name, state, variant: "summary",
  error_code: null, external_url: null, retryable: false, ...extra,
});
const FAILED = delivery("d1", "Notes app", "failed", { error_code: "unauthorized", retryable: true });
const ALL = [
  FAILED,
  delivery("d2", "Team share", "waiting"),
  delivery("d3", "Wiki", "retrying", { error_code: "unreachable" }),
  delivery("d4", "Archive", "delivered", { external_url: "javascript:alert(1)" }),
  delivery(null, null, "failed", { error_code: "unknown" }),
  delivery("d5", "Home wiki", "retrying", { error_code: "not_allowed" }),
];
const runOf = (id, deliveries) => taskOf(id, REC_ID, "completed", { deliveries });

async function startServer(runs) {
  const s = { runs, retries: [] };
  const rec = recording(REC_ID, { source_task_id: runs[0].id, title: TITLE, has_media: true, seen_at: "2026-12-22T11:00:00Z" });
  const api = recordApi([rec], { [REC_ID]: [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "Final." }] }] });
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(5) },
    async onRequest(req, res, { path }) {
      const retry = /^\/api\/tasks\/([^/]+)\/deliveries\/retry$/.exec(path);
      if (req.method === "POST" && retry) {
        const body = await readJson(req);
        s.retries.push([retry[1], body]);
        s.runs = s.runs.map((run) => ({
          ...run,
          deliveries: run.deliveries.map((d) => (run.id === retry[1] && d.id === body.delivery_id
            ? { ...d, state: "retrying", retryable: false } : d)),
        }));
        return json(res, { reset: 1 });
      }
      if (req.method !== "GET") return false;
      if (path === `/api/recordings/${REC_ID}`) return json(res, rec);
      if (path === `/api/recordings/${REC_ID}/runs`) return json(res, s.runs);
      const task = s.runs.find((r) => path === `/api/tasks/${r.id}`);
      if (task) return json(res, task);
      if (path.endsWith("/log")) return json(res, "log");
      return false;
    },
  });
  return { stub, s };
}

const rowsOf = (page) => page.locator("#record-panel-processing .about-delivery").evaluateAll((els) => els.map((e) => [
  ".about-delivery-name", ".about-delivery-state", ".about-delivery-hint",
].map((c) => e.querySelector(c)?.textContent || "").join(" | ")));

async function waitFor(read, want, ms = 5000) {
  const end = Date.now() + ms;
  let got = await read();
  while (JSON.stringify(got) !== JSON.stringify(want) && Date.now() < end) {
    await new Promise((r) => setTimeout(r, 50));
    got = await read();
  }
  return got;
}

const noticeOf = (page) => page.evaluate(() => {
  const el = document.getElementById("record-notice");
  if (el.hidden) return null;
  const button = el.querySelector(".record-notice-action");
  return [el.querySelector(".record-notice-title").textContent, el.querySelector(".record-notice-detail").textContent,
    button.hidden ? null : button.textContent.trim()];
});

async function walk(browser, width) {
  const failures = [];
  const fail = (msg) => failures.push(`${width}px: ${msg}`);
  const eq = (got, want, what) => {
    if (JSON.stringify(got) !== JSON.stringify(want)) fail(`${what}: ${JSON.stringify(got)}`);
  };
  const { stub, s } = await startServer([runOf(RUN, ALL)]);
  try {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`, { viewport: { width, height: 800 } });
    const notice = ["Not delivered to “Notes app”.", "Could not authenticate — check the token.", "Retry"];
    eq(await waitFor(() => noticeOf(page), notice), notice, "the notice for a failed delivery");

    await page.getByRole("tab", { name: "About processing" }).click();
    const rows = [
      "Notes app | Not delivered | Could not authenticate — check the token.",
      "Team share | Waiting | The service for this destination is not installed right now. The result is sent once it is back.",
      "Wiki | Trying again | The last try failed: Host not found, or nothing is listening there.",
      "Archive | Delivered | ",
      "A deleted destination | Not delivered | Sending did not work. Check the destination under “Manage delivery”.",
      "Home wiki | Trying again | The last try failed: This server does not allow deliveries to private addresses.",
    ];
    eq(await waitFor(() => rowsOf(page), rows), rows, "the run's deliveries");
    const panel = page.locator("#record-panel-processing");
    eq(await panel.locator(".about-delivery-link:visible").count(), 0, "links to a javascript: address");
    eq(await panel.locator(".about-delivery-retry:visible").count(), 1, "'Try again' buttons");

    const retry = panel.getByRole("button", { name: "Retry sending to “Notes app”" });
    await retry.focus({ timeout: 2000 }).catch(() => fail("no 'Retry' named for its destination"));
    await page.keyboard.press("Enter");
    const after = ["Notes app | Trying again | The last try failed: Could not authenticate — check the token.", ...rows.slice(1)];
    eq(await waitFor(() => rowsOf(page), after), after, "after the retry");
    eq(s.retries, [[RUN, { delivery_id: FAILED.id }]], "the retry requests");
    eq(await noticeOf(page), null, "the notice after the retry");
    eq(await page.evaluate(() => document.activeElement?.querySelector?.(".about-delivery-name")?.textContent), "Notes app", "where focus is after the retry");

    // The notice quotes the destination as the language does.
    s.runs = [runOf(RUN, ALL)];
    for (const [lang, tab, state, title] of [
      ["de", "Zur Verarbeitung", "Zugestellt", "Nicht zugestellt an „Notes app“."],
      ["ru", "Об обработке", "Доставлено", "Не доставлено: «Notes app»."],
    ]) {
      await page.evaluate((l) => { localStorage.setItem("vts_locale", l); }, lang);
      await page.reload();
      await page.getByRole("tab", { name: tab }).click();
      await page.waitForFunction((want) => [...document.querySelectorAll(".about-delivery-state")].some((e) => e.textContent === want), state, { timeout: 5000 })
        .catch(() => fail(`${lang}: no delivery reads ${state}`));
      eq((await noticeOf(page))?.[0], title, `${lang}: the notice`);
      eq(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, `${lang}: the page does not scroll sideways`);
    }
    if (errors.length) fail("JS errors: " + JSON.stringify(errors));
    await page.close();
  } finally {
    stub.close();
  }
  return failures;
}

// Both results failed on their way to one destination; a later run delivered
// the summary. Only the raw text is still missing there, so only it is sent
// again, from the notice and from its row.
async function onlyWhatIsMissing(browser) {
  const failures = [];
  const raw = { ...FAILED, id: "del-raw", variant: "raw" };
  const runs = [runOf(LATER, [delivery("d1", "Notes app", "delivered")]), runOf(RUN, [FAILED, raw])];
  const places = {
    notice: (page) => page.locator("#record-notice .record-notice-action"),
    row: async (page) => {
      await page.getByRole("tab", { name: "About processing" }).click();
      await page.locator(`details.record-run[data-task-id="${RUN}"] > summary`).click();
      return page.locator('.about-delivery[data-id="del-raw"] .about-delivery-retry');
    },
  };
  for (const [place, find] of Object.entries(places)) {
    const { stub, s } = await startServer(runs);
    try {
      const { page } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`);
      await (await find(page)).click({ timeout: 5000 });
      await waitFor(() => s.retries.length, 1);
      const got = JSON.stringify(s.retries);
      if (got !== JSON.stringify([[RUN, { delivery_id: raw.id }]])) failures.push(`${place}: Retry for the raw text asked for ${got}`);
      await page.close();
    } catch (err) {
      failures.push(`${place}: ${String(err).split("\n")[0]}`);
    } finally {
      stub.close();
    }
  }
  return failures;
}

async function notices(browser) {
  const failures = [];
  const two = [FAILED, { ...delivery("d1", "Notes app", "delivered"), variant: "raw" }];
  const { stub: both } = await startServer([runOf(RUN, two)]);
  try {
    const { page } = await openRecordPage(browser, `${both.baseUrl}/r/${REC_ID}`);
    const title = "Not delivered to “Notes app”.";
    const got = await waitFor(async () => (await noticeOf(page))?.[0] ?? null, title);
    if (got !== title) failures.push(`another result's arrival hides a failure: ${JSON.stringify(got)}`);
    await page.close();
  } finally {
    both.close();
  }
  const cases = [
    ["a later delivery settles the failure", [runOf(LATER, [delivery("d1", "Notes app", "delivered")]), runOf(RUN, [FAILED])]],
    ["waiting for the adapter is no failure", [runOf(RUN, [delivery("d2", "Team share", "waiting")])]],
  ];
  for (const [what, runs] of cases) {
    const { stub } = await startServer(runs);
    try {
      const { page } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC_ID}`);
      await page.getByRole("tab", { name: "About processing" }).click();
      await page.locator(".about-delivery").first().waitFor({ state: "attached", timeout: 5000 })
        .catch(() => failures.push(`${what}: no delivery is listed`));
      const got = await noticeOf(page);
      if (got) failures.push(`${what}: a notice shows ${JSON.stringify(got)}`);
      await page.close();
    } finally {
      stub.close();
    }
  }
  return failures;
}

export async function run() {
  const browser = await launch();
  const failures = [];
  try {
    for (const width of [1100, 375]) failures.push(...(await walk(browser, width)));
    failures.push(...(await onlyWhatIsMissing(browser)));
    failures.push(...(await notices(browser)));
  } finally {
    await browser.close();
  }
  return failures;
}
