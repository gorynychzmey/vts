// USER JOURNEY 8 — rename, tag, filter by the tag, archive and delete.
//
// A journey is a scenario that walks the product the way a person does
// (visible labels and clicks only, no calls into the page's functions) from the
// first action to the last. It is changed or removed only when the owner
// decides so; when the product changes under it, the product is wrong or the
// owner is asked, not the journey.
//
// The walk, at 375 px and at 1100 px:
//   two recordings in the Library -> open the first -> menu "Rename" ->
//   a new name -> menu "Edit tags" -> a tag -> menu "Archive" -> confirm ->
//   the media is gone, the text stays -> "← Library": the row carries the new
//   name, the tag and "archived" -> filter the Library by the tag: only that
//   row -> open it again, menu "Delete" -> confirm -> the Library no longer
//   lists it, and the other recording is untouched.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { recording, silentWav, statusFlags, twoSpeakers } from "../record-media-fixture.mjs";
import { errorWatcher, json, readJson } from "../journey-kit.mjs";

export const name = "journey-organise-the-archive";

const A = "0a0a0a0a-8888-4000-8000-000000000001";
const B = "0a0a0a0a-8888-4000-8000-000000000002";
const FIRST = "Voice memo 1";
const SECOND = "Voice memo 2";
const RENAMED = "Budget review";
const TAG = "finance";
const BLOCKS = [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "The numbers look fine." }] }];

async function startServer() {
  const writes = [];
  const model = new Map([
    [A, recording(A, { title: FIRST, listed_at: "2026-12-22T10:05:00Z", recorded_at: "2026-12-22T10:00:00Z", seen_at: "2026-12-22T11:00:00Z", tags: [] })],
    [B, recording(B, { title: SECOND, listed_at: "2026-12-22T09:05:00Z", recorded_at: "2026-12-22T09:00:00Z", seen_at: "2026-12-22T11:00:00Z", tags: [] })],
  ]);
  const tagsOf = () => {
    const counts = new Map();
    for (const r of model.values()) for (const t of r.tags) counts.set(t.name, (counts.get(t.name) || 0) + 1);
    return [...counts].map(([n, count]) => ({ id: `tag-${n}`, name: n, count }));
  };
  const stub = await startRecordServer({
    api: {
      "/api/tasks": [], "/api/tasks/count": { total: 0 },
      "/api/presets": [], "/api/me/default_preset": {}, "/api/delivery-adapters": { adapters: [] },
      "/api/delivery-credentials": [], "/api/delivery-targets": [], "/api/speakers": [],
      "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
      [`/api/recordings/${A}/entries`]: { blocks: BLOCKS },
      [`/api/recordings/${B}/entries`]: { blocks: BLOCKS },
      [`/api/recordings/${A}/speakers`]: twoSpeakers(),
      [`/api/recordings/${A}/runs`]: [],
    },
    media: { [`/api/recordings/${A}/media`]: silentWav(10), [`/api/recordings/${B}/media`]: silentWav(10) },
    async onRequest(req, res, { path, query }) {
      const m = /^\/api\/recordings\/([^/]+)(\/tags|\/archive)?$/.exec(path);
      const rec = m && model.get(m[1]);
      if (path === "/api/tags") return json(res, tagsOf());
      if (path === "/api/recordings" && req.method === "GET") {
        const p = new URLSearchParams(query);
        const want = p.getAll("tag");
        const any = p.get("tag_match") === "any";
        const has = (r, n) => r.tags.some((t) => t.name === n || t.id === n);
        let items = [...model.values()].filter((r) => !want.length || (any ? want.some((n) => has(r, n)) : want.every((n) => has(r, n))));
        items = items.sort((x, y) => (x.listed_at < y.listed_at ? 1 : -1));
        return json(res, { items, total: items.length });
      }
      if (!m) return false;
      if (!rec) return json(res, { detail: "Not Found" }, 404);
      if (req.method === "GET" && !m[2]) return json(res, rec);
      if (req.method === "GET") return false;
      const body = await readJson(req);
      writes.push({ method: req.method, path, body });
      if (req.method === "PATCH") { rec.title = body.display_name; rec.title_is_custom = true; return json(res, rec); }
      if (req.method === "PUT" && m[2] === "/tags") {
        rec.tags = body.names.map((n) => ({ id: `tag-${n}`, name: n }));
        return json(res, rec.tags);
      }
      if (req.method === "POST" && m[2] === "/archive") {
        rec.has_media = false;
        rec.archived_at = "2026-12-22T12:00:00Z";
        return json(res, { status: "archived" });
      }
      if (req.method === "DELETE") { model.delete(m[1]); return json(res, { status: "deleted" }); }
      return false;
    },
  });
  return { stub, writes };
}

async function walk(browser, width) {
  const failures = [];
  const fail = (msg) => failures.push(`${width}px: ${msg}`);
  const { stub, writes } = await startServer();
  const context = await browser.newContext({ viewport: { width, height: 900 } });
  const { errors, watch } = errorWatcher();
  const asked = [];
  context.on("page", (p) => p.on("dialog", (d) => { asked.push(d.message()); void d.accept(); }));
  const rows = (p) => p.locator("#library-list .recording-row");
  const rowTitles = (p) => p.locator("#library-list .recording-row .list-row-title").allInnerTexts();
  const menu = async (p, label) => {
    await p.getByRole("button", { name: "More actions" }).first().click();
    await p.getByRole("button", { name: label }).click();
  };
  try {
    const first = await context.newPage();
    watch(first);
    await first.goto(stub.baseUrl, { waitUntil: "load" });
    await first.getByRole("tab", { name: "Library" }).click();
    await rows(first).first().waitFor({ timeout: 5000 }).catch(() => fail("the Library is empty"));
    const [tab] = await Promise.all([context.waitForEvent("page"), rows(first).filter({ hasText: FIRST }).getByRole("link", { name: FIRST }).click()]);
    watch(tab);
    await tab.waitForLoadState("load");
    await tab.waitForFunction(() => document.getElementById("record-panel-transcript")?.textContent.includes("The numbers look fine."), null, { timeout: 8000 })
      .catch(() => fail("the recording did not open"));

    // Rename.
    await menu(tab, /^Rename/);
    const nameField = tab.locator("#record-name-edit").getByRole("textbox");
    await nameField.fill(RENAMED);
    await nameField.press("Enter");
    await tab.waitForFunction((n) => document.getElementById("record-title")?.textContent === n, RENAMED, { timeout: 4000 })
      .catch(() => fail("the header does not show the new name"));

    // Tag.
    await menu(tab, /^Edit tags/);
    const tagField = tab.locator("#record-tags-edit").getByPlaceholder("Add a tag…");
    await tagField.fill(TAG);
    await tagField.press("Enter"); // adds the tag
    await tagField.press("Enter"); // an empty Enter saves and closes the editor
    await tab.waitForFunction((n) => [...document.querySelectorAll("#record-meta .tag-chip")].map((c) => c.textContent.trim()).join() === n, TAG, { timeout: 4000 })
      .catch(() => fail("the meta line does not show the tag"));

    // Archive.
    await menu(tab, /^Archive/);
    await tab.waitForFunction(() => !document.querySelector("#record-media-slot audio, #record-media-slot video") && !document.getElementById("record-archived").hidden, null, { timeout: 5000 })
      .catch(() => fail("archiving did not take the media away and say so"));
    if (!(await tab.locator("#record-panel-transcript").innerText()).includes("The numbers look fine.")) fail("archiving took the transcript away");
    if (asked.length !== 1 || !asked[0].startsWith("Archive this recording?")) fail(`Archive asked ${JSON.stringify(asked)}`);
    const sent = writes.map((w) => `${w.method} ${w.path.replace(`/api/recordings/${A}`, "")}`).join(" | ");
    if (sent !== "PATCH  | PUT /tags | POST /archive") fail(`the server was sent: ${sent}`);

    // Back to the Library: the row says what was done.
    await tab.getByRole("link", { name: "← Library" }).click();
    await tab.waitForURL((u) => u.pathname === "/", { timeout: 5000 }).catch(() => fail("'← Library' did not leave the recording"));
    await rows(tab).first().waitFor({ timeout: 6000 }).catch(() => fail("the Library did not load after '← Library'"));
    const renamedRow = rows(tab).filter({ hasText: RENAMED });
    const rowText = await renamedRow.first().innerText().catch(() => "");
    if (!rowText.includes(RENAMED) || !rowText.includes(TAG) || !rowText.includes("archived")) fail(`the row reads ${JSON.stringify(rowText)}`);
    if ((await rowTitles(tab)).join("|") !== `${RENAMED}|${SECOND}`) fail(`the Library lists ${JSON.stringify(await rowTitles(tab))}`);

    // Filter by the tag.
    const filter = tab.locator("#library-tags").getByRole("textbox");
    await filter.fill("fin");
    await tab.getByRole("option", { name: TAG }).click();
    await tab.waitForFunction(() => document.querySelectorAll("#library-list .recording-row").length === 1, null, { timeout: 5000 })
      .catch(async () => fail(`filtering by the tag leaves ${JSON.stringify(await rowTitles(tab))}`));
    if ((await rowTitles(tab)).join("|") !== RENAMED) fail(`filtering by the tag lists ${JSON.stringify(await rowTitles(tab))}`);

    // Delete.
    const [tab2] = await Promise.all([context.waitForEvent("page"), rows(tab).first().getByRole("link", { name: RENAMED }).click()]);
    watch(tab2);
    await tab2.waitForLoadState("load");
    await tab2.getByRole("tab", { name: "Transcript" }).waitFor({ timeout: 8000 });
    const closed = new Promise((resolve) => tab2.once("close", () => resolve(true)));
    await menu(tab2, /^Delete/);
    await Promise.race([closed, tab2.waitForURL((u) => u.pathname === "/", { timeout: 5000 })]).catch(() => fail("after Delete the tab neither closed nor left the recording"));
    if (!asked[asked.length - 1]?.startsWith("Delete this recording")) fail(`Delete asked ${JSON.stringify(asked[asked.length - 1])}`);
    if (!writes.some((w) => w.method === "DELETE" && w.path === `/api/recordings/${A}`)) fail("no DELETE reached the server");

    await tab.getByRole("button", { name: "Clear filters" }).click();
    await tab.getByRole("button", { name: "Refresh the library" }).click();
    await tab.waitForFunction(() => document.querySelectorAll("#library-list .recording-row").length === 1, null, { timeout: 5000 })
      .catch(async () => fail(`after Delete the Library lists ${JSON.stringify(await rowTitles(tab))}`));
    if ((await rowTitles(tab)).join("|") !== SECOND) fail(`after Delete the Library lists ${JSON.stringify(await rowTitles(tab))}`);

    if (errors.length) fail("JS errors: " + JSON.stringify(errors));
  } finally {
    await context.close();
    stub.close();
  }
  return failures;
}

export async function run() {
  const browser = await launch();
  const failures = [];
  try {
    for (const width of [1100, 375]) failures.push(...(await walk(browser, width)));
  } finally {
    await browser.close();
  }
  return failures;
}
