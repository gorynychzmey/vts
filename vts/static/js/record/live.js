// record/live.js — the recording page follows its running task live: the
// progress strip above the media, text that streams in, the transcript and
// results as they land, status changes, and "Resolve voices (N)" when the
// task waits for voice labels.
// ES module. It uses the classic scripts' globals: the event registry
// (onServerEvent, registerRuntimeView), the card's runtime and its readers
// (createRuntime, resolveActiveStep, computeOverallProgress, stepText),
// statusPred, openVoiceDialog, reprocessRefusalText, showToast and t — all defined by the time a module runs.
//
// The page follows one run, ctx.task (record/task-state.js followedRunId):
// the newest run while it is in Processing, otherwise the run the recording's
// content came from. Each re-read decides it again, so a rerun is followed
// from its first event, and a failed rerun stays followed until Retry.
// An event about another run of this recording (an older one, a new one
// started from another tab or by MCP) re-reads the page. A task_status event
// names its run's recording (data.recording_id): another recording's is
// ignored without a read. An older payload without it, about a task the page
// does not know, re-reads the page once, to find out whether it is a new run
// of this recording — then it is followed — or another recording's.
//
// What the events do (each only for the run the page follows):
//   media_progress, transcribe_progress, …  patch the strip's runtime through
//                        the same patchers the task card uses (it is a
//                        registered runtime view)
//   task_status, step    re-read the recording and the task (ctx.refresh),
//                        coalesced; archived / canceled take the media away
//                        at once; deleted turns the page into a detached
//                        recording (the run leaves About processing, no
//                        task actions, no strip), and
//                        one re-read finds out whether the recording went too.
//                        With edit_refused, a change to the run accepted
//                        earlier (the dialog's Start answered 202) was not
//                        applied: a toast says why
//   transcript_segment_text  streams into the transcript panel until the
//                        transcript has blocks
//   segment_summary_text the clean text, one window at a time: the event
//                        carries what the pipeline appends to the redacted
//                        transcript, so it streams into the Clean text tab
//   delivery             any run of this recording: re-reads it (its runs
//                        carry the deliveries)
//   recording_deleted    this recording: re-reads it, which finds it gone (it
//                        may have had no run whose task_status would say so)
//   transcript_updated   re-reads the recording, its transcript with it
//                        (coalesced; a voice resolution renames speakers)
// A reconnect re-reads everything through record.js's onEventsResync.
import { taskUnfinished } from "./task-state.js";

// Events come in bursts (a step completing, the next starting, a status):
// one re-read for the burst, not one per event.
const REFRESH_COALESCE_MS = 300;

// A re-read that failed (the server restarting, a proxy answering for it) is
// tried again by itself, backing off: an event may never come to trigger it.
const RETRY_FIRST_MS = 1000;
const RETRY_MAX_MS = 30000;

// The runtime fields only events fill; a re-read of the task does not carry
// them, so taking the read's values would throw the live progress away.
const LIVE_ONLY_FIELDS = ["download", "segment", "diarize", "mediaPhase", "llamaStatus"];

// A stage's progress from the read, unless the events are already further.
function laterStage(read, live) {
  if (live && read && live.total === read.total && live.current > read.current) return live;
  return read;
}

// Mount the strip, the voice action and the event handlers, once per page;
// ctx = {recording, task, speakers, media, tabs, refresh, render, ...}.
// The handlers stay for the page's life and read ctx when an event comes,
// so a task that finished and is restarted (⋮ → Process again…) is followed
// again. Returns
//   refresh()  follow ctx.task as it is now (record.js calls it after every
//              re-read and on a locale switch)
//   resync()   re-read after a reconnect, coalesced with the events' re-reads
//   markGone() the recording is gone: stop re-reading and following
export function mountLive(ctx) {
  const strip = document.getElementById("record-progress");
  const stepLine = strip.querySelector(".record-progress-step");
  const timeLeft = strip.querySelector(".record-progress-time-left");
  const bar = strip.querySelector(".record-progress-bar");
  const fill = bar.querySelector(".step-progress-fill");
  const barText = bar.querySelector(".step-progress-text");
  const voiceBtn = document.getElementById("record-resolve-voices");
  const voiceLabel = voiceBtn.querySelector(".record-resolve-voices-label");

  // The task this page follows. Kept apart from ctx.task, which becomes null
  // when the task is deleted.
  let taskId = ctx.task ? String(ctx.task.id) : "";
  // Two different ends: a task is gone (deleted; the recording may live on,
  // so a reconnect still re-reads it, and a later run is followed), and the
  // recording itself is gone (a re-read found it 404: nothing is read again).
  // A deleted task's late events are ignored.
  const goneTasks = new Set();
  let recordingGone = false;
  // Tasks an event named that the page did not know, each re-read for once:
  // one that turned out to be another recording's is not read for again.
  const askedAbout = new Set();
  let runtime = null;
  let unregister = null;

  const eventTask = (payload) => String((payload && payload.task_id) || "");
  const mine = (payload) => {
    const id = eventTask(payload);
    return Boolean(!recordingGone && taskId && id === taskId && !goneTasks.has(id));
  };

  // The strip shows while the task is not finished.
  function following() {
    return taskUnfinished(ctx);
  }

  function renderStrip() {
    if (!runtime || !following()) {
      strip.hidden = true;
      return;
    }
    strip.hidden = false;
    // As the card words it: the active step's place among the enabled ones.
    const active = resolveActiveStep(runtime);
    if (active) {
      const n = Math.max(runtime.enabledSteps.indexOf(active) + 1, 1);
      stepLine.textContent = t("record.progress_step", { n, m: runtime.enabledSteps.length, step: stepText(active) });
    } else {
      // No step running yet (queued, between steps): as the card words it.
      stepLine.textContent = t("step.waiting", { total: runtime.enabledSteps.length });
    }
    const overall = computeOverallProgress(runtime);
    const percent = Math.round(overall.value * 100);
    bar.classList.toggle("indeterminate", overall.indeterminate);
    fill.style.width = `${percent}%`;
    barText.textContent = overall.text;
    bar.setAttribute("aria-valuenow", String(percent));
    renderTimeLeft();
  }

  // The time runs on between two events: a prompt's step has none for minutes.
  function renderTimeLeft() {
    const text = runtime ? runTimeLeftText(runtime) : "";
    if (timeLeft.textContent !== text) timeLeft.textContent = text;
  }
  setInterval(renderTimeLeft, 1000);

  // Rebuild the runtime from ctx.task, in place: the patchers hold the same
  // object through the registered view.
  function syncRuntime() {
    if (!following()) {
      unregister?.();
      unregister = null;
      runtime = null;
      return;
    }
    const fresh = createRuntime(ctx.task);
    if (runtime && runtime.id === fresh.id) {
      const live = {};
      for (const field of LIVE_ONLY_FIELDS) live[field] = runtime[field];
      live.transcribe = laterStage(fresh.transcribe, runtime.transcribe);
      live.summary = laterStage(fresh.summary, runtime.summary);
      Object.assign(runtime, fresh, live);
      return;
    }
    unregister?.();
    runtime = fresh;
    unregister = registerRuntimeView(fresh.id, { runtime, render: renderStrip });
  }

  // The voices nobody has named yet, noise aside.
  function unresolvedVoices() {
    const rows = ctx.speakers && Array.isArray(ctx.speakers.speakers) ? ctx.speakers.speakers : [];
    return rows.filter((row) => !row.name && !row.is_noise).length;
  }

  function renderVoiceAction() {
    const task = ctx.task;
    const waiting = Boolean(task) && statusPred.needsInput(task.status) && task.awaiting_step === "match_speakers";
    voiceBtn.hidden = !waiting;
    if (!waiting) return;
    const n = unresolvedVoices();
    voiceLabel.textContent = n ? t("record.resolve_voices", { n }) : t("action.resolve_voices");
  }

  function refresh() {
    // The re-read may have chosen another run to follow (a rerun started, a
    // parked one retried).
    if (ctx.task) taskId = String(ctx.task.id);
    syncRuntime();
    renderStrip();
    renderVoiceAction();
  }

  // ---- re-reads, coalesced ----
  let timer = null;
  let inFlight = false;
  let again = false;
  let retryTimer = null;
  let retryMs = 0;

  // A retry due while the tab is hidden waits for it to show: nobody is
  // looking, and a page left in a background tab would read for hours.
  let retryWhenVisible = false;

  function scheduleRetry() {
    if (recordingGone) return;
    if (document.hidden) {
      retryWhenVisible = true;
      return;
    }
    retryMs = retryMs ? Math.min(retryMs * 2, RETRY_MAX_MS) : RETRY_FIRST_MS;
    clearTimeout(retryTimer);
    retryTimer = setTimeout(() => {
      retryTimer = null;
      if (document.hidden) {
        retryWhenVisible = true;
        return;
      }
      scheduleRefresh();
    }, retryMs);
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden || !retryWhenVisible) return;
    retryWhenVisible = false;
    scheduleRefresh();
  });

  async function runRefresh() {
    timer = null;
    inFlight = true;
    let failed = false;
    try {
      await ctx.refresh();
      retryMs = 0;
    } catch (err) {
      // A refused read (the session ended, access was taken away) is refused
      // again on a retry: only an event or a reconnect reads again.
      const status = apiStatus(err);
      failed = status !== 401 && status !== 403;
      console.warn("re-reading the recording failed", err);
    } finally {
      inFlight = false;
      if (again) {
        again = false;
        scheduleRefresh();
      } else if (failed) {
        scheduleRetry();
      }
    }
  }

  // One re-read per burst: the first event starts a short timer, the rest
  // of the burst rides on it; an event during the re-read asks for one more
  // after it, so nothing that happened meanwhile is missed.
  function scheduleRefresh() {
    if (recordingGone) return;
    if (inFlight) {
      again = true;
      return;
    }
    if (!timer) timer = setTimeout(() => void runRefresh(), REFRESH_COALESCE_MS);
  }

  // The task's events end here, and the strip stops following.
  function stopFollowing() {
    if (taskId) goneTasks.add(taskId);
    clearTimeout(timer);
    timer = null;
    again = false;
    unregister?.();
    unregister = null;
    runtime = null;
  }

  // The recording is gone (record.js: a re-read found it 404): nothing is
  // read again, not even after a reconnect.
  function markGone() {
    recordingGone = true;
    clearTimeout(retryTimer);
    retryTimer = null;
    stopFollowing();
  }

  // The task was deleted: what the page already shows stays (the transcript,
  // the open tab), the task's parts go. Its events are ignored from now on.
  // One re-read tells the two deletes apart: a cleanup leaves the recording
  // (the page stays a recording without a task, and a reconnect still
  // re-reads), a user's Delete takes it too (record.js marks the page
  // deleted).
  function detach() {
    const gone = taskId;
    stopFollowing();
    ctx.task = null;
    // Its run leaves the history with it.
    if (Array.isArray(ctx.runs)) ctx.runs = ctx.runs.filter((run) => String(run.id) !== gone);
    ctx.render({ reload: false });
    scheduleRefresh();
  }

  // An event about a run the page does not follow: another run of this
  // recording re-reads the page (the re-read follows a new one). Without the
  // event's recording id (an older payload), a task the page has never heard
  // of is read for once.
  function otherRun(payload) {
    const id = eventTask(payload);
    if (!id || recordingGone || id === taskId || goneTasks.has(id)) return;
    const data = payload.data || {};
    const named = data.recording_id ? String(data.recording_id) : "";
    const ours = ctx.recording ? String(ctx.recording.id) : "";
    if (named && ours && named !== ours) return;
    const known = Array.isArray(ctx.runs) && ctx.runs.some((run) => String(run.id) === id);
    if (!known) {
      // A task deleted before the page heard of it adds no run.
      if (String(data.status || "") === "deleted") return;
      if (!named || !ours) {
        if (askedAbout.has(id)) return;
        askedAbout.add(id);
      }
    }
    scheduleRefresh();
  }

  onServerEvent("task_status", (payload) => {
    if (!mine(payload)) {
      otherRun(payload);
      return;
    }
    const status = String((payload.data && payload.data.status) || "");
    const refused = payload.data && payload.data.edit_refused;
    // In place of the dialog's "will apply after the current step".
    if (refused) showToast(t("reprocess.edit_refused", { reason: reprocessRefusalText(refused) }), { key: `edit:${taskId}` });
    if (status === "deleted") {
      detach();
      return;
    }
    // The recording keeps its transcript; the media does not stay. The event
    // is newer than the task the page read, so the page goes by it until
    // the re-read lands, and a re-read already in flight answers from before
    // it: bumping the generation drops that answer (the scheduled re-read
    // below is the fresh one). The strip and the voice action go at once.
    if (status === "archived" || status === "canceled") {
      ctx.generation += 1;
      if (ctx.task) ctx.task = { ...ctx.task, status };
      ctx.media?.setMediaAvailable(false);
      refresh();
    }
    scheduleRefresh();
  });
  onServerEvent("step", (payload) => {
    if (mine(payload)) scheduleRefresh();
  });
  onServerEvent("transcript_segment_text", (payload) => {
    if (mine(payload)) ctx.media?.appendStreaming(payload.data && payload.data.text);
  });
  onServerEvent("segment_summary_text", (payload) => {
    if (mine(payload)) ctx.tabs?.appendStreaming("redacted", payload.data && payload.data.text);
  });
  onServerEvent("recording_deleted", (payload) => {
    const named = String((payload && payload.data && payload.data.recording_id) || "");
    if (ctx.recording && named === String(ctx.recording.id)) scheduleRefresh();
  });
  // A delivery of this recording, of whichever run, was queued, arrived,
  // failed or is to be tried again: the runs say which.
  onServerEvent("delivery", (payload) => {
    const named = String((payload && payload.data && payload.data.recording_id) || "");
    if (ctx.recording && named === String(ctx.recording.id)) scheduleRefresh();
  });
  onServerEvent("transcript_updated", (payload) => {
    if (!mine(payload)) return;
    // The coalesced re-read reloads the transcript with the rest (a voice
    // resolution renames speakers): reading it here too read it twice.
    scheduleRefresh();
  });

  voiceBtn.addEventListener("click", () => {
    if (ctx.task) void openVoiceDialog(ctx.task.id, true, ctx.task);
  });

  refresh();
  // resync(): the stream reconnected; re-read through the same coalesced,
  // single-flight path as the events. A deleted task does not stop it (what
  // was missed about the recording is caught up); a recording found gone does.
  return { refresh, resync: scheduleRefresh, markGone };
}
