// The recording page's tab strip (vts-0ze3): transcript, clean text, summary,
// one tab per prompt result, About processing (with runs only), and the tab
// remembered per recording.
//
//  1. A finished recording opens on the transcript; the strip is exactly
//     transcript, clean text, summary, the user prompt — the vendor summary
//     row in prompt_results does not get a second tab, and there is no
//     About processing without runs.
//  2. Summary renders as a document: a markdown "# H" is a heading inside
//     .record-prose, not a literal "#". VtsMarkdown renders "#" as <h2> (one
//     level down: the page's own title is above it), as in the MCP view. After a reload the page opens on the
//     summary again.
//  3. A deep link (?t= or #t=) opens the transcript whatever tab is
//     remembered, cites the sentence, and leaves the remembered tab alone.
//  4. A remembered prompt tab that is no longer in prompt_results falls back
//     to the transcript.
//  5. Storage that throws: the page opens on the transcript and switching
//     still works.
//  6. A hostile prompt name and result are shown as text: the name literally,
//     no new <img>, no javascript: link.
//  7. Switching tabs adds no history entries, and leaving the transcript and
//     coming back keeps its autoscroll on.
//  8. While the task runs, the clean text and summary tabs exist before their
//     results do and say when they appear; About processing shows the log.
//  9. The strip works by keyboard: arrows (wrapping), Home and End move
//     focus and open the tab they reach.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-tabs";

const REC_ID = "0d0d0d0d-2222-4222-8333-000000000001";
const EVIL_ID = "0d0d0d0d-2222-4222-8333-000000000002";
const RUN_ID = "0d0d0d0d-2222-4222-8333-000000000003";
const TASK_ID = "0d0d0d0d-2222-4222-8333-0000000000aa";
const VENDOR_ID = "5e5e5e5e-0000-4000-8000-000000000001";
const EVIL_NAME = "<img src=x onerror=alert(1)>";

function blocks() {
  const out = [];
  for (let b = 0; b < 20; b++) {
    const sentences = [];
    for (let s = 0; s < 2; s++) {
      const n = b * 2 + s;
      sentences.push({ start: n * 2, end: n * 2 + 2, text: `sentence ${n}` });
    }
    out.push({ label: `Speaker ${b % 2 + 1}`, sentences });
  }
  return out;
}

const done = (source, id, name) => ({ source, id, name, path: `${id}.md`, status: "completed" });

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const wav = silentWav(90);
  const api = recordApi(
    [
      recording(REC_ID, {
        has_summary: true, has_redacted: true, summary_ref: { source: "user", id: VENDOR_ID },
        prompt_results: [done("user", VENDOR_ID, "Summary"), done("user", "u1", "Memo")],
      }),
      recording(EVIL_ID, { prompt_results: [done("user", "evil", EVIL_NAME)] }),
      recording(RUN_ID, { source_task_id: TASK_ID, state: "processing", has_transcript: false }),
    ],
    { [REC_ID]: blocks(), [EVIL_ID]: blocks(), [RUN_ID]: [] },
  );
  // The vendor prompt as the backend serves it since vts-kujy: a user row
  // flagged is_system.
  api["/api/prompts"] = [
    { source: "user", id: VENDOR_ID, name: "Summary", is_system: true, editable: true },
    { source: "user", id: "u1", name: "Memo", editable: true },
  ];
  api["/api/status-config"] = { status_flags: { running: { is_active: true } } };
  api[`/api/recordings/${REC_ID}/text/summary`] = "# Heading\n\nThe body of the summary.\n\n" +
    "Set config_file_path, see https://ex.com/a_b_c, 2*3*4 = 24; **bold**, *it* and _too_.";
  api[`/api/recordings/${REC_ID}/text/redacted`] = "Clean text of the recording.";
  api[`/api/recordings/${REC_ID}/results/user/u1`] = "Memo body.";
  api[`/api/recordings/${EVIL_ID}/results/user/evil`] = "[x](javascript:alert(1))";
  api[`/api/tasks/${TASK_ID}`] = {
    id: TASK_ID, status: "running", options: { prompts: [{ source: "system", id: "summary" }] },
  };
  api[`/api/tasks/${TASK_ID}/log`] = "step one started";
  api[`/api/recordings/${RUN_ID}/runs`] = [api[`/api/tasks/${TASK_ID}`]];

  const stub = await startRecordServer({
    api,
    media: Object.fromEntries([REC_ID, EVIL_ID, RUN_ID].map((id) => [`/api/recordings/${id}/media`, wav])),
    onRequest: (req, res, { path }) => answerLookup(res, path),
  });
  const browser = await launch();

  const storageKey = (id) => `vts_record_tab:${id}`;

  async function open(url, { init, allowStatus, context } = {}) {
    let page, errors;
    if (context) {
      // A second page in the same context shares its localStorage (a reload).
      page = await context.newPage();
      errors = [];
      page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
      await page.goto(stub.baseUrl + url, { waitUntil: "load" });
    } else {
      ({ page, errors } = await openRecordPage(browser, stub.baseUrl + url, { init, allowStatus }));
    }
    const ready = await page.waitForFunction(() => {
      const strip = document.querySelector("#record-tabs");
      return strip && strip.querySelector(".tab-btn[aria-selected='true']");
    }, null, { timeout: 8000 }).then(() => true, () => false);
    if (!ready) fail(`${url}: the tab strip never came up with a selected tab`);
    return { page, errors };
  }

  const tabs = (page) => page.evaluate(() =>
    [...document.querySelectorAll("#record-tabs .tab-btn")].map((b) => b.dataset.tab));
  const activeTab = (page) => page.evaluate(() => {
    const b = document.querySelector("#record-tabs .tab-btn[aria-selected='true']");
    return b ? b.dataset.tab : null;
  });
  // The panels that are actually visible, by their tab name.
  const visiblePanels = (page) => page.evaluate(() =>
    [...document.querySelectorAll("#record-panels > .record-panel")]
      .filter((p) => p.offsetParent !== null || p.getClientRects().length)
      .map((p) => p.dataset.tab));
  const click = (page, tab) => page.click(`#record-tabs .tab-btn[data-tab="${tab}"]`, { timeout: 2000 })
    .catch(() => fail(`no "${tab}" tab to click`));
  const text = (page, sel) => page.textContent(sel, { timeout: 2000 }).catch(() => null);
  const waitText = (page, sel, text) => page.waitForFunction(([s, x]) => {
    const el = document.querySelector(s);
    return el && el.textContent.includes(x);
  }, [sel, text], { timeout: 4000 }).then(() => true, () => false);

  try {
    // 1 + 2: default, summary as a document, remembered across a reload.
    {
      const context = await browser.newContext({ viewport: { width: 1100, height: 700 } });
      const { page, errors } = await open(`/r/${REC_ID}`, { context });
      const strip = await tabs(page);
      const want = ["transcript", "redacted", "summary", "prompt_user-u1"];
      if (JSON.stringify(strip) !== JSON.stringify(want)) {
        fail(`finished recording: expected tabs ${JSON.stringify(want)}, got ${JSON.stringify(strip)}`);
      }
      if ((await activeTab(page)) !== "transcript") fail(`default tab: expected transcript, got ${await activeTab(page)}`);
      const shown = await visiblePanels(page);
      if (JSON.stringify(shown) !== '["transcript"]') fail(`default tab: expected only the transcript panel visible, got ${JSON.stringify(shown)}`);
      const label = await text(page, '#record-tabs .tab-btn[data-tab="prompt_user-u1"]');
      if (label !== "Memo") fail(`prompt tab label: expected "Memo", got ${JSON.stringify(label)}`);

      await click(page, "summary");
      await waitText(page, ".record-panel[data-tab='summary'] .record-prose", "Heading");
      const doc = await page.evaluate(() => {
        const prose = document.querySelector(".record-panel[data-tab='summary'] .record-prose");
        const h = prose && prose.querySelector("h2");
        const p = prose && prose.querySelector("p:last-child");
        return { h2: h ? h.textContent : null, hash: prose ? prose.textContent.includes("#") : null,
          intraword: p && { text: p.textContent,
            strong: Array.from(p.querySelectorAll("strong")).map((e) => e.textContent),
            em: Array.from(p.querySelectorAll("em")).map((e) => e.textContent) } };
      });
      // vts-4ht7: `_` and `*` inside a word or a number stay text.
      const wantIntraword = { text: "Set config_file_path, see https://ex.com/a_b_c, 2*3*4 = 24; bold, it and too.",
        strong: ["bold"], em: ["it", "too"] };
      if (JSON.stringify(doc.intraword) !== JSON.stringify(wantIntraword)) {
        fail(`summary: intraword _ and * must stay text: ${JSON.stringify(doc.intraword)}`);
      }
      if (doc.h2 !== "Heading" || doc.hash !== false) fail(`summary: expected an <h2> "Heading" and no literal "#", got ${JSON.stringify(doc)}`);
      if (JSON.stringify(await visiblePanels(page)) !== '["summary"]') fail(`summary: expected only the summary panel visible, got ${JSON.stringify(await visiblePanels(page))}`);
      const stored = await page.evaluate((k) => localStorage.getItem(k), storageKey(REC_ID));
      if (stored !== "summary") fail(`summary click: expected ${storageKey(REC_ID)}=summary, got ${JSON.stringify(stored)}`);

      await click(page, "redacted");
      if (!(await waitText(page, ".record-panel[data-tab='redacted'] pre", "Clean text of the recording."))) fail("clean text: the <pre> never showed the text");
      await click(page, "prompt_user-u1");
      if (!(await waitText(page, ".record-panel[data-tab='prompt_user-u1'] .record-prose", "Memo body."))) fail("prompt tab: the result never rendered");
      await click(page, "summary");
      if (errors.length) fail(`first visit: ${errors.join("; ")}`);
      await page.close();

      const again = await open(`/r/${REC_ID}`, { context });
      if ((await activeTab(again.page)) !== "summary") fail(`reload: expected the remembered summary tab, got ${await activeTab(again.page)}`);
      const heading = await waitText(again.page, ".record-panel[data-tab='summary'] .record-prose h2", "Heading");
      if (!heading) fail("reload: the summary did not render as a document");
      if (errors.length) fail(`reload: ${errors.join("; ")}`);

      // 3: a deep link wins over the remembered tab and does not overwrite it.
      for (const link of ["?t=4", "#t=4"]) {
        const deep = await open(`/r/${REC_ID}${link}`, { context });
        if ((await activeTab(deep.page)) !== "transcript") fail(`${link}: expected the transcript tab, got ${await activeTab(deep.page)}`);
        const cited = await deep.page.waitForFunction(() => {
          const c = document.querySelector(".cue.cited");
          return c ? c.textContent : null;
        }, null, { timeout: 4000 }).then((h) => h.jsonValue(), () => null);
        if (cited !== "sentence 2") fail(`${link}: expected "sentence 2" cited, got ${JSON.stringify(cited)}`);
        const kept = await deep.page.evaluate((k) => localStorage.getItem(k), storageKey(REC_ID));
        if (kept !== "summary") fail(`${link}: the remembered tab should stay summary, got ${JSON.stringify(kept)}`);
        await deep.page.close();
      }
      await again.page.close();
      await context.close();
    }

    // 4: a remembered prompt tab whose result is gone.
    {
      const init = `localStorage.setItem(${JSON.stringify(storageKey(REC_ID))}, "prompt_user-gone")`;
      const { page, errors } = await open(`/r/${REC_ID}`, { init });
      if ((await activeTab(page)) !== "transcript") fail(`vanished prompt tab: expected transcript, got ${await activeTab(page)}`);
      if (JSON.stringify(await visiblePanels(page)) !== '["transcript"]') fail(`vanished prompt tab: expected only the transcript panel, got ${JSON.stringify(await visiblePanels(page))}`);
      if (errors.length) fail(`vanished prompt tab: ${errors.join("; ")}`);
      await page.close();
    }

    // 5: storage that throws on reads and writes of the remembered tab. Only
    //    for that key: the rest of the shell (locale, theme, the list view)
    //    reads storage at load without a guard and is not this page's to fix.
    {
      const init = `
        localStorage.setItem(${JSON.stringify(storageKey(REC_ID))}, "summary");
        const realGet = Storage.prototype.getItem, realSet = Storage.prototype.setItem;
        const blocked = (k) => String(k).startsWith("vts_record_tab:");
        Storage.prototype.getItem = function (k) {
          if (blocked(k)) throw new Error("storage blocked");
          return realGet.call(this, k);
        };
        Storage.prototype.setItem = function (k, v) {
          if (blocked(k)) throw new Error("storage blocked");
          return realSet.call(this, k, v);
        };`;
      const { page, errors } = await open(`/r/${REC_ID}`, { init });
      if ((await activeTab(page)) !== "transcript") fail(`throwing storage: expected transcript, got ${await activeTab(page)}`);
      await click(page, "summary");
      if (!(await waitText(page, ".record-panel[data-tab='summary'] .record-prose h2", "Heading"))) fail("throwing storage: switching to the summary did not work");
      if ((await activeTab(page)) !== "summary") fail(`throwing storage: expected summary after the click, got ${await activeTab(page)}`);
      if (errors.length) fail(`throwing storage: ${errors.join("; ")}`);
      await page.close();
    }

    // 6: a hostile prompt name and result.
    {
      const { page, errors } = await open(`/r/${EVIL_ID}`);
      const tab = "prompt_user-evil";
      const label = await text(page, `#record-tabs .tab-btn[data-tab="${tab}"]`);
      if (label !== EVIL_NAME) fail(`hostile name: expected the label to read ${JSON.stringify(EVIL_NAME)}, got ${JSON.stringify(label)}`);
      const imgsBefore = await page.evaluate(() => document.querySelectorAll("img").length);
      await click(page, tab);
      const link = await page.waitForFunction((t) => {
        const el = document.querySelector(`.record-panel[data-tab="${t}"] .record-prose .md-link`);
        return el ? el.textContent : null;
      }, tab, { timeout: 4000 }).then((h) => h.jsonValue(), () => null);
      if (link !== "x") fail(`hostile result: expected the link text "x" as plain text, got ${JSON.stringify(link)}`);
      const after = await page.evaluate(() => ({
        imgs: document.querySelectorAll("img").length,
        js: document.querySelectorAll("a[href^=javascript]").length,
      }));
      if (after.imgs !== imgsBefore) fail(`hostile name: <img> count changed from ${imgsBefore} to ${after.imgs}`);
      if (after.js !== 0) fail(`hostile result: ${after.js} javascript: link(s) in the page`);
      if (errors.length) fail(`hostile: ${errors.join("; ")}`);
      await page.close();
    }

    // 7: no history entries; the transcript keeps autoscroll across a switch.
    {
      const { page, errors } = await open(`/r/${REC_ID}`);
      await page.waitForFunction(() => document.querySelectorAll(".cue").length === 40, null, { timeout: 4000 }).catch(() => {});
      const before = await page.evaluate(() => history.length);
      for (const t of ["summary", "redacted", "transcript"]) {
        await click(page, t);
        await page.waitForTimeout(150);
      }
      const after = await page.evaluate(() => history.length);
      if (after !== before) fail(`history: ${before} entries before three switches, ${after} after`);
      const state = await page.evaluate(() => ({
        autoscroll: document.getElementById("record-autoscroll-toggle").checked,
        cues: document.querySelectorAll(".cue").length,
      }));
      if (!state.autoscroll || state.cues !== 40) fail(`back on the transcript: expected autoscroll on and 40 sentences, got ${JSON.stringify(state)}`);
      if (errors.length) fail(`history: ${errors.join("; ")}`);
      await page.close();
    }

    // 9: the strip by keyboard (WAI-ARIA tabs, automatic activation): Tab
    //    lands on the open tab, the arrows move focus and open the tab they
    //    reach, End goes to the last, ArrowRight on the last wraps around.
    {
      const { page, errors } = await open(`/r/${REC_ID}`);
      const where = () => page.evaluate(() => {
        const el = document.activeElement;
        const panels = [...document.querySelectorAll("#record-panels > .record-panel")]
          .filter((p) => !p.hidden).map((p) => p.dataset.tab);
        return { focus: el && el.closest("#record-tabs") ? el.dataset.tab : null, panels };
      });
      await page.focus('#record-tabs .tab-btn[aria-selected="true"]');
      const steps = [
        ["ArrowRight", "redacted"],
        ["End", "prompt_user-u1"],
        ["ArrowRight", "transcript"],
        ["ArrowLeft", "prompt_user-u1"],
        ["Home", "transcript"],
      ];
      for (const [key, want] of steps) {
        await page.keyboard.press(key);
        const got = await where();
        if (got.focus !== want || JSON.stringify(got.panels) !== JSON.stringify([want])) {
          fail(`keyboard ${key}: expected focus and the shown panel on ${want}, got ${JSON.stringify(got)}`);
        }
      }
      // Tab from the strip leaves it: only the open tab is in the tab order.
      const tabbable = await page.evaluate(() =>
        [...document.querySelectorAll("#record-tabs .tab-btn")].filter((b) => b.tabIndex === 0).map((b) => b.dataset.tab));
      if (JSON.stringify(tabbable) !== '["transcript"]') fail(`keyboard: expected only the open tab tabbable, got ${JSON.stringify(tabbable)}`);
      if (errors.length) fail(`keyboard: ${errors.join("; ")}`);
      await page.close();
    }

    // 8: a running task.
    {
      const missing = new Set([`/api/recordings/${RUN_ID}/text/summary`, `/api/recordings/${RUN_ID}/text/redacted`]);
      const { page, errors } = await open(`/r/${RUN_ID}`, { allowStatus: (p, s) => s === 404 && missing.has(p) });
      const strip = await tabs(page);
      const want = ["transcript", "redacted", "summary", "processing"];
      if (JSON.stringify(strip) !== JSON.stringify(want)) fail(`running task: expected tabs ${JSON.stringify(want)}, got ${JSON.stringify(strip)}`);
      const transcriptNote = await text(page, ".record-panel[data-tab='transcript'] .record-appears-after");
      if (transcriptNote !== "The transcript appears once the speech is recognised.") {
        fail(`running task: expected the transcript's "appears after" line, got ${JSON.stringify(transcriptNote)}`);
      }
      await click(page, "summary");
      if (!(await waitText(page, ".record-panel[data-tab='summary']", "The summary appears once the transcript is finished."))) {
        fail(`running task: summary 404 should say when it appears, got ${JSON.stringify(await text(page, ".record-panel[data-tab='summary']"))}`);
      }
      await click(page, "redacted");
      if (!(await waitText(page, ".record-panel[data-tab='redacted']", "The clean text appears as parts of the recording are processed."))) {
        fail(`running task: clean-text 404 should say when it appears, got ${JSON.stringify(await text(page, ".record-panel[data-tab='redacted']"))}`);
      }
      await click(page, "processing");
      if (!(await waitText(page, ".record-panel[data-tab='processing'] .record-log", "step one started"))) fail("running task: About processing never showed the log");
      if (errors.length) fail(`running task: ${errors.join("; ")}`);
      await page.close();
    }
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
