// Tags on rows (vts-qwcj, vts-6ybt): read-only chips.
//
// A Processing row and a Library row show the same recording's tags in a
// `.task-tags` row (hidden when there are none). On both they are read-only:
// tags are edited on the recording page ("Edit tags", asserted in
// record-actions.mjs). A long tag must not push a phone-width page sideways.
import fs from "node:fs";
import http from "node:http";
import path from "node:path";

import { launch, STATIC_DIR } from "../harness.mjs";
import { STATUS_FLAGS } from "../status-flags.mjs";

export const name = "tags-on-cards";

const CT = {
  ".html": "text/html", ".js": "application/javascript", ".css": "text/css",
  ".json": "application/json", ".svg": "image/svg+xml",
  ".webmanifest": "application/manifest+json",
};

const TASK = "dddddddd-6666-0000-0000-000000000001";
const EMPTY = "dddddddd-6666-0000-0000-000000000002";
const LONGTAGGED = "dddddddd-6666-0000-0000-000000000003";
const REC = "aaaaaaaa-6666-0000-0000-000000000001";
const LONG = "Очень длинное имя тега, которое должно переноситься внутри чипа 12".slice(0, 64);
const KNOWN = [
  { id: "t-biz", name: "Бизнес-клуб", count: 1 },
  { id: "t-fam", name: "Семья", count: 0 },
];

function taskRow(id, title, tags) {
  return {
    id, source_url: "https://example.com/v", source_title: title,
    status: "running", awaiting_step: null, queue: null, queue_position: null,
    transcript_path: "present", summary_path: null, redacted_path: null, media_path: null,
    options: { transcript: true, prompts: [], prompt_results: [] },
    steps: [], capabilities: {},
    created_at: `2026-11-22T10:00:0${id.endsWith("1") ? 1 : 0}.000000`,
    updated_at: "2026-11-22T10:05:00.000000",
    progress: {}, stats: {}, tags,
  };
}

function recording(tags) {
  return {
    id: REC, source_task_id: TASK, title: "Tagged", title_is_custom: false,
    source_url: "https://example.com/v", duration_sec: 60, language: "ru", tags,
    has_transcript: true, has_redacted: false, has_summary: false, has_media: false,
    prompt_results: [], state: "complete",
    recorded_at: "2026-11-22T10:00:00Z", listed_at: "2026-11-22T10:00:00Z",
    created_at: "2026-11-22T10:00:00Z", updated_at: "2026-11-22T10:05:00Z",
  };
}

// What the real endpoint answers: names resolved to tags (an existing key
// keeps the stored spelling), sorted by name.
function setTags(names) {
  let n = 0;
  return names
    .map((nm) => KNOWN.find((t) => t.name.toLowerCase() === nm.toLowerCase()) || { id: `t-made-${n++}`, name: nm })
    .map(({ id, name }) => ({ id, name }))
    .sort((a, b) => a.name.localeCompare(b.name));
}

async function startServer() {
  const requests = [];
  const state = { failPut: false };
  const initial = [{ id: "t-biz", name: "Бизнес-клуб" }];
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://x");
    const p = url.pathname;
    if (!p.startsWith("/api/")) {
      const f = p === "/" ? "/index.html" : p.replace("/static/", "/");
      const fp = path.join(STATIC_DIR, f);
      if (!fp.startsWith(STATIC_DIR) || !fs.existsSync(fp)) { res.statusCode = 404; res.end("nf"); return; }
      const ext = path.extname(fp);
      if (ext === ".woff2" || ext === ".woff" || ext === ".png") { res.end(fs.readFileSync(fp)); return; }
      res.setHeader("Content-Type", CT[ext] || "text/plain");
      res.end(fs.readFileSync(fp).toString().replaceAll("__VTS_VERSION__", "verify"));
      return;
    }
    if (p === "/api/events") {
      res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache", Connection: "keep-alive" });
      res.write(": connected\n\n");
      return;
    }
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      const text = Buffer.concat(chunks).toString("utf8");
      let body = null;
      try { body = JSON.parse(text || "null"); } catch { body = null; }
      requests.push({ method: req.method, path: p, body });
      const json = (value) => { res.setHeader("Content-Type", "application/json"); res.end(JSON.stringify(value)); };
      if (req.method === "PUT" && /^\/api\/(tasks|recordings)\/[^/]+\/tags$/.test(p)) {
        if (state.failPut) { res.statusCode = 422; return json({ detail: "Bad tag name" }); }
        return json(setTags((body && body.names) || []));
      }
      if (req.method !== "GET") return json({ status: "ok" });
      const table = {
        "/api/version": { version: "verify" },
        "/api/me": { requested_by: "tester", acting_as: "tester", is_admin: false },
        "/api/push/config": { enabled: false },
        "/api/status-config": { status_flags: STATUS_FLAGS, tasks_page_size: 20 },
        "/api/tasks": [
          taskRow(TASK, "Tagged", initial), taskRow(EMPTY, "Untagged", []),
          taskRow(LONGTAGGED, "Long tag", [{ id: "t-long", name: LONG }]),
        ],
        "/api/recordings": { items: [recording(initial)], total: 1 },
        "/api/tags": KNOWN,
        "/api/prompts": [],
        "/api/presets": [],
        [`/api/tasks/${TASK}/speaker-matches`]: [],
      };
      return json(p in table ? table[p] : {});
    });
  });
  await new Promise((r) => server.listen(0, r));
  return { state, server, baseUrl: `http://127.0.0.1:${server.address().port}`, requests };
}

const TASK_CARD = `#task-list [data-task-id="${TASK}"]`;
const EMPTY_CARD = `#task-list [data-task-id="${EMPTY}"]`;
const LIB_CARD = `#library-list [data-recording-id="${REC}"]`;

const rowNames = (page, card) => page.evaluate((c) => {
  const row = document.querySelector(`${c} .task-tags`);
  if (!row) return null;
  return [...row.querySelectorAll(".tag-chip-label")].map((e) => e.textContent);
}, card);

async function waitRow(page, card, want) {
  return page.waitForFunction(([c, w]) => {
    const row = document.querySelector(`${c} .task-tags`);
    if (!row || row.hidden || row.classList.contains("hidden")) return w.length === 0 && !!row;
    const got = [...row.querySelectorAll(".tag-chip-label")].map((e) => e.textContent);
    return JSON.stringify(got) === JSON.stringify(w);
  }, [card, want], { timeout: 4000 }).then(() => true).catch(() => false);
}

export async function run() {
  const failures = [];
  const { server, baseUrl } = await startServer();
  const browser = await launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 1000 } });
    const errors = [];
    page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
    page.on("console", (m) => {
      // The failed save below is provoked on purpose.
      if (m.type() === "error" && !m.text().includes("EventSource") && !m.text().includes("422 (")
          && !m.text().includes("saving tags failed")) errors.push("console.error: " + m.text());
    });
    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
    const loaded = await page.waitForSelector(EMPTY_CARD, { timeout: 8000 }).then(() => true).catch(() => false);
    if (!loaded) {
      failures.push("the task list never rendered — nothing below proves anything");
      return failures;
    }

    // ---- read-only rows ----
    if (!(await waitRow(page, TASK_CARD, ["Бизнес-клуб"]))) {
      failures.push(`the task card should show its tags under the title; row: ${JSON.stringify(await rowNames(page, TASK_CARD))}`);
    }
    const emptyShown = await page.evaluate((c) => {
      const row = document.querySelector(`${c} .task-tags`);
      return !!row && row.offsetParent !== null && row.getBoundingClientRect().height > 0;
    }, EMPTY_CARD);
    if (emptyShown) failures.push("a card with no tags must hide its tags row");

    await page.click("#main-tab-library");
    if (!(await page.waitForSelector(LIB_CARD, { timeout: 8000 }).then(() => true, () => false))) {
      failures.push("the library never showed the recording's row");
    }
    if (!(await waitRow(page, LIB_CARD, ["Бизнес-клуб"]))) {
      failures.push(`the library row should show the recording's tags; row: ${JSON.stringify(await rowNames(page, LIB_CARD))}`);
    }

    // ---- the rows' tags are read-only, in both lists ----
    const readOnly = (card) => page.evaluate((c) => ({
      editor: !!document.querySelector(`${c} .task-tags-edit`),
      button: !!document.querySelector(`${c} .task-edit-tags-btn, ${c} .task-menu-btn`),
      clickable: [...document.querySelectorAll(`${c} .task-tags .tag-chip`)].some((ch) => ch.querySelector("button")),
    }), card);
    const libEditable = await readOnly(LIB_CARD);
    if (libEditable.editor || libEditable.button || libEditable.clickable) {
      failures.push(`a Library row's tags must be read-only: ${JSON.stringify(libEditable)}`);
    }
    await page.click("#main-tab-tasks");
    if (!(await page.waitForSelector(TASK_CARD, { state: "visible", timeout: 3000 }).then(() => true, () => false))) {
      failures.push("the Processing row did not come back into view");
    }
    const editable = await readOnly(TASK_CARD);
    if (editable.editor || editable.button || editable.clickable) {
      failures.push(`a Processing row's tags must be read-only: ${JSON.stringify(editable)}`);
    }

    // ---- mobile: a 64-character tag on a Processing row (read-only) ----
    const mobile = await browser.newPage({ viewport: { width: 375, height: 800 } });
    await mobile.goto(baseUrl, { waitUntil: "domcontentloaded" });
    const LONG_CARD = `#task-list [data-task-id="${LONGTAGGED}"]`;
    // Until the reader has something to read: the "+1" chip or a whole chip.
    await mobile.waitForFunction((sel) => Array.from(document.querySelectorAll(`${sel} .task-tags .tag-chip`))
      .some((chip) => getComputedStyle(chip).display !== "none" && chip.getBoundingClientRect().width > 0), LONG_CARD, { timeout: 8000 });
    const sideways = () => mobile.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    const over = await sideways();
    // What the reader sees at 375 px: the 64-character tag cannot fit beside
    // the row's text, so it is hidden whole and counted by one "+1" chip that
    // lies inside the tag box. A hidden (display:none) chip proves nothing.
    const longShown = await mobile.$eval(`${LONG_CARD} .task-tags`, (box) => {
      const boxRect = box.getBoundingClientRect();
      return Array.from(box.querySelectorAll(".tag-chip"))
        .filter((chip) => getComputedStyle(chip).display !== "none")
        .map((chip) => {
          const r = chip.getBoundingClientRect();
          const inside = r.left >= boxRect.left - 0.5 && r.right <= boxRect.right + 0.5;
          const label = chip.querySelector(".tag-chip-label");
          const whole = label.scrollWidth <= label.clientWidth + 1;
          return `${chip.textContent.trim()}${inside && whole ? "" : " (cut)"}`;
        });
    });
    if (JSON.stringify(longShown) !== JSON.stringify(["+1"])) failures.push(`at 375px the row's long tag reads ${JSON.stringify(longShown)}, expected ["+1"]`);
    if (over > 0) failures.push(`at 375px a row with a 64-character tag scrolls the page sideways by ${over}px`);

    if (errors.length) failures.push("JS errors: " + JSON.stringify(errors));
  } finally {
    await browser.close();
    server.close();
  }
  return failures;
}
