// USER JOURNEY 2 — several voice files from a phone become one recording.
//
// A journey is a scenario that walks the product the way a person does
// (visible labels and clicks only, no calls into the page's functions) from the
// first action to the last. It is changed or removed only when the owner
// decides so; when the product changes under it, the product is wrong or the
// owner is asked, not the journey.
//
// The walk, at 375 px (a phone journey):
//   choose "File" -> pick two files -> add a third with "Add more" -> the rows
//   are numbered and the footer counts them, saying the order is chosen
//   automatically -> move one up -> the footer says they are joined in this
//   order -> Create task -> the upload sends the files in the order shown and
//   names that order as the one to join them in -> ONE row in Processing ->
//   it completes -> ONE recording in the Library -> open it -> the transcript
//   of the whole set reads on -> "About processing" names the three source
//   files in the order set on the form.
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, silentWav, statusFlags } from "../record-media-fixture.mjs";
import { errorWatcher, json, readJson, taskOf, processing } from "../journey-kit.mjs";

export const name = "journey-several-files-from-a-phone";

const REC_ID = "0a0a0a0a-2222-4000-8000-000000000001";
const TASK_ID = "0a0a0a0a-2222-4000-8000-0000000000a1";
const TITLE = "voice-1";
const NAMES = ["voice-1.opus", "voice-2.opus", "voice-3.opus"];
const BLOCKS = [
  { label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: "First message, about the plan." }] },
  { label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 10, end: 12, text: "Second message, about the date." }] },
  { label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 22, end: 24, text: "Third message, thanks." }] },
];
const SOURCE_FILES = NAMES.map((n, i) => ({ name: n, offset_sec: i * 10, duration_sec: 10 }));
const OPTIONS = { transcript: true, prompts: [], source_files: SOURCE_FILES, source_files_order: "manual" };

async function startServer() {
  const live = { inits: [], patched: [], finalized: 0, task: null, listed: false };
  const task = (status, extra = {}) => taskOf(TASK_ID, REC_ID, status, {
    source_url: "file://voice-1.opus", options: OPTIONS, ...extra,
  });
  const rec = recording(REC_ID, {
    source_task_id: TASK_ID, title: TITLE, source_url: "file://voice-1.opus", duration_sec: 32,
    listed_at: "2026-12-22T10:05:00Z", recorded_at: "2026-12-22T10:00:00Z", seen_at: null,
  });
  const api = recordApi([rec], { [REC_ID]: BLOCKS });
  Object.assign(api, {
    "/api/presets": [], "/api/me/default_preset": {}, "/api/delivery-adapters": { adapters: [] },
    "/api/delivery-credentials": [], "/api/delivery-targets": [], "/api/speakers": [],
    "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
    "/api/uploads/config": { chunked_threshold_bytes: 1, chunk_bytes: 8388608, max_upload_bytes: 2147483648 },
    [`/api/tasks/${TASK_ID}/log`]: "log",
    [`/api/recordings/${REC_ID}/runs`]: [task("completed")],
    [`/api/recordings/${REC_ID}/text/raw`]: "x",
  });
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    async onRequest(req, res, { path, query }) {
      if (path === "/api/uploads/init" && req.method === "POST") {
        const body = await readJson(req);
        live.inits.push(body);
        return json(res, {
          upload_id: TASK_ID, chunk_size: 8388608,
          files: (body.files || []).map((f, i) => ({ index: i, filename: f.filename })),
        });
      }
      if (path === `/api/uploads/${TASK_ID}` && req.method === "PATCH") {
        let size = 0;
        req.on("data", (c) => { size += c.length; });
        req.on("end", () => {
          live.patched.push({ index: new URLSearchParams(query).get("index"), size });
          json(res, { received: size });
        });
        return true;
      }
      if (path === `/api/uploads/${TASK_ID}/finalize` && req.method === "POST") {
        live.finalized += 1;
        live.task = task("queued", { queue_position: 1 });
        return json(res, live.task);
      }
      if (path === "/api/tasks/count") return json(res, { total: live.task && !live.listed ? 1 : 0 });
      if (path === "/api/tasks" && req.method === "GET") return json(res, processing(live.task));
      if (path === `/api/tasks/${TASK_ID}` && req.method === "GET") return json(res, live.task || task("completed"));
      if (path === "/api/recordings" && req.method === "GET") {
        const p = new URLSearchParams(query);
        const hit = live.listed && (!p.getAll("task_id").length || p.getAll("task_id").includes(TASK_ID));
        const items = hit ? [rec] : [];
        return json(res, { items, total: items.length });
      }
      return false;
    },
  });
  return { stub, live, task };
}

export async function run() {
  const browser = await launch();
  const failures = [];
  const fail = (msg) => failures.push(`375px: ${msg}`);
  const { stub, live, task } = await startServer();
  const context = await browser.newContext({ viewport: { width: 375, height: 900 } });
  const { errors, watch } = errorWatcher();
  const file = (n, size) => ({ name: n, mimeType: "audio/ogg", buffer: Buffer.alloc(size, 1) });
  try {
    const page = await context.newPage();
    watch(page);
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await page.waitForSelector("#url", { timeout: 8000 });
    await waitUntil(() => stub.eventConnections() > 0, 5000);

    // Choose the File source, pick two files through the picker, add a third.
    await page.locator("label:has(#source-type-file)").click();
    const pick = async (button, files) => {
      const [chooser] = await Promise.all([page.waitForEvent("filechooser"), page.getByRole("button", { name: button }).click()]);
      await chooser.setFiles(files);
    };
    await pick("Choose", [file(NAMES[0], 1000), file(NAMES[2], 3000)]);
    await page.waitForFunction(() => document.querySelectorAll("#file-list .file-row").length === 2, null, { timeout: 4000 })
      .catch(() => fail("two picked files are not listed"));
    await pick("Add more", [file(NAMES[1], 2000)]);
    await page.waitForFunction(() => document.querySelectorAll("#file-list .file-row").length === 3, null, { timeout: 4000 })
      .catch(() => fail("the file added with 'Add more' is not listed"));
    const rowsText = () => page.locator("#file-list .file-row").evaluateAll((els) => els.map((e) =>
      `${e.querySelector(".file-row-num").textContent} ${e.querySelector(".file-row-name").textContent}`));
    let rows = await rowsText();
    if (rows.join("|") !== `1 ${NAMES[0]}|2 ${NAMES[2]}|3 ${NAMES[1]}`) {
      fail(`the staged rows are ${JSON.stringify(rows)}`);
    }
    const foot = await page.locator("#file-foot").innerText();
    if (!foot.includes("3 file(s)") || !foot.includes("5.9 KB") || !foot.includes("sorted automatically") || foot.includes("joined in this order")) {
      fail(`the footer says ${JSON.stringify(foot)}`);
    }

    // The third file belongs second: move it up.
    await page.locator("#file-list .file-row").nth(2).getByRole("button", { name: "Move up" }).click();
    await page.waitForFunction((want) => [...document.querySelectorAll("#file-list .file-row-name")].map((e) => e.textContent).join("|") === want,
      NAMES.join("|"), { timeout: 4000 }).catch(() => fail("'Move up' did not put the file second"));
    const footMoved = await page.locator("#file-foot").innerText();
    if (!footMoved.includes("joined in this order")) fail(`after a move the footer says ${JSON.stringify(footMoved)}`);

    await page.getByRole("button", { name: "Create task" }).click();
    await waitUntil(() => live.finalized > 0, 6000);
    if (live.inits.length !== 1) fail(`${live.inits.length} uploads were started, wanted one`);
    const sent = (live.inits[0]?.files || []).map((f) => f.filename);
    if (sent.join("|") !== NAMES.join("|")) fail(`the upload lists the files as ${JSON.stringify(sent)}, the screen showed ${JSON.stringify(NAMES)}`);
    const order = JSON.stringify(live.inits[0]?.order);
    if (order !== "[0,1,2]") fail(`the upload names the order to join as ${order}, wanted [0,1,2]`);
    const sizes = live.patched.map((p) => `${p.index}:${p.size}`).join(",");
    if (sizes !== "0:1000,1:2000,2:3000") fail(`the bytes sent were ${sizes}`);

    // One task for the set.
    await page.waitForSelector("#task-list .task", { timeout: 5000 }).catch(() => fail("no row appeared in Processing"));
    const cards = await page.locator("#task-list .task").count();
    if (cards !== 1) fail(`${cards} rows in Processing for one set of files`);

    stub.push("task_status", { task_id: TASK_ID, data: { status: "running" } });
    live.task = task("running");
    stub.push("task_status", { task_id: TASK_ID, data: { status: "completed", recording_id: REC_ID } });
    live.task = task("completed");
    live.listed = true;
    await page.waitForFunction(() => document.querySelectorAll("#task-list .task").length === 0, null, { timeout: 5000 })
      .catch(() => fail("a finished task stays in Processing"));

    // One recording in the Library.
    await page.getByRole("tab", { name: "Library" }).click();
    const libraryRows = page.locator("#library-list .recording-row");
    await libraryRows.first().waitFor({ timeout: 5000 }).catch(() => fail("the recording is not in the Library"));
    if ((await libraryRows.count()) !== 1) fail(`${await libraryRows.count()} recordings for one set of files`);

    const [tab] = await Promise.all([context.waitForEvent("page"), libraryRows.first().getByRole("link", { name: TITLE }).click()]);
    watch(tab);
    await tab.waitForLoadState("load");
    await tab.getByRole("tab", { name: "Transcript" }).waitFor({ timeout: 8000 });
    await tab.waitForFunction(() => document.getElementById("record-panel-transcript")?.textContent.includes("Third message, thanks."),
      null, { timeout: 8000 }).catch(() => fail("the transcript did not show the end of the set"));
    const shown = await tab.locator("#record-panel-transcript").innerText();
    const at = ["First message, about the plan.", "Second message, about the date.", "Third message, thanks."].map((s) => shown.indexOf(s));
    if (at.some((i) => i < 0) || !(at[0] < at[1] && at[1] < at[2])) fail(`the transcript does not read as the whole set in order: ${JSON.stringify(shown)}`);

    // What the recording was built from.
    await tab.getByRole("tab", { name: "About processing" }).click();
    const want = "Source files (in the order you set): 1. voice-1.opus; 2. voice-2.opus; 3. voice-3.opus";
    await tab.waitForFunction((w) => [...document.querySelectorAll(".about-source-files")].some((e) => e.textContent === w && e.offsetHeight > 0),
      want, { timeout: 5000 }).catch(async () => {
      fail(`About processing lacks ${JSON.stringify(want)}; has ${JSON.stringify(await tab.locator(".about-source-files").allInnerTexts())}`);
    });

    if (errors.length) fail("JS errors: " + JSON.stringify(errors));
  } finally {
    await context.close();
    stub.close();
    await browser.close();
  }
  return failures;
}
