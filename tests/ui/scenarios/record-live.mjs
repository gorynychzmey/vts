// The recording page follows its running task live (vts-0ze3, spec "Decided
// with Victor" item 2; anti-goal "losing the live view of a running task").
//
//  0. Opened by the TASK id while the library lists nothing for it (a task
//     has no text yet, so its recording is unlisted): the page finds the
//     recording through the by-task lookup and canonicalises the address.
//  1. A running task with no transcript and no media yet: the strip says
//     "Step 6 of 8: Segment transcription", "no longer available" is not
//     shown for media still to come. transcribe_progress grows the bar. A
//     runtime view that throws does not stop the views after it.
//  2. Two transcript_segment_text events stream into the transcript panel;
//     two segment_summary_text events stream into the Clean text tab.
//  3. transcript_updated (the stub now has entries) renders the cues and the
//     streaming text goes. Another task's transcript_updated is ignored.
//  4. Media appears: a step event, and the re-read says has_media. The media
//     element mounts, one transcript list stays, a click seeks.
//  5. A live rebuild keeps autoscroll on and the reader's scroll position; a
//     second rebuild numbers the cues 0..N again.
//  6. task_status completed: the strip goes, the Summary tab appears. A
//     burst of step events makes one re-read, not one per event.
//  7. After a reconnect, task_status archived is still handled: the media
//     goes, the transcript stays, a click plays nothing, and
//     transcript_updated still rebuilds the kept transcript.
import { launch } from "../harness.mjs";
import { startRecordServer, openRecordPage, waitUntil } from "../record-stub.mjs";
import { silentWav, recording, recordApi, answerLookup, statusFlags } from "../record-media-fixture.mjs";

export const name = "record-live";

const REC_ID = "0f0f0f0f-3333-4222-8333-000000000001";
const TASK_ID = "0f0f0f0f-3333-4222-8333-0000000000a1";
const OTHER_TASK = "0f0f0f0f-3333-4222-8333-0000000000ff";

const HEAD = ["download", "extract_audio", "trim_initial_silence", "segment_audio", "detect_language"];

// `count` blocks x 2 sentences, one every 2 s: 20 are taller than the
// transcript box.
function blocks(prefix, count = 20) {
  const out = [];
  for (let b = 0; b < count; b++) {
    const sentences = [];
    for (let s = 0; s < 2; s++) {
      const n = b * 2 + s;
      sentences.push({ start: n * 2, end: n * 2 + 2, text: `${prefix} ${n}` });
    }
    out.push({ label: `Speaker ${(b % 2) + 1}`, speaker: `SPEAKER_0${b % 2}`, sentences });
  }
  return out;
}

function json(res, body, status = 200) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(body));
}

export async function run() {
  const failures = [];
  const fail = (msg) => failures.push(msg);

  const rec = recording(REC_ID, {
    source_task_id: TASK_ID, state: "processing", has_transcript: false, has_media: false,
  });
  const task = {
    id: TASK_ID, status: "running", options: { prompts: [] }, capabilities: {},
    steps: [
      ...HEAD.map((name) => ({ name, status: "completed" })),
      { name: "transcribe_segments", status: "running" },
    ],
    progress: { transcribe: { current: 0, total: 10 } },
  };
  let entries = null; // null: 404, as before the transcript is assembled
  let summary = null;
  const api = recordApi([rec]);
  delete api[`/api/recordings/${REC_ID}`];
  api["/api/status-config"] = { status_flags: statusFlags() };

  const stub = await startRecordServer({
    api,
    media: { [`/api/recordings/${REC_ID}/media`]: silentWav(90) },
    onRequest: (req, res, { path }) => {
      if (req.method !== "GET") return false;
      if (path === `/api/recordings/${REC_ID}`) { json(res, rec); return true; }
      if (path === `/api/recordings/by-task/${TASK_ID}`) { json(res, rec); return true; }
      if (path === `/api/tasks/${TASK_ID}`) { json(res, task); return true; }
      if (path === `/api/recordings/${REC_ID}/entries`) {
        if (entries) json(res, { blocks: entries });
        else json(res, { detail: "Not Found" }, 404);
        return true;
      }
      if (path === `/api/recordings/${REC_ID}/text/summary`) {
        res.statusCode = summary ? 200 : 404;
        res.setHeader("Content-Type", summary ? "text/plain" : "application/json");
        res.end(summary || JSON.stringify({ detail: "Not Found" }));
        return true;
      }
      return answerLookup(res, path);
    },
  });
  const pathOf = (u) => u.split("?")[0];
  const count = (p) => stub.requests.filter((u) => pathOf(u) === p).length;
  const taskReads = () => count(`/api/tasks/${TASK_ID}`);
  const entryReads = () => count(`/api/recordings/${REC_ID}/entries`);

  const browser = await launch();
  try {
    const { page, errors } = await openRecordPage(browser, `${stub.baseUrl}/r/${TASK_ID}`, {
      // Not there yet while the task runs.
      allowStatus: (p, s) => s === 404 && /\/(entries|text\/(redacted|summary))$/.test(p),
    });
    const strip = () => page.evaluate(() => {
      const el = document.getElementById("record-progress");
      const bar = el.querySelector(".record-progress-bar");
      return {
        hidden: el.hidden,
        step: el.querySelector(".record-progress-step").textContent,
        width: parseFloat(bar.querySelector(".step-progress-fill").style.width),
        now: bar.getAttribute("aria-valuenow"),
      };
    });

    // ---- 0. opened by the task id ----
    if (!(await waitUntil(() => stub.eventConnections() >= 1, 5000))) fail("the page opened no event stream");
    const opened = await page.waitForFunction((tid) => {
      const nf = document.getElementById("record-not-found");
      if (nf && !nf.hidden) return "not-found";
      return location.pathname !== `/r/${tid}` ? location.pathname : false;
    }, TASK_ID, { timeout: 5000 }).then((h) => h.jsonValue(), () => "timeout");
    if (opened !== `/r/${REC_ID}`) {
      // Nothing after this can work on a page that did not open.
      fail(`opened by the task id: expected /r/${REC_ID}, got ${JSON.stringify(opened)}`);
      return failures;
    }
    if (count(`/api/recordings/by-task/${TASK_ID}`) !== 1) {
      fail(`by-task lookups: expected 1, got ${count(`/api/recordings/by-task/${TASK_ID}`)}`);
    }

    // ---- 1. the strip ----
    await page.waitForFunction(() => !document.getElementById("record-progress").hidden, null, { timeout: 5000 })
      .catch(() => {});
    const before = await strip();
    if (before.hidden) fail("a running task shows no progress strip");
    if (before.step !== "Step 6 of 8: Segment transcription") fail(`strip step line: ${JSON.stringify(before.step)}`);
    const note = await page.evaluate(() => document.getElementById("record-media-unavailable").hidden);
    if (!note) fail("a running task without media yet says its media is no longer available");

    // A view that throws, then a probe view after it.
    await page.evaluate((tid) => {
      registerRuntimeView(tid, { runtime: createRuntime({ id: tid, status: "running" }), render() { throw new Error("broken view"); } });
      window.__probe = { runtime: createRuntime({ id: tid, status: "running" }), renders: 0 };
      registerRuntimeView(tid, { runtime: window.__probe.runtime, render() { window.__probe.renders += 1; } });
    }, TASK_ID);
    stub.push("transcribe_progress", { task_id: TASK_ID, data: { segment_index: 5, total: 10 } });
    await page.waitForFunction((w) => {
      const fill = document.querySelector("#record-progress .step-progress-fill");
      return parseFloat(fill.style.width) > w;
    }, before.width, { timeout: 3000 }).catch(() => {});
    const after = await strip();
    if (!(after.width > before.width)) fail(`transcribe_progress did not grow the bar (${before.width}% -> ${after.width}%)`);
    if (String(Math.round(after.width)) !== after.now) fail(`bar width ${after.width}% vs aria-valuenow ${after.now}`);
    const probe = await page.evaluate(() => ({ current: window.__probe.runtime.transcribe.current, renders: window.__probe.renders }));
    if (probe.current !== 5 || probe.renders !== 1) {
      fail(`a throwing runtime view stopped the view after it: ${JSON.stringify(probe)}`);
    }

    // ---- 2. streaming text ----
    stub.push("transcript_segment_text", { task_id: TASK_ID, data: { text: "Hello there." } });
    stub.push("transcript_segment_text", { task_id: TASK_ID, data: { text: "General Kenobi." } });
    await page.waitForFunction(() => document.querySelector("#record-panel-transcript .record-streaming")?.textContent
      === "Hello there. General Kenobi.", null, { timeout: 3000 }).catch(() => {});
    const streamed = await page.evaluate(() => ({
      text: document.querySelector("#record-panel-transcript .record-streaming")?.textContent ?? null,
      note: document.querySelector("#record-panel-transcript .record-appears-after").hidden,
    }));
    if (streamed.text !== "Hello there. General Kenobi.") fail(`streamed transcript: ${JSON.stringify(streamed.text)}`);
    if (!streamed.note) fail("the 'appears once' note stays next to the streaming transcript");

    await page.click("#record-tab-redacted", { timeout: 2000 });
    await page.waitForSelector("#record-panel-redacted .record-appears-after", { timeout: 3000 }).catch(() => {});
    stub.push("segment_summary_text", { task_id: TASK_ID, data: { index: 0, total: 2, text: "Window one." } });
    stub.push("segment_summary_text", { task_id: TASK_ID, data: { index: 1, total: 2, text: "Window two." } });
    await page.waitForFunction(() => document.querySelector("#record-panel-redacted .record-streaming")?.textContent
      === "Window one.\n\nWindow two.", null, { timeout: 3000 }).catch(() => {});
    const clean = await page.evaluate(() => document.querySelector("#record-panel-redacted")?.textContent ?? null);
    if (clean !== "Window one.\n\nWindow two.") fail(`streamed clean text: ${JSON.stringify(clean)}`);
    await page.click("#record-tab-transcript", { timeout: 2000 });

    // ---- 3. transcript_updated ----
    entries = blocks("first");
    rec.has_transcript = true;
    const readsBeforeUpdate = entryReads();
    stub.push("transcript_updated", { task_id: TASK_ID });
    await page.waitForFunction(() => document.querySelectorAll("#record-panel-transcript .cue").length === 40,
      null, { timeout: 5000 }).catch(() => {});
    const cues = await page.evaluate(() => ({
      n: document.querySelectorAll("#record-panel-transcript .cue").length,
      streaming: document.querySelectorAll(".record-streaming").length,
      first: document.querySelector("#record-panel-transcript .cue")?.textContent ?? null,
    }));
    if (cues.n !== 40 || cues.first !== "first 0") fail(`after transcript_updated: ${JSON.stringify(cues)}`);
    // The clean text tab keeps its own stream; the transcript's is gone.
    if (cues.streaming !== 1) fail(`streaming blocks left after the transcript rendered: ${cues.streaming}, expected 1 (clean text)`);

    // (ported from player-behaviour) another task's event is not this page's.
    // First let the re-read the last event scheduled run its course.
    await page.waitForTimeout(700);
    // One event, one read of the entries (vts-w76h): the coalesced re-read
    // reloads the transcript, so the event must not read it a second time.
    if (entryReads() - readsBeforeUpdate !== 1) fail(`one transcript_updated read the entries ${entryReads() - readsBeforeUpdate} times, expected 1`);
    const readsBeforeOther = entryReads();
    entries = blocks("other");
    stub.push("transcript_updated", { task_id: OTHER_TASK });
    await page.waitForTimeout(600);
    const untouched = await page.evaluate(() => document.querySelector("#record-panel-transcript .cue")?.textContent ?? null);
    if (untouched !== "first 0") fail(`another task's transcript_updated rebuilt this page (${untouched})`);
    if (entryReads() !== readsBeforeOther) fail(`another task's transcript_updated read the entries (${readsBeforeOther} -> ${entryReads()})`);
    entries = blocks("first");

    // ---- 4. media appears ----
    // The reader has scrolled the transcript: the re-mount keeps the place.
    await page.evaluate(() => { document.querySelector("#record-panel-transcript .transcript").scrollTop = 250; });
    await page.waitForTimeout(200);
    rec.has_media = true;
    task.steps.find((s) => s.name === "transcribe_segments").status = "completed";
    task.steps.push({ name: "diarize", status: "running" });
    stub.push("step", { task_id: TASK_ID, data: { name: "diarize", status: "running" } });
    await page.waitForFunction(() => {
      const m = document.querySelector("#record-media-slot audio");
      return m && m.readyState >= 1;
    }, null, { timeout: 5000 }).catch(() => {});
    const mounted = await page.evaluate(() => ({
      media: document.querySelectorAll("#record-media-slot audio").length,
      slotHidden: document.getElementById("record-media-slot").hidden,
      noteHidden: document.getElementById("record-media-unavailable").hidden,
      toggleHidden: document.getElementById("record-autoscroll").hidden,
      lists: document.querySelectorAll("#record-panel-transcript .transcript").length,
      cues: document.querySelectorAll("#record-panel-transcript .cue").length,
      step: document.querySelector("#record-progress .record-progress-step").textContent,
      top: document.querySelector("#record-panel-transcript .transcript")?.scrollTop ?? null,
    }));
    const expectMounted = {
      media: 1, slotHidden: false, noteHidden: true, toggleHidden: false, lists: 1, cues: 40,
      step: "Step 7 of 8: Speaker detection", top: 250,
    };
    if (JSON.stringify(mounted) !== JSON.stringify(expectMounted)) {
      fail(`media appearing: ${JSON.stringify(mounted)}, expected ${JSON.stringify(expectMounted)}`);
    }
    if (mounted.media === 1) {
      await page.locator("#record-panel-transcript .cue", { hasText: /^first 10$/ }).click({ timeout: 3000 });
      const t = await page.evaluate(() => {
        const m = document.querySelector("#record-media-slot audio");
        const at = m.currentTime;
        m.pause();
        return at;
      });
      if (Math.abs(t - 20) > 0.5) fail(`a click on "first 10" after the media appeared seeks to ${t}, expected 20`);
    }

    // ---- 5. autoscroll survives a live rebuild; numbering 0..N twice ----
    // The first rebuild has as many sentences, and must leave the list where
    // the reader had it. The second is shorter while the list is scrolled to
    // its end: emptying the list clamps the scroll position, and that scroll
    // must not read as the reader's and switch autoscroll off.
    await page.waitForTimeout(1200); // the click's own smooth scroll settles
    const listState = () => page.evaluate(() => ({
      on: document.getElementById("record-autoscroll-toggle").checked,
      top: document.querySelector("#record-panel-transcript .transcript").scrollTop,
      cues: Array.from(document.querySelectorAll("#record-panel-transcript .cue"))
        .map((c) => [c.getAttribute("data-cue"), c.textContent]),
    }));
    const rebuild = async (prefix, count, scrollTo) => {
      await page.evaluate((to) => {
        const list = document.querySelector("#record-panel-transcript .transcript");
        list.scrollTop = to === "end" ? list.scrollHeight : to;
      }, scrollTo);
      await page.waitForTimeout(300);
      // Our own scroll above is a reader's: switch autoscroll back on.
      await page.evaluate(() => { document.getElementById("record-autoscroll-toggle").checked = true; });
      const top = (await listState()).top;
      entries = blocks(prefix, count);
      stub.push("transcript_updated", { task_id: TASK_ID });
      await page.waitForFunction((p) => document.querySelector("#record-panel-transcript .cue")?.textContent === `${p} 0`,
        prefix, { timeout: 3000 }).catch(() => {});
      await page.waitForTimeout(400);
      const state = await listState();
      const expected = Array.from({ length: count * 2 }, (_, n) => [String(n), `${prefix} ${n}`]);
      if (JSON.stringify(state.cues) !== JSON.stringify(expected)) {
        fail(`after the "${prefix}" rebuild the cues are not 0..${count * 2 - 1}: ${JSON.stringify(state.cues.slice(0, 4))}…`);
      }
      if (!state.on) fail(`the "${prefix}" rebuild switched autoscroll off`);
      return { before: top, after: state.top };
    };
    const same = await rebuild("rebuilt", 20, 300);
    if (same.before !== 300 || same.after !== 300) fail(`a rebuild of the same length moved the transcript (${same.before} -> ${same.after})`);
    await rebuild("again", 12, "end");

    // ---- 6. done; a burst makes one re-read ----
    await page.waitForTimeout(500);
    const readsBeforeBurst = taskReads();
    task.status = "completed";
    task.steps.forEach((s) => { s.status = "completed"; });
    task.steps.push({ name: "merge_transcript", status: "completed" });
    Object.assign(rec, { state: "complete", has_summary: true });
    summary = "The summary.";
    for (const name of ["diarize", "merge_transcript"]) {
      stub.push("step", { task_id: TASK_ID, data: { name, status: "completed" } });
    }
    stub.push("task_status", { task_id: TASK_ID, data: { status: "completed" } });
    await page.waitForFunction(() => document.getElementById("record-progress").hidden
      && !!document.getElementById("record-tab-summary"), null, { timeout: 5000 }).catch(() => {});
    const done = await page.evaluate(() => ({
      strip: document.getElementById("record-progress").hidden,
      summaryTab: !!document.getElementById("record-tab-summary"),
    }));
    if (!done.strip || !done.summaryTab) fail(`after completed: ${JSON.stringify(done)} (strip hidden, Summary tab)`);
    await page.waitForTimeout(800);
    if (taskReads() - readsBeforeBurst !== 1) {
      fail(`a burst of 3 events read the task ${taskReads() - readsBeforeBurst} times, expected 1`);
    }

    // ---- 7. after a reconnect: archived ----
    const connections = stub.eventConnections();
    stub.dropEvents();
    if (!(await waitUntil(() => stub.eventConnections() > connections, 6000))) fail("the page did not reconnect");
    // The reconnect's own re-read, then quiet.
    const resynced = await waitUntil(() => taskReads() > readsBeforeBurst + 1, 3000);
    if (!resynced) fail("the reconnect did not re-read the recording");
    await page.waitForTimeout(500);
    const readsBeforeArchive = taskReads();
    await page.evaluate(() => { window.__removedMedia = document.querySelector("#record-media-slot audio"); });
    // The recording still says has_media (the files may outlive the
    // archive): the page goes by the status and does not bring it back.
    task.status = "archived";
    stub.push("task_status", { task_id: TASK_ID, data: { status: "archived" } });
    await page.waitForFunction(() => !document.querySelector("#record-media-slot audio"), null, { timeout: 3000 })
      .catch(() => {});
    if (!(await waitUntil(() => taskReads() > readsBeforeArchive, 3000))) fail("task_status after the reconnect was not handled");
    const archived = await page.evaluate(() => ({
      media: document.querySelectorAll("audio, video").length,
      note: document.querySelector("#record-media-unavailable:not([hidden])")?.textContent.trim() ?? null,
      cues: document.querySelectorAll("#record-panel-transcript .cue").length,
    }));
    const expectArchived = { media: 0, note: "This media is no longer available.", cues: 24 };
    if (JSON.stringify(archived) !== JSON.stringify(expectArchived)) {
      fail(`archived: ${JSON.stringify(archived)}, expected ${JSON.stringify(expectArchived)}`);
    }
    // (ported) a click on a sentence plays nothing.
    await page.locator("#record-panel-transcript .cue").nth(3).click({ timeout: 2000 });
    const played = await page.waitForFunction(() => window.__removedMedia && !window.__removedMedia.paused,
      null, { timeout: 1000 }).then(() => true, () => false);
    if (played) fail("archived: clicking a sentence started the removed media");
    // (ported) transcript_updated still rebuilds the kept transcript.
    entries = blocks("kept");
    stub.push("transcript_updated", { task_id: TASK_ID });
    const kept = await page.waitForFunction(() => document.querySelector("#record-panel-transcript .cue")?.textContent === "kept 0",
      null, { timeout: 3000 }).then(() => true, () => false);
    if (!kept) fail("archived: transcript_updated no longer rebuilds the kept transcript");

    if (errors.length) fail(errors.join("; "));
    await page.close();
  } finally {
    await browser.close();
    stub.close();
  }
  return failures;
}
