// USER JOURNEY 3 — name the voices of a finished recording.
//
// A journey is a scenario that walks the product the way a person does
// (visible labels and clicks only, no calls into the page's functions) from the
// first action to the last. It is changed or removed only when the owner
// decides so; when the product changes under it, the product is wrong or the
// owner is asked, not the journey.
//
// The walk, at 375 px and at 1100 px:
//   open a recording from the Library -> the transcript says "Speaker 1" and
//   "Speaker 2" -> menu "Edit voices…" -> give the first voice an existing
//   person (Anna) and the second a new one (Boris) -> Save -> the transcript
//   on screen, the Speakers list, and what Copy and Save hand out all carry the
//   two names instead of "Speaker 1" / "Speaker 2".
import { launch } from "../harness.mjs";
import { startRecordServer, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, silentWav, statusFlags } from "../record-media-fixture.mjs";
import { errorWatcher, json, readJson, spies, taskOf } from "../journey-kit.mjs";

export const name = "journey-name-the-voices";

const REC_ID = "0a0a0a0a-3333-4000-8000-000000000001";
const TASK_ID = "0a0a0a0a-3333-4000-8000-0000000000a1";
const ANNA = "11111111-2222-3333-4444-555555555555";
const TITLE = "Weekly sync";
const FILE_ID = "0a0a0a0a-333";
const LINES = ["Hello, this is the weekly sync.", "Good, let us begin."];
const ANONYMOUS = `Speaker 1: ${LINES[0]}\nSpeaker 2: ${LINES[1]}`;
const NAMED = `Anna: ${LINES[0]}\nBoris: ${LINES[1]}`;

const blocks = (a, b) => [
  { label: a, speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text: LINES[0] }] },
  { label: b, speaker: "SPEAKER_01", sentences: [{ start: 2, end: 4, text: LINES[1] }] },
];
const speakers = (a, b) => ({
  diarized: true,
  speakers: [
    { label: "SPEAKER_00", display_label: "Speaker 1", name: a, share: 0.5, is_noise: false, order: 0 },
    { label: "SPEAKER_01", display_label: "Speaker 2", name: b, share: 0.5, is_noise: false, order: 1 },
  ],
});

async function startServer() {
  const live = { named: false, saves: [] };
  const task = taskOf(TASK_ID, REC_ID, "completed", { source_title: TITLE, capabilities: { can_resolve_speakers: true } });
  const rec = recording(REC_ID, {
    source_task_id: TASK_ID, title: TITLE, has_media: true, listed_at: "2026-12-22T10:05:00Z", seen_at: "2026-12-22T11:00:00Z",
  });
  const api = recordApi([rec], {});
  Object.assign(api, {
    "/api/presets": [], "/api/me/default_preset": {}, "/api/delivery-adapters": { adapters: [] },
    "/api/delivery-credentials": [], "/api/delivery-targets": [],
    "/api/tasks/count": { total: 0 },
    "/api/speakers": [{ id: ANNA, name: "Anna", sample_count: 2 }],
    "/api/status-config": { status_flags: statusFlags(), tasks_page_size: 10 },
    [`/api/tasks/${TASK_ID}`]: task,
    [`/api/tasks/${TASK_ID}/log`]: "log",
    [`/api/recordings/${REC_ID}/runs`]: [task],
    [`/api/tasks/${TASK_ID}/speaker-matches`]: {
      SPEAKER_00: { outcome: "miss", candidates: [], share: 0.5, seconds: 45, display_label: "Voice 1" },
      SPEAKER_01: { outcome: "miss", candidates: [], share: 0.5, seconds: 45, display_label: "Voice 2" },
    },
  });
  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(10) },
    async onRequest(req, res, { path, query }) {
      if (path === `/api/tasks/${TASK_ID}/speakers` && req.method === "POST") {
        live.saves.push(await readJson(req));
        live.named = true;
        // What the server does after a save: the transcript is rendered again.
        setTimeout(() => stub.push("transcript_updated", { task_id: TASK_ID, data: {} }), 50);
        return json(res, { results: {} });
      }
      if (path === `/api/recordings/${REC_ID}/entries`) return json(res, { blocks: live.named ? blocks("Anna", "Boris") : blocks("Speaker 1", "Speaker 2") });
      if (path === `/api/recordings/${REC_ID}/speakers`) return json(res, live.named ? speakers("Anna", "Boris") : speakers(null, null));
      if (path === `/api/recordings/${REC_ID}/text/raw`) return json(res, live.named ? NAMED : ANONYMOUS);
      if (path === "/api/recordings" && req.method === "GET") {
        const p = new URLSearchParams(query);
        const hit = !p.getAll("task_id").length || p.getAll("task_id").includes(TASK_ID);
        return json(res, { items: hit ? [rec] : [], total: hit ? 1 : 0 });
      }
      return false;
    },
  });
  return { stub, live };
}

async function walk(browser, width) {
  const failures = [];
  const fail = (msg) => failures.push(`${width}px: ${msg}`);
  const { stub, live } = await startServer();
  const context = await browser.newContext({ viewport: { width, height: 900 } });
  await context.addInitScript(spies);
  const { errors, watch } = errorWatcher();
  try {
    const page = await context.newPage();
    watch(page);
    await page.goto(stub.baseUrl, { waitUntil: "load" });
    await page.getByRole("tab", { name: "Library" }).click();
    const row = page.locator("#library-list .recording-row").filter({ hasText: TITLE });
    await row.first().waitFor({ timeout: 5000 }).catch(() => fail("the recording is not in the Library"));
    await waitUntil(() => stub.eventConnections() > 0, 5000);
    const [tab] = await Promise.all([context.waitForEvent("page"), row.first().getByRole("link", { name: TITLE }).click()]);
    watch(tab);
    await tab.waitForLoadState("load");
    await tab.getByRole("tab", { name: "Transcript" }).waitFor({ timeout: 8000 });
    const panel = tab.locator("#record-panel-transcript");
    await tab.waitForFunction(() => document.getElementById("record-panel-transcript")?.textContent.includes("Good, let us begin."), null, { timeout: 8000 })
      .catch(() => fail("the transcript did not show"));
    const before = await panel.innerText();
    if (!before.includes("Speaker 1") || !before.includes("Speaker 2")) fail(`before naming, the transcript says ${JSON.stringify(before)}`);
    await waitUntil(() => stub.eventConnections() > 0, 5000);

    // Edit voices from the menu.
    await tab.getByRole("button", { name: "More actions" }).first().click();
    await tab.getByRole("button", { name: /^Edit voices/ }).click();
    const dialog = tab.locator("#voice-resolution-dialog");
    await dialog.waitFor({ state: "visible", timeout: 4000 }).catch(() => fail("'Edit voices…' did not open a dialog"));
    const voice1 = dialog.locator(".voice-row").filter({ hasText: "Voice 1" });
    const voice2 = dialog.locator(".voice-row").filter({ hasText: "Voice 2" });
    await voice1.getByRole("combobox").selectOption({ label: "Anna" });
    await voice2.getByRole("combobox").selectOption({ label: "Add new person" });
    await voice2.getByPlaceholder("New person's name").fill("Boris");
    await dialog.getByRole("button", { name: "Save", exact: true }).click();
    await waitUntil(() => live.saves.length > 0, 4000);
    const by = Object.fromEntries((live.saves[0]?.resolutions || []).map((r) => [r.speaker_label, r]));
    if (by.SPEAKER_00?.speaker_id !== ANNA || by.SPEAKER_00?.action !== "bind_existing") fail(`Anna was saved as ${JSON.stringify(by.SPEAKER_00)}`);
    if (by.SPEAKER_01?.new_name !== "Boris" || by.SPEAKER_01?.action !== "bind_new") fail(`Boris was saved as ${JSON.stringify(by.SPEAKER_01)}`);
    await tab.waitForFunction(() => !document.getElementById("voice-resolution-dialog").open, null, { timeout: 4000 })
      .catch(() => fail("the dialog stayed open after Save"));

    // The names are in the transcript on screen ...
    await tab.waitForFunction(() => {
      const t = document.getElementById("record-panel-transcript")?.textContent || "";
      return t.includes("Anna") && t.includes("Boris") && !t.includes("Speaker 1");
    }, null, { timeout: 6000 }).catch(() => fail("the transcript on screen did not take the names"));
    const after = await panel.innerText();
    if (!after.includes("Anna") || !after.includes("Boris") || after.includes("Speaker 1") || after.includes("Speaker 2")) {
      fail(`after naming, the transcript says ${JSON.stringify(after)}`);
    }

    // ... in the Speakers list (a tab on a phone, a column on a desktop) ...
    if (width < 900) await tab.getByRole("tab", { name: "Speakers" }).click();
    await tab.waitForFunction(() => [...document.querySelectorAll(".record-speaker-name")].map((e) => e.textContent).join("|") === "Anna|Boris", null, { timeout: 4000 })
      .catch(async () => fail(`the Speakers list shows ${JSON.stringify(await tab.locator(".record-speaker-name").allInnerTexts())}`));
    if (width < 900) await tab.getByRole("tab", { name: "Transcript" }).click();

    // ... and in what leaves the page.
    await tab.getByRole("button", { name: /^Copy/ }).click();
    await tab.waitForFunction(() => window.__clip.length > 0, null, { timeout: 4000 }).catch(() => fail("nothing reached the clipboard"));
    const clip = await tab.evaluate(() => window.__clip);
    if (clip[clip.length - 1] !== NAMED) fail(`the clipboard holds ${JSON.stringify(clip[clip.length - 1])}`);
    await tab.getByRole("button", { name: /^Save/ }).click();
    await tab.waitForFunction(() => window.__saved.length > 0, null, { timeout: 4000 }).catch(() => fail("no file was saved"));
    const file = (await tab.evaluate(() => window.__saved)).pop();
    if (!file || file.text !== NAMED || file.name !== `transcript-${FILE_ID}.txt`) fail(`saved ${JSON.stringify(file)}`);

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
