// Copy and Save for the open result tab on the recording page (vts-6ybt).
// The expanding cards of 1.14 had them; 1.15.0 lost them with the cards.
//
//  1. The transcript tab: Copy puts exactly the text Share sends for it on
//     the clipboard; Save downloads that text as transcript-<id>.txt.
//  2. A prompt result: the same, as Markdown (.md), under the prompt's tab name.
//  3. The text not loaded yet: Copy hands the clipboard an item whose text is
//     still on its way, inside the click (iOS and Firefox take the click's
//     permission back after an awaited request); the text lands when the
//     server answers. Without ClipboardItem the plain fallback gets it.
//  4. A failed load says so in the toast and writes nothing.
//  5. 375 px: icon buttons of at least 40 px, named by tooltip and aria-label,
//     no horizontal scroll; the row is not on Speakers/About processing.
//  6. A tab with no result yet (a queued run): both buttons are disabled.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage } from "../record-stub.mjs";
import { startFinishedRecording, openFinished, RECORDING_ID } from "../record-page-stub.mjs";
import { recording, recordApi, answerLookup, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-tab-tools";

const PROMPT_ID = "u1";
const RESULT_PATH = `/api/recordings/${RECORDING_ID}/results/user/${PROMPT_ID}`;
const FILE_ID = "0f0f0f0f-666"; // the recording id as file names take it (12 characters)

// Runs before the page: record what reaches the clipboard and what is saved.
// `ctx.noItem` models a browser without ClipboardItem.
function spies(ctx) {
  window.__clip = [];
  window.__saved = [];
  const write = async (items) => {
    window.__clip.push("write");
    for (const item of items) {
      const blob = await item.getType("text/plain");
      window.__clip.push("text:" + (await blob.text()));
    }
  };
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: {
      write,
      writeText: async (text) => { window.__clip.push("writeText:" + text); },
    },
  });
  if (ctx && ctx.noItem) delete window.ClipboardItem;
  const blobs = new Map();
  const create = URL.createObjectURL.bind(URL);
  URL.createObjectURL = (blob) => { const url = create(blob); blobs.set(url, blob); return url; };
  HTMLAnchorElement.prototype.click = function patched() {
    if (this.hasAttribute("download")) {
      const name = this.getAttribute("download");
      const blob = blobs.get(this.href);
      void blob.text().then((text) => window.__saved.push({ name, text }));
    }
  };
}

const setup = (extra = {}) => ({
  recordingOverrides: { prompt_results: [{ source: "user", id: PROMPT_ID, name: "Memo", status: "completed" }] },
  api: {
    "/api/prompts": [{ source: "user", id: PROMPT_ID, name: "Memo", editable: true }],
    [RESULT_PATH]: "memo body",
    ...extra,
  },
});

const enabled = (page) => page.evaluate(() => ({
  copy: !document.querySelector('[data-tool="copy"]').disabled,
  save: !document.querySelector('[data-tool="save"]').disabled,
}));

async function openTab(page, tab) {
  await page.click(`#record-tabs .tab-btn[data-tab="${tab}"]`);
  await page.waitForFunction(
    (t) => {
      const panel = document.querySelector(`.record-panel[data-tab="${t}"]`);
      return panel && !panel.hidden && !document.querySelector('[data-tool="copy"]').disabled;
    },
    tab, { timeout: 5000 },
  );
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);
  const browser = await launch();
  const want = (page, list) => page.waitForFunction((l) => JSON.stringify(window.__clip) === JSON.stringify(l), list, { timeout: 4000 })
    .then(() => null, async () => JSON.stringify(await page.evaluate(() => window.__clip)));

  // ---- 1-2: what is copied and saved; 5: the row follows the tab.
  {
    const { stub, url } = await startFinishedRecording(setup());
    try {
      const { page, errors, ready } = await openFinished(browser, url, { init: spies });
      if (!ready) fail("the recording page never came up");
      await page.waitForFunction(() => !document.querySelector('[data-tool="copy"]').disabled, null, { timeout: 5000 });
      await page.click('[data-tool="copy"]');
      let got = await want(page, ["write", "text:the raw transcript"]);
      if (got) fail(`transcript copy: clipboard was ${got}`);
      await page.click('[data-tool="save"]');
      await page.waitForFunction(() => window.__saved.length === 1, null, { timeout: 4000 }).catch(() => fail("transcript save: nothing was downloaded"));
      const saved = await page.evaluate(() => window.__saved);
      if (JSON.stringify(saved) !== JSON.stringify([{ name: `transcript-${FILE_ID}.txt`, text: "the raw transcript" }])) {
        fail(`transcript save: ${JSON.stringify(saved)}`);
      }

      await openTab(page, "prompt_user-u1");
      await page.evaluate(() => { window.__clip.length = 0; window.__saved.length = 0; });
      await page.click('[data-tool="copy"]');
      got = await want(page, ["write", "text:memo body"]);
      if (got) fail(`prompt copy: clipboard was ${got}`);
      await page.click('[data-tool="save"]');
      await page.waitForFunction(() => window.__saved.length === 1, null, { timeout: 4000 }).catch(() => fail("prompt save: nothing was downloaded"));
      const savedPrompt = await page.evaluate(() => window.__saved);
      if (JSON.stringify(savedPrompt) !== JSON.stringify([{ name: `prompt_user-u1-${FILE_ID}.md`, text: "memo body" }])) {
        fail(`prompt save: ${JSON.stringify(savedPrompt)}`);
      }

      // The summary is a result too; About processing is not.
      await openTab(page, "summary");
      await page.click('#record-tabs .tab-btn[data-tab="processing"]');
      await page.waitForFunction(() => document.getElementById("record-tab-tools").hidden, null, { timeout: 3000 })
        .catch(() => fail("Copy and Save show on About processing"));
      if (errors.length) fail("JS errors: " + JSON.stringify(errors));
      await page.close();
    } finally {
      stub.close();
    }
  }

  // ---- 3: the text is not loaded when the click happens.
  for (const noItem of [false, true]) {
    let release = null;
    let holding = false;
    const held = new Promise((resolve) => { release = resolve; });
    const { stub, url } = await startFinishedRecording({
      ...setup(),
      async onRequest(req, res, { path }) {
        if (path !== RESULT_PATH || !holding) return false;
        await held;
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify("memo body"));
        return true;
      },
    });
    try {
      const { page, errors } = await openFinished(browser, url, { init: spies, initArg: { noItem } });
      await openTab(page, "prompt_user-u1");
      holding = true;
      await page.click('[data-tool="copy"]');
      if (!noItem) {
        // Written inside the click, with the text still on its way.
        const early = await want(page, ["write"]);
        if (early) fail(`pending copy: expected one write and no text yet, got ${early}`);
        release();
        const got = await want(page, ["write", "text:memo body"]);
        if (got) fail(`pending copy: after the answer the clipboard was ${got}`);
      } else {
        release();
        const got = await want(page, ["writeText:memo body"]);
        if (got) fail(`copy without ClipboardItem: clipboard was ${got}`);
      }
      if (errors.length) fail("JS errors (pending): " + JSON.stringify(errors));
      await page.close();
    } finally {
      release();
      stub.close();
    }
  }

  // ---- 4: a failed load says so and writes nothing.
  {
    let failing = false;
    const { stub, url } = await startFinishedRecording({
      ...setup(),
      onRequest(req, res, { path }) {
        if (path !== RESULT_PATH || !failing) return false;
        res.statusCode = 500;
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify({ detail: "boom" }));
        return true;
      },
    });
    try {
      const { page } = await openFinished(browser, url, { init: spies });
      await openTab(page, "prompt_user-u1");
      failing = true;
      await page.click('[data-tool="copy"]');
      const said = await page.waitForFunction(
        () => document.getElementById("app-toast")?.textContent.includes("The text could not be loaded."),
        null, { timeout: 4000 },
      ).then(() => true, () => false);
      if (!said) fail("a failed load did not say so in the toast");
      const clip = await page.evaluate(() => window.__clip.filter((c) => c.startsWith("text:") || c.startsWith("writeText:")));
      if (clip.length) fail(`a failed load still wrote to the clipboard: ${JSON.stringify(clip)}`);
      await page.click('[data-tool="save"]');
      const saved = await page.evaluate(() => window.__saved.length);
      if (saved) fail("a failed load still downloaded a file");
      await page.close();
    } finally {
      stub.close();
    }
  }

  // ---- 5: 375 px.
  {
    const { stub, url } = await startFinishedRecording(setup());
    try {
      const { page } = await openFinished(browser, url, { init: spies, viewport: { width: 375, height: 800 } });
      await page.waitForFunction(() => !document.querySelector('[data-tool="copy"]').disabled, null, { timeout: 5000 });
      const m = await page.evaluate(() => {
        const box = (s) => { const r = document.querySelector(s).getBoundingClientRect(); return { w: r.width, h: r.height, right: r.right }; };
        const label = document.querySelector(".record-tool-label");
        return {
          copy: box('[data-tool="copy"]'), save: box('[data-tool="save"]'),
          labelShown: getComputedStyle(label).display !== "none",
          names: [...document.querySelectorAll(".record-tool-btn")].map((b) => [b.dataset.tooltip, b.getAttribute("aria-label")]),
          overflow: document.documentElement.scrollWidth - window.innerWidth,
          inside: document.querySelector('[data-tool="save"]').getBoundingClientRect().right <= window.innerWidth,
        };
      });
      for (const key of ["copy", "save"]) {
        if (m[key].w < 40 || m[key].h < 40) fail(`375 px: ${key} is ${m[key].w}x${m[key].h}, under 40 px`);
      }
      if (m.labelShown) fail("375 px: the labels still show");
      if (m.names.some(([title, aria]) => !title || !aria)) fail(`375 px: a button has no tooltip or aria-label: ${JSON.stringify(m.names)}`);
      if (m.overflow > 0 || !m.inside) fail(`375 px: horizontal overflow ${m.overflow}px`);
      await page.close();
    } finally {
      stub.close();
    }
  }

  // ---- 6: no result yet.
  {
    const recId = "0f0f0f0f-8888-4222-8333-000000000001";
    const taskId = "0f0f0f0f-8888-4222-8333-0000000000a1";
    const rec = recording(recId, { source_task_id: taskId, state: "processing", has_transcript: false, has_media: false });
    const api = recordApi([rec], { [recId]: [] });
    api["/api/status-config"] = { status_flags: statusFlags() };
    api[`/api/tasks/${taskId}`] = { id: taskId, status: "queued", options: { prompts: [{ source: "system", id: "summary" }] }, capabilities: {} };
    api[`/api/tasks/${taskId}/log`] = "queued";
    api[`/api/recordings/${recId}/runs`] = [api[`/api/tasks/${taskId}`]];
    const stub = await startRecordServer({ api, onRequest: (req, res, { path }) => answerLookup(res, path) });
    try {
      const { page } = await openRecordPage(browser, `${stub.baseUrl}/r/${recId}`, {
        allowStatus: (p, s) => s === 404,
      });
      await page.waitForFunction(() => document.querySelector("#record-tabs .tab-btn[aria-selected='true']"), null, { timeout: 8000 });
      let state = await enabled(page);
      if (state.copy || state.save) fail(`transcript not there yet: buttons enabled ${JSON.stringify(state)}`);
      await page.click('#record-tabs .tab-btn[data-tab="summary"]');
      await page.waitForFunction(
        () => document.querySelector('.record-panel[data-tab="summary"]')?.textContent.includes("appears"),
        null, { timeout: 4000 },
      );
      state = await enabled(page);
      if (state.copy || state.save) fail(`summary not there yet: buttons enabled ${JSON.stringify(state)}`);
      await page.close();
    } finally {
      stub.close();
    }
  }

  await browser.close();
  return failures;
}
