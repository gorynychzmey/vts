// The recording page follows the recording's newest run (vts-6ybt, spec
// decisions 16 and 19). A rerun shows only its own state: outputs it has not
// produced yet say "appears after …", never the previous version's text. A
// rerun that fails is parked: the server restores the previous version, the
// page shows it again in full and About processing shows the failed run as
// the newest; the page still follows that run, so its Retry is seen live.
//
// One page, one recording, the server's rules played by the stub: at most
// one unfinished run; a start points the recording at the new run and makes
// the outputs it recomputes 404; a completed rerun makes the recording New
// again (seen_at null); a failure restores the previous version before the
// event goes out.
//
//  1. Run 1 is complete and unseen: the page shows its transcript and its
//     prompt result, and marks it seen once.
//  2. Events of a task that is not this recording's (another recording's
//     run). An event that names its recording (data.recording_id) is
//     ignored without a read. An older payload without it: one re-read finds
//     that out; its next event reads nothing.
//  3. Run 2 is started from another tab (an event for a run the page does not
//     know): picked up without a reload. Run 1's transcript goes, the
//     transcript says when it appears, the prompt the run will produce has
//     its tab (named from the prompt list) saying when it appears — the
//     vendor summary prompt is the Summary tab, not a prompt tab — and About
//     processing's newest entry is run 2, queued. A prompt tab read under
//     run 1 no longer holds run 1's result.
//  4. Run 2's events update About processing's newest entry (running) and
//     the progress strip shows.
//  5. Run 2 completes while the page is open: its text shows and the
//     recording is marked seen again — exactly once more.
//  6. Run 3 is started elsewhere (the first re-read cannot read the runs,
//     and the page follows run 3 all the same) and fails: the restored version (run 2's
//     text and prompt result) shows again, no "appears after", About
//     processing shows run 3 failed as the newest, and the ⋮ menu offers no
//     action of the failed run on the restored content.
//     A re-read whose read of the runs fails keeps following run 3: the
//     header still says failed and the menu still offers nothing of it.
//  7. Run 3 is retried: the page follows it (running, the strip shows, the
//     transcript says when it appears again).
//  8. The retried run 3 is cancelled (deleted): the server restores run 2's
//     version, and the page shows it again with nothing of run 3. Run 4,
//     started elsewhere after that, is followed: its streamed text shows.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { recording, recordApi, answerLookup } from "../record-media-fixture.mjs";

export const name = "record-follows-rerun";

const base = "0d0d0d0d-6666-4333-8444-0000000000";
const REC = `${base}01`;
const RUN1 = `${base}a1`;
const RUN2 = `${base}a2`;
const RUN3 = `${base}a3`;
const RUN4 = `${base}a4`;
const FOREIGN = `${base}f1`;
// A run of another recording whose events name that recording.
const FOREIGN_NAMED = `${base}f2`;
const OTHER_REC = `${base}02`;
const PROMPT = { source: "user", id: "u1" };
// A prompt only run 3 asks for (its selection was changed: u1 out, u2 in).
const OTHER_PROMPT = { source: "user", id: "u2" };
// The vendor summary: an ordinary prompt row the prompt list marks as system.
const SUMMARY_PROMPT = { source: "user", id: "s1" };
const PROMPT_RESULT = { source: "user", id: "u1", name: "My memo", status: "completed" };

const TRANSCRIPT_NOTE = "The transcript appears once the speech is recognised.";
const PROMPT_NOTE = "This result appears once the transcript is finished.";

function blocks(text) {
  return [{ label: "Speaker 1", speaker: "SPEAKER_00", sentences: [{ start: 0, end: 2, text }] }];
}

function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

function makeRun(id, status, created, extra = {}) {
  return {
    id, status, queue: null, queue_position: null, source_url: "http://x/recording.wav",
    created_at: created, updated_at: created,
    options: { transcript: true, diarize: false, prompts: [PROMPT] },
    steps: [], capabilities: {}, progress: {}, stats: {},
    ...extra,
  };
}

// A rerun's options, as the server stores them.
function rerunOptions(baseVersion, prompts = [PROMPT]) {
  return { transcript: true, diarize: false, prompts, start_stage: "transcription", base_version: baseVersion };
}

// A run whose menu would offer its own actions: restart summary, apply a
// prompt, edit voices.
const ALL_CAPS = { can_restart_summary: true, can_restart_final_summary: true, can_resolve_speakers: true };

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);

  // The server's state, changed by the scenario as the server would.
  const s = {
    rec: recording(REC, {
      seen_at: null, has_media: false, source_task_id: RUN1,
      prompt_results: [PROMPT_RESULT],
    }),
    transcript: "run one text",
    memo: "run one memo",
    runs: [makeRun(RUN1, "completed", "2026-12-01T10:00:00Z")],
  };
  const tasks = () => Object.fromEntries(s.runs.map((r) => [r.id, r]));

  const api = recordApi([s.rec]);
  api["/api/prompts"] = [
    { source: "user", id: "u1", name: "My memo", editable: true },
    { source: "user", id: "u2", name: "Action items", editable: true },
    { source: "user", id: "s1", name: "Summary", editable: false, is_system: true },
  ];
  const count = (p) => stub.requests.filter((u) => u.split("?")[0] === p).length;
  const seenPosts = () => count(`/api/recordings/${REC}/seen`);
  const runsReads = () => count(`/api/recordings/${REC}/runs`);
  const recReads = () => count(`/api/recordings/${REC}`);

  const stub = await startRecordServer({
    api,
    onRequest(req, res, { path }) {
      if (req.method === "POST" && path === `/api/recordings/${REC}/seen`) {
        // Answered as the server does; the stub's record stays unseen, so a
        // page that posted again on every re-read would show it.
        json(res, { seen_at: "2026-12-15T10:00:00Z" });
        return true;
      }
      if (req.method !== "GET") return false;
      if (path === `/api/recordings/${REC}`) { json(res, s.rec); return true; }
      if (path === `/api/recordings/${REC}/runs`) {
        if (s.runsFail) json(res, { detail: "runs read failed" }, 500);
        else json(res, s.runs);
        return true;
      }
      if (path === `/api/recordings/${REC}/entries`) {
        if (s.rec.has_transcript) json(res, { blocks: blocks(s.transcript) });
        else json(res, { detail: "Transcript not found" }, 404);
        return true;
      }
      if (path === `/api/recordings/${REC}/results/user/u1`) {
        if (s.rec.prompt_results.length) json(res, s.memo);
        else json(res, { detail: "Result not found" }, 404);
        return true;
      }
      const task = path.startsWith("/api/tasks/") ? tasks()[decodeURIComponent(path.split("/")[3])] : null;
      if (task && path.split("/").length === 4) { json(res, task); return true; }
      if (task && path.endsWith("/log")) { json(res, `the log, read through ${task.id}`); return true; }
      if (path === `/api/tasks/${FOREIGN}`) { json(res, { detail: "Task not found" }, 404); return true; }
      return answerLookup(res, path);
    },
  });
  const browser = await launch();
  // As the server sends them: every task_status names the run's recording.
  // `recordingId: null` sends an older payload without the field.
  const push = (taskId, status, recordingId = REC) => waitUntil(
    () => stub.eventConnections() > 0 && stub.push("task_status", {
      task_id: taskId,
      data: recordingId === null ? { status } : { status, recording_id: recordingId },
    }), 5000,
  );

  const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${REC}`, {
    // The outputs a running rerun has not written yet answer 404, as the
    // server's readers do.
    allowStatus: (p, status) => status === 404 && (
      p === `/api/recordings/${REC}/entries` || p === `/api/recordings/${REC}/results/user/u1`
      || p === `/api/recordings/${REC}/results/user/u2` || p === `/api/recordings/${REC}/text/summary`
      || p === `/api/recordings/${REC}/text/redacted`
      || p === `/api/tasks/${FOREIGN}`)
      || (status === 500 && p === `/api/recordings/${REC}/runs`),
  });

  // What the page shows: the transcript panel's text and note, the tabs, the
  // open prompt tab, the newest run in About processing, the strip.
  const view = () => page.evaluate(() => {
    const panel = document.getElementById("record-panel-transcript");
    const note = panel.querySelector(".record-appears-after");
    const list = panel.querySelector(".transcript");
    const runs = [...document.querySelectorAll("#record-panel-processing details.record-run")];
    const prompt = document.getElementById("record-panel-prompt_user-u1");
    return {
      transcript: list ? list.textContent : "",
      note: note && !note.hidden ? note.textContent.trim() : null,
      tabs: [...document.querySelectorAll("#record-tabs .tab-btn")].map((b) => b.dataset.tab),
      prompt: prompt ? prompt.textContent.trim() : null,
      runs: runs.map((d) => `${d.dataset.taskId}:${d.querySelector(".task-status")?.className || ""}`),
      strip: !document.getElementById("record-progress").hidden,
      menu: [...document.querySelectorAll("#record-actions .record-menu .menu-item")]
        .filter((b) => !b.hidden).map((b) => b.dataset.action),
    };
  });
  const until = (pred, ms = 5000, arg = null) => page.waitForFunction(pred, arg, { timeout: ms }).then(() => true, () => false);
  const openTab = (name) => page.click(`#record-tab-${name}`);
  const describe = async () => JSON.stringify(await view());

  try {
    // 1
    const up = await until(() => document.getElementById("record-panel-transcript")?.textContent.includes("run one text"), 8000);
    if (!up) throw new Error(`setup: the page never showed run 1's transcript: ${await describe()}`);
    if (!(await waitUntil(() => seenPosts() === 1, 3000))) fail(`1: run 1 complete and unseen: expected one POST /seen, got ${seenPosts()}`);
    await openTab("prompt_user-u1");
    if (!(await until(() => document.getElementById("record-panel-prompt_user-u1")?.textContent.trim() === "run one memo"))) {
      fail(`1: the prompt tab does not show run 1's result: ${await describe()}`);
    }
    await openTab("processing");

    // 2
    {
      // Another recording's run, named: nothing is read. The bounded wait is
      // longer than the re-read's coalescing (300 ms).
      const runs = runsReads();
      const recs = recReads();
      await push(FOREIGN_NAMED, "queued", OTHER_REC);
      await push(FOREIGN_NAMED, "running", OTHER_REC);
      if (await waitUntil(() => runsReads() > runs || recReads() > recs, 1200)) {
        fail(`2: an event naming another recording re-read the page (${runsReads() - runs} runs reads, ${recReads() - recs} recording reads)`);
      }
    }
    {
      // An older payload without recording_id: read once to find out.
      const before = runsReads();
      await push(FOREIGN, "queued", null);
      if (!(await waitUntil(() => runsReads() === before + 1, 3000))) {
        fail(`2: an event for a run the page does not know did not re-read the runs once (${runsReads() - before} reads)`);
      }
      await push(FOREIGN, "running", null);
      // Nothing to wait on but the absence of a read: bounded.
      if (await waitUntil(() => runsReads() > before + 1, 1200)) {
        fail(`2: a task found foreign was re-read again on its next event (${runsReads() - before} reads)`);
      }
    }

    // 3
    s.runs = [makeRun(RUN2, "queued", "2026-12-10T10:00:00Z", { options: rerunOptions("v1", [PROMPT, SUMMARY_PROMPT]), capabilities: ALL_CAPS }), ...s.runs];
    s.rec = { ...s.rec, source_task_id: RUN2, has_transcript: false, prompt_results: [], state: "processing" };
    {
      const before = recReads();
      await push(RUN2, "queued");
      if (!(await waitUntil(() => recReads() > before, 3000))) fail("3: an event for a run started elsewhere did not re-read the recording");
    }
    if (!(await until(() => document.querySelector("#record-panel-processing details.record-run")?.dataset.taskId?.endsWith("a2")))) {
      fail(`3: About processing never showed run 2 as the newest: ${await describe()}`);
    }
    await openTab("processing");
    if (!(await until(() => !document.getElementById("record-panel-transcript").textContent.includes("run one text")))) {
      fail(`3: run 1's transcript stayed on the page while run 2 runs: ${await describe()}`);
    }
    {
      const v = await view();
      if (v.note !== TRANSCRIPT_NOTE) fail(`3: transcript note = ${JSON.stringify(v.note)}, expected ${JSON.stringify(TRANSCRIPT_NOTE)}`);
      const prompts = v.tabs.filter((tab) => tab.startsWith("prompt_"));
      if (JSON.stringify(prompts) !== JSON.stringify(["prompt_user-u1"])) fail(`3: prompt tabs while run 2 runs = ${JSON.stringify(prompts)}, expected ["prompt_user-u1"]`);
      if (!v.tabs.includes("summary")) fail(`3: no Summary tab for the summary run 2 will write: ${JSON.stringify(v.tabs)}`);
      if (v.prompt !== null && v.prompt.includes("run one memo")) fail("3: the prompt tab still holds run 1's result while run 2 runs");
      const label = await page.evaluate(() => document.getElementById("record-tab-prompt_user-u1")?.textContent);
      if (label !== "My memo") fail(`3: the pending prompt tab is labelled ${JSON.stringify(label)}, expected "My memo"`);
      if (v.runs[0] !== `${RUN2}:task-status status-queued`) fail(`3: newest run = ${v.runs[0]}`);
    }
    if ((await view()).tabs.includes("prompt_user-u1")) {
      await openTab("prompt_user-u1");
      if (!(await page.waitForFunction((note) => document.getElementById("record-panel-prompt_user-u1")?.textContent.trim() === note, PROMPT_NOTE, { timeout: 5000 }).then(() => true, () => false))) {
        fail(`3: the prompt tab does not say when its result appears: ${JSON.stringify((await view()).prompt)} (expected ${JSON.stringify(PROMPT_NOTE)})`);
      }
      await openTab("processing");
    }

    // 4
    s.runs = [{ ...s.runs[0], status: "running" }, ...s.runs.slice(1)];
    await push(RUN2, "running");
    if (!(await until(() => document.querySelector("#record-panel-processing details.record-run .task-status")?.classList.contains("status-running")))) {
      fail(`4: run 2's event did not update About processing's newest entry: ${await describe()}`);
    }
    if (!(await until(() => !document.getElementById("record-progress").hidden))) fail(`4: the strip does not show while run 2 runs: ${await describe()}`);

    // 5
    s.runs = [{ ...s.runs[0], status: "completed" }, ...s.runs.slice(1)];
    s.transcript = "run two text";
    s.memo = "run two memo";
    s.rec = { ...s.rec, has_transcript: true, prompt_results: [PROMPT_RESULT], state: "complete", seen_at: null };
    await push(RUN2, "completed");
    if (!(await until(() => document.getElementById("record-panel-transcript").textContent.includes("run two text")))) {
      fail(`5: run 2's transcript never showed: ${await describe()}`);
    }
    if (!(await waitUntil(() => seenPosts() === 2, 4000))) fail(`5: watching run 2 complete did not mark the recording seen again (${seenPosts()} POST in all)`);
    {
      const before = recReads();
      await push(RUN2, "completed");
      if (!(await waitUntil(() => recReads() > before, 4000))) fail("5: a later event did not re-read the page");
      if (seenPosts() !== 2) fail(`5: expected exactly two POST /seen in all, got ${seenPosts()}`);
    }

    // 6
    s.runs = [makeRun(RUN3, "queued", "2026-12-12T10:00:00Z", { options: rerunOptions("v2", [OTHER_PROMPT]), capabilities: ALL_CAPS }), ...s.runs];
    s.rec = { ...s.rec, source_task_id: RUN3, has_transcript: false, prompt_results: [], state: "processing" };
    {
      // The first re-read cannot read the runs: the page leaves the finished
      // run 2 for the recording's own run 3 all the same.
      s.runsFail = true;
      const before = runsReads();
      await push(RUN3, "queued");
      if (!(await waitUntil(() => runsReads() > before, 3000))) fail("6: run 3's event did not re-read the runs");
      if (!(await until((note) => {
        const el = document.querySelector("#record-panel-transcript .record-appears-after");
        return el && !el.hidden && el.textContent.trim() === note;
      }, 5000, TRANSCRIPT_NOTE))) {
        fail(`6: after a failed runs read the page does not follow the started run 3: ${await describe()}`);
      }
      s.runsFail = false;
    }
    await push(RUN3, "queued");
    if (!(await until(() => document.querySelector("#record-panel-processing details.record-run")?.dataset.taskId?.endsWith("a3")))) {
      fail(`6: run 3 started elsewhere was not picked up: ${await describe()}`);
    }
    if (!(await until(() => !document.getElementById("record-panel-transcript").textContent.includes("run two text")))) {
      fail(`6: run 2's transcript stayed while run 3 runs: ${await describe()}`);
    }
    {
      // The tabs are run 3's prompts: the one it asks for, not the one it dropped.
      const v = await view();
      const prompts = v.tabs.filter((tab) => tab.startsWith("prompt_"));
      if (JSON.stringify(prompts) !== JSON.stringify(["prompt_user-u2"])) fail(`6: prompt tabs while run 3 runs = ${JSON.stringify(prompts)}, expected ["prompt_user-u2"]`);
    }
    // It fails: the server restores run 2's version before the event.
    s.runs = [{ ...s.runs[0], status: "failed", error_message: "boom", options: { ...s.runs[0].options, base_restored: true } }, ...s.runs.slice(1)];
    s.rec = { ...s.rec, source_task_id: RUN2, has_transcript: true, prompt_results: [PROMPT_RESULT], state: "incomplete" };
    await push(RUN3, "failed");
    if (!(await until(() => document.getElementById("record-panel-transcript").textContent.includes("run two text")))) {
      fail(`6: the restored transcript never showed again: ${await describe()}`);
    }
    if (!(await until(() => document.querySelector("#record-panel-processing details.record-run .task-status")?.classList.contains("status-failed")))) {
      fail(`6: About processing does not show run 3 failed as the newest: ${await describe()}`);
    }
    {
      const v = await view();
      if (v.note !== null) fail(`6: "appears after" shows over the restored transcript: ${JSON.stringify(v.note)}`);
      // The restored version's prompt result, and no tab for the prompt only
      // the failed run asked for.
      const prompts = v.tabs.filter((tab) => tab.startsWith("prompt_"));
      if (JSON.stringify(prompts) !== JSON.stringify(["prompt_user-u1"])) fail(`6: prompt tabs after run 3 failed = ${JSON.stringify(prompts)}, expected ["prompt_user-u1"]`);
      if (v.runs[0] !== `${RUN3}:task-status status-failed`) fail(`6: newest run = ${v.runs[0]}`);
      if (v.strip) fail("6: the strip shows for a failed run");
      // The header says what the Library row says: the newest run failed.
      const chip = await page.evaluate(() => document.querySelector(".record-status")?.textContent.trim() || null);
      if (chip !== "failed") fail(`6: the header chip reads ${JSON.stringify(chip)}, expected "failed"`);
      for (const action of ["restart", "apply", "edit_voices"]) {
        if (v.menu.includes(action)) fail(`6: the menu offers "${action}" of the failed run over the restored content: ${JSON.stringify(v.menu)}`);
      }
    }
    if ((await view()).tabs.includes("prompt_user-u1")) {
      await openTab("prompt_user-u1");
      if (!(await until(() => document.getElementById("record-panel-prompt_user-u1")?.textContent.trim() === "run two memo"))) {
        fail(`6: the prompt tab does not show the restored result: ${JSON.stringify((await view()).prompt)}`);
      }
      await openTab("processing");
    }
    if (seenPosts() !== 2) fail(`6: expected two POST /seen in all after run 3 failed, got ${seenPosts()}`);
    {
      // The re-read's /runs read fails: the page keeps following run 3, not
      // the recording's own run 2. The new title says the re-read happened.
      s.runsFail = true;
      s.rec = { ...s.rec, title: "Renamed meanwhile" };
      const before = runsReads();
      await push(RUN3, "failed");
      if (!(await until(() => document.getElementById("record-title")?.textContent === "Renamed meanwhile"))) {
        fail(`6: the page was not re-read after run 3's event: ${await describe()}`);
      }
      if (runsReads() <= before) fail("6: the re-read did not read the runs");
      s.runsFail = false;
      const v = await view();
      const chip = await page.evaluate(() => document.querySelector(".record-status")?.textContent.trim() || null);
      if (chip !== "failed") fail(`6: after a failed runs read the header chip reads ${JSON.stringify(chip)}, expected "failed"`);
      for (const action of ["restart", "apply", "edit_voices"]) {
        if (v.menu.includes(action)) fail(`6: after a failed runs read the menu offers "${action}": ${JSON.stringify(v.menu)}`);
      }
      if (v.runs[0] !== `${RUN3}:task-status status-failed`) fail(`6: after a failed runs read the newest run = ${v.runs[0]}`);
    }

    // 7
    s.runs = [{ ...s.runs[0], status: "running", error_message: null }, ...s.runs.slice(1)];
    s.rec = { ...s.rec, source_task_id: RUN3, has_transcript: false, prompt_results: [], state: "processing" };
    await push(RUN3, "running");
    if (!(await until(() => document.querySelector("#record-panel-processing details.record-run .task-status")?.classList.contains("status-running")))) {
      fail(`7: the retried run 3 was not followed: ${await describe()}`);
    }
    if (!(await until(() => !document.getElementById("record-progress").hidden))) fail(`7: the strip does not show for the retried run: ${await describe()}`);
    {
      const prompts = (await view()).tabs.filter((tab) => tab.startsWith("prompt_"));
      if (JSON.stringify(prompts) !== JSON.stringify(["prompt_user-u2"])) fail(`7: prompt tabs while the retried run 3 runs = ${JSON.stringify(prompts)}, expected ["prompt_user-u2"]`);
    }
    if (!(await until(() => {
      const note = document.querySelector("#record-panel-transcript .record-appears-after");
      return note && !note.hidden && !document.getElementById("record-panel-transcript").textContent.includes("run two text");
    }))) fail(`7: the retried run's transcript does not say when it appears: ${await describe()}`);

    // 8
    s.runs = s.runs.filter((r) => r.id !== RUN3);
    s.rec = { ...s.rec, source_task_id: RUN2, has_transcript: true, prompt_results: [PROMPT_RESULT], state: "complete" };
    await push(RUN3, "deleted");
    if (!(await until(() => document.getElementById("record-panel-transcript").textContent.includes("run two text")))) {
      fail(`8: the restored transcript never showed after run 3 was cancelled: ${await describe()}`);
    }
    if (!(await until(() => document.querySelector("#record-panel-processing details.record-run")?.dataset.taskId?.endsWith("a2")))) {
      fail(`8: About processing still shows the cancelled run 3: ${await describe()}`);
    }
    {
      const v = await view();
      const prompts = v.tabs.filter((tab) => tab.startsWith("prompt_"));
      if (v.note !== null) fail(`8: "appears after" shows over the restored transcript: ${JSON.stringify(v.note)}`);
      if (JSON.stringify(prompts) !== JSON.stringify(["prompt_user-u1"])) fail(`8: prompt tabs after the cancel = ${JSON.stringify(prompts)}, expected ["prompt_user-u1"]`);
      if (v.strip) fail("8: the strip shows after the run was cancelled");
      if (v.runs[0] !== `${RUN2}:task-status status-completed`) fail(`8: newest run = ${v.runs[0]}`);
    }
    s.runs = [makeRun(RUN4, "running", "2026-12-14T10:00:00Z", { options: rerunOptions("v3"), capabilities: ALL_CAPS }), ...s.runs];
    s.rec = { ...s.rec, source_task_id: RUN4, has_transcript: false, prompt_results: [], state: "processing" };
    await push(RUN4, "running");
    if (!(await until(() => !document.getElementById("record-progress").hidden))) fail(`8: run 4, started after the cancel, was not followed: ${await describe()}`);
    if (!(await until(() => !document.getElementById("record-panel-transcript").textContent.includes("run two text")))) {
      fail(`8: run 2's transcript stayed while run 4 runs: ${await describe()}`);
    }
    // Only the followed run's text streams in.
    await waitUntil(() => stub.push("transcript_segment_text", { task_id: RUN4, data: { text: "streamed four" } }), 5000);
    if (!(await until(() => document.getElementById("record-panel-transcript").textContent.includes("streamed four")))) {
      fail(`8: run 4's recognised text does not stream in: ${await describe()}`);
    }
  } catch (err) {
    fail(String(err && err.message ? err.message : err));
  } finally {
    if (errors.length) fail(`page errors: ${errors.join("; ")}`);
    await page.close();
    await browser.close();
    stub.close();
  }
  return failures;
}
