// task-cards.js — display names, a run's runtime and progress, the Processing list's paging, loadTasks, banners.
// Classic script: shares the global scope with the files index.html loads before it.

// What to call a recording or a task that was never given a name.
//
// 55 of 122 production recordings had no title — not because anything was lost,
// but because their TASK had none either: an uploaded file only gets a title if
// the user types one. The information was there all along in `source_url`
// (`file://19.05.2026 22.10.m4a`), and the task list already fell back to it.
// The library printed "Untitled recording" instead, which read as missing data.
//
// One helper so both views name things the same way.
function displayNameFor(name, sourceUrl) {
  const explicit = typeof name === "string" ? name.trim() : "";
  if (explicit) {
    return explicit;
  }
  const url = typeof sourceUrl === "string" ? sourceUrl.trim() : "";
  if (!url) {
    return "";
  }
  // An upload carries its filename in the pseudo-URL; that is the name the
  // user recognises, not the scheme.
  if (url.startsWith("file://")) {
    return decodeURIComponent(url.slice("file://".length)) || url;
  }
  return url;
}

function createRuntime(task) {
  const runningStep = findStep(task, "running");
  const failedStep = findStep(task, "failed");
  const enabledSteps = getEnabledSteps(task);
  const stepStatusByName = buildStepStatusMap(task);
  const transcribeProgress = readStageProgress(task, "transcribe");
  const summaryProgress = readStageProgress(task, "summary");
  return {
    id: String(task.id || ""),
    sourceUrl: String(task.source_url || ""),
    displayName: typeof task.source_title === "string" ? task.source_title.trim() : "",
    baseStatus: String(task.status || ""),
    awaitingStep: typeof task.awaiting_step === "string" ? task.awaiting_step : "",
    failureCode: parseFailureCode(task.failure_code),
    failureError: parseErrorMessage(task.error_message),
    queuePosition: parseQueuePosition(task.queue_position),
    queue: task.queue || null,
    capabilities: task.capabilities || {},
    diarizeEnabled: Boolean(task.options && task.options.diarize),
    enabledSteps,
    stepStatusByName,
    transcriptReady: Boolean(task.transcript_path),
    summaryExpected: enabledSteps.some((s) => s === "summarize_final" || s.startsWith("finalize:")),
    summaryReady:
      Boolean(task.summary_path) ||
      (Array.isArray(task.options && task.options.prompt_results) &&
        task.options.prompt_results.some((r) => r && r.status === "completed")),
    promptResults: Array.isArray(task.options && task.options.prompt_results)
      ? task.options.prompt_results
      : [],
    // Selected prompts in the order the user picked them, independent of
    // prompt_results (which is APPEND-ORDERED BY COMPLETION — driving tabs off
    // it would make them appear one by one and reorder as each finishes).
    // Diana's ask is that the tabs are visible from the moment the task is
    // created, so the tab strip follows this list and prompt_results only
    // supplies each tab's status.
    promptRefs: selectedPromptRefs((task.options || {})),
    redactedReady: Boolean(task.redacted_path),
    mediaReady: Boolean(task.media_path),
    // Set only on a library card: the recording it shows, which addresses its
    // content and its player (vts-lzad). A task card has none.
    recordingId: String(task.recording_id || ""),
    // Voices still without a name, for a run waiting on the speaker dialog;
    // null for every other run (vts-6ybt).
    unresolvedVoices: Number.isInteger(task.unresolved_voices) ? task.unresolved_voices : null,
    // The recording's tags, [{id, name}] sorted by the server (vts-qwcj).
    tags: tagList(task.tags),
    currentStepName: runningStep ? runningStep.name : failedStep ? failedStep.name : "",
    failedStepName: failedStep ? failedStep.name : "",
    currentStepStartedAt: runningStep ? fromServerClock(parseIsoMs(runningStep.started_at)) : null,
    // For the time left (time-left.js).
    stepAttempts: Object.fromEntries((task.steps || []).map((step) => [step.name, Number(step.attempt) || 0])),
    updatedAt: fromServerClock(parseIsoMs(task.updated_at)),
    taskStartedAt: computeTaskStartedAt(task),
    completedStepMs: computeCompletedStepMs(task),
    mediaPhase: "",
    llamaStatus: "idle",
    download: {
      phase: "",
      video: 0,
      audio: 0,
      hasVideo: false,
      hasAudio: false
    },
    transcribe: {
      current: transcribeProgress.current,
      total: transcribeProgress.total
    },
    segment: {
      current: 0,
      total: 0
    },
    // Only the `embeddings` step of diarization reports a total (it is ~98% of
    // the wall time); the others fire once with total 0 and read as running.
    diarize: {
      step: "",
      current: 0,
      total: 0,
      peak: 0
    },
    summary: {
      current: summaryProgress.current,
      total: summaryProgress.total
    },
    stats: parseTaskStats(task)
  };
}

function resolveActiveStep(runtime) {
  // A completed task is terminal: the last enabled step is the active one,
  // regardless of any leftover download flags from live SSE events watched
  // during the run (hasVideo/hasAudio persist on runtime and would otherwise
  // resolve back to "download" -> "step 1 of N" on the post-completion render).
  // specific status, not a group: `failed` must resolve to failedStepName below,
  // so isFinished() here would mis-resolve failed/canceled/archived tasks.
  if (runtime.baseStatus === "completed" && runtime.enabledSteps.length > 0) {
    return runtime.enabledSteps[runtime.enabledSteps.length - 1];
  }
  // awaiting_input is a real STOP with every step that has run already finished,
  // and no running step to point at. Like completed, it must NOT fall through to
  // the download heuristic below (a leftover SSE download flag would resolve the
  // label back to "download"/"extract_audio" — an early step — vts-h3u). Unlike
  // completed it has NOT run its whole enabled list (it paused at match_speakers,
  // which isn't even an enabled step), so resolve to the LAST FINISHED enabled
  // step rather than the last enabled one, which could be a not-yet-run finalize.
  if (statusPred.needsInput(runtime.baseStatus)) {
    for (let i = runtime.enabledSteps.length - 1; i >= 0; i--) {
      if (isStepFinishedStatus(runtime.stepStatusByName[runtime.enabledSteps[i]] || "")) {
        return runtime.enabledSteps[i];
      }
    }
    return "";
  }
  if (runtime.currentStepName && runtime.enabledSteps.includes(runtime.currentStepName)) {
    return runtime.currentStepName;
  }
  const runningFromSnapshot = runtime.enabledSteps.find((step) => runtime.stepStatusByName[step] === "running");
  if (runningFromSnapshot) {
    return runningFromSnapshot;
  }
  if (runtime.mediaPhase || runtime.download.hasVideo || runtime.download.hasAudio) {
    return "download";
  }
  if (runtime.failedStepName) {
    return runtime.failedStepName;
  }
  const failedFromSnapshot = runtime.enabledSteps.find((step) => runtime.stepStatusByName[step] === "failed");
  if (failedFromSnapshot) {
    return failedFromSnapshot;
  }
  // specific statuses, not a group: the first step not done yet is where a
  // running run between two steps, or a queued one, stands (a rerun is queued
  // with the steps before its start done). A `waiting` task must fall through
  // to "" so the overall bar counts only finished-step weight (vts-qzl);
  // isActive() here would add partial active-step weight and change what
  // `waiting` renders.
  if (runtime.baseStatus === "running" || runtime.baseStatus === "queued") {
    const firstIncomplete = runtime.enabledSteps.find(
      (step) => !isStepFinishedStatus(runtime.stepStatusByName[step] || "")
    );
    if (firstIncomplete) {
      return firstIncomplete;
    }
  }
  return "";
}

function computeActiveStepLocalProgress(runtime, active) {
  let value = 0;
  let indeterminate = false;
  let textOverride = "";

  if (active === "download") {
    const phase = runtime.download.phase;
    if (runtime.mediaPhase === "merge" || runtime.mediaPhase === "postprocess") {
      value = 0.92;
      indeterminate = true;
    } else if (runtime.download.hasVideo && runtime.download.hasAudio) {
      if (phase === "video") {
        value = runtime.download.video * 0.5;
      } else if (phase === "audio") {
        value = 0.5 + runtime.download.audio * 0.5;
      } else {
        value = Math.max(runtime.download.video * 0.5, 0.5 + runtime.download.audio * 0.5);
      }
    } else if (runtime.download.hasVideo) {
      value = runtime.download.video * 0.5;
    } else if (runtime.download.hasAudio) {
      value = runtime.download.audio;
    } else {
      indeterminate = true;
    }
  } else if (active === "transcribe_segments") {
    if (runtime.transcribe.total > 0) {
      value = normalizeProgress(runtime.transcribe.current / runtime.transcribe.total);
    }
    // else: value = 0, indeterminate = false → показываем 0% пока не получен total
  } else if (active === "segment_audio") {
    if (runtime.segment.total > 0) {
      const current = Math.max(0, Math.min(runtime.segment.current, runtime.segment.total));
      value = normalizeProgress(current / runtime.segment.total);
      textOverride = `${current}/${runtime.segment.total}`;
    }
    // else: value = 0, indeterminate = false → показываем 0% пока не получен total
  } else if (active === "diarize") {
    // A percentage only during the embeddings pass, which dominates the step.
    // The brief segmentation/counting phases carry no total, so they show as
    // running rather than snapping the bar back to 0%.
    if (runtime.diarize.step === "embeddings" && runtime.diarize.total > 0) {
      const current = Math.max(0, Math.min(runtime.diarize.current, runtime.diarize.total));
      value = normalizeProgress(current / runtime.diarize.total);
      textOverride = `${current}/${runtime.diarize.total}`;
    } else if (runtime.diarize.peak > 0) {
      // A phase after the embeddings pass (clustering) carries no total
      // either. Holding what embeddings reached keeps the bar from falling
      // back — with diarization now weighted like transcription, that fall
      // was half the overall bar.
      value = runtime.diarize.peak;
    } else {
      indeterminate = true;
    }
  } else if (active === "summarize_windows") {
    if (runtime.summary.total > 1) {
      const totalWindows = runtime.summary.total - 1;
      const currentWindows = Math.max(0, Math.min(runtime.summary.current, totalWindows));
      value = normalizeProgress(currentWindows / totalWindows);
      textOverride = `${currentWindows}/${totalWindows}`;
    }
    // else: value = 0, indeterminate = false → показываем 0% пока не получен total
  } else if (active === "summarize_final" || active.startsWith("finalize:")) {
    const finalStatus = runtime.stepStatusByName[active] || "";
    if (finalStatus === "completed") {
      value = 1;
    } else {
      value = 0;
      indeterminate = true;
    }
  } else if (active === "prepare_llama_model") {
    if (runtime.llamaStatus === "ready") {
      value = 1;
    } else {
      indeterminate = true;
    }
  } else {
    indeterminate = true;
  }

  return { value, indeterminate, textOverride };
}

function computeOverallProgress(runtime) {
  // Per-status renders, not a group question.
  if (runtime.baseStatus === "completed") {
    return { value: 1, indeterminate: false, text: "100%" };
  }
  if (runtime.baseStatus === "failed") {
    return { value: 1, indeterminate: false, text: t("progress.failed") };
  }
  // specific status, not a group: `waiting` must fall through to the per-step
  // computation below (vts-qzl), so isPending() here would regress it.
  if (runtime.baseStatus === "queued") {
    if (runtime.queuePosition) {
      return { value: 0, indeterminate: false, text: t("progress.queue_pos", { position: runtime.queuePosition }) };
    }
    return { value: 0, indeterminate: false, text: t("progress.queued") };
  }

  // `waiting` falls through to the normal per-step computation below so the
  // overall bar reflects the steps already completed, not a queued 0%.
  const active = resolveActiveStep(runtime);
  const local = computeActiveStepLocalProgress(runtime, active);
  const totalWeight = getTotalEnabledWeight(runtime);
  if (!(totalWeight > 0)) {
    return { value: 0.05, indeterminate: true, text: t("progress.working") };
  }

  let doneWeight = 0;
  runtime.enabledSteps.forEach((stepName) => {
    const status = runtime.stepStatusByName[stepName] || "";
    if (isStepFinishedStatus(status)) {
      doneWeight += getStepWeight(runtime, stepName);
    }
  });

  const activeStatus = active ? runtime.stepStatusByName[active] || "" : "";
  if (active && runtime.enabledSteps.includes(active) && !isStepFinishedStatus(activeStatus)) {
    const activeWeight = getStepWeight(runtime, active);
    const localValue = local.indeterminate ? Math.max(0.05, local.value) : local.value;
    doneWeight += activeWeight * normalizeProgress(localValue);
  }

  const overall = normalizeProgress(doneWeight / totalWeight);
  return { value: overall, indeterminate: false, text: `${Math.round(overall * 100)}%` };
}

// A status in words, with the queue position or the lane when there is one.
function statusWords(status, queuePosition = null, queue = null) {
  if (status === "waiting") {
    if (queue && queuePosition) {
      return t("status.waiting_pos", { queue: t(`queue.${queue}`), position: queuePosition });
    }
    if (queue) {
      // Lane known but position not yet fetched (SSE waiting event carries the
      // lane, the per-lane position arrives on the next task-list refresh).
      return t("progress.waiting_lane", { queue: t(`queue.${queue}`) });
    }
    return t("status.waiting");
  }
  if (status === "queued" && queuePosition) {
    return t("status.queued_pos", { position: queuePosition });
  }
  return statusText(status);
}

// "Step N of M: step" for the run's active step, or for `step` when given.
function stepLineText(runtime, step = resolveActiveStep(runtime)) {
  const activeStep = step;
  if (!activeStep) {
    return t("step.waiting", { total: runtime.enabledSteps.length });
  }
  const stepIndex = runtime.enabledSteps.indexOf(activeStep) + 1;
  return t("step.line", {
    index: Math.max(stepIndex, 1),
    total: runtime.enabledSteps.length,
    step: stepText(activeStep)
  });
}

function setTaskStatusAppearance(statusEl, status, queuePosition = null, queue = null) {
  statusEl.textContent = statusWords(status, queuePosition, queue);
  statusEl.className = "task-status";
  statusEl.classList.add(`status-${status}`);
}

// A run's row repaints from its runtime (live-updates.js patches the runtime,
// then calls this).
function renderTaskRuntime(taskEl) {
  if (!taskEl || !taskEl._runtime || !taskEl._elements) {
    return;
  }
  renderTaskRowRuntime(taskEl);
}

// The Processing list shows two-line rows (list-rows.js); the names stay, so
// every caller that adds a run to the list keeps working.
function appendTaskCard(task) {
  if (findTaskEl(task.id) || !makeRoomForRun(task)) return;
  taskList.appendChild(renderTaskRow(task));
}

function prependTaskCard(task) {
  if (findTaskEl(task.id) || !makeRoomForRun(task)) return;
  taskList.insertBefore(renderTaskRow(task), taskList.firstChild);
}

function renderTasks(tasks) {
  taskList.innerHTML = "";
  tasks.forEach((task) => appendTaskCard(task));
  updateQueueWatcher(tasks);
  if (typeof updateEmptyState === "function") updateEmptyState();
}

function cursorOf(taskEl) {
  if (!taskEl) return null;
  return { ts: taskEl.dataset.createdAt, id: taskEl.dataset.taskId };
}

function updateHeadTail() {
  const cards = taskList.querySelectorAll(".task");
  state.taskPaging.head = cursorOf(cards[0]);
  state.taskPaging.tail = cursorOf(cards[cards.length - 1]);
}

function updateSentinel() {
  const sentinel = document.getElementById("task-sentinel");
  if (!sentinel) return;
  const p = state.taskPaging;
  sentinel.hidden = false;
  // Optional, like the button below: these three nodes live in the markup of
  // the sentinel, and a markup edit that drops one should not take the paging
  // state with it (vts-6wvy).
  const spinner = sentinel.querySelector(".task-sentinel-spinner");
  if (spinner) spinner.hidden = !p.loading;
  const end = sentinel.querySelector(".task-sentinel-end");
  // "No more tasks" closes a list; under an empty one it is the wrong message.
  if (end) end.hidden = !p.exhausted || !taskList.querySelector(".task");
  if (typeof updateEmptyState === "function") updateEmptyState();
  // Shown whenever there IS a next page and we are not already fetching it.
  // Infinite scroll still does the work on a long list; this is what makes the
  // next page reachable when the list is too short to scroll (compact cards
  // make that ordinary), and it is also the manual retry after a failed fetch.
  const more = sentinel.querySelector("#task-load-more");
  if (more) more.hidden = p.exhausted || p.loading || !p.tail;
}

function isNewerThan(ts, id, cursor) {
  // returns true if (ts,id) > cursor lexicographically on (ts, id)
  if (!cursor) return true;
  if (ts > cursor.ts) return true;
  if (ts < cursor.ts) return false;
  return String(id) > String(cursor.id);
}

function forgetOwnTask(taskId) {
  // The claim only needs to outlive the create round-trip: once the card is in
  // the DOM, findTaskEl() is what keeps the banner quiet. Dropping it keeps
  // ownIds from growing for the life of the tab. The delay covers a
  // task_status event that raced just behind the HTTP response.
  window.setTimeout(() => {
    state.taskPaging.ownIds.delete(String(taskId));
  }, 30_000);
}

function clearNewTasksBanner() {
  state.taskPaging.newIds.clear();
  const b = document.getElementById("new-tasks-banner");
  if (b) b.hidden = true;
}

function showNewTasksBanner() {
  const b = document.getElementById("new-tasks-banner");
  const c = document.getElementById("new-tasks-count");
  if (!b) return;
  const n = state.taskPaging.newIds.size;
  if (n === 0) { b.hidden = true; return; }
  if (c) c.textContent = `(${n})`;
  b.hidden = false;
}

function announceRun(task) {
  state.taskPaging.newIds.set(String(task.id), { ts: task.created_at, id: String(task.id) });
}

// Where the banner's load starts: the newest row below every announced run.
// Not simply the top row, which may be a run created here since, newer than
// the announced ones (vts-li5u). Null when no such row is left.
function belowAnnouncedRuns() {
  const { newIds, head } = state.taskPaging;
  if (!newIds.size) return head;
  const oldest = [...newIds.values()].reduce((a, b) => (isNewerThan(b.ts, b.id, a) ? a : b));
  return cursorOf(Array.from(taskList.querySelectorAll(".task"))
    .find((el) => isNewerThan(oldest.ts, oldest.id, cursorOf(el))));
}

// Lookups under way for runs not on screen: {taskId, left}.
const newRunLookups = new Set();

// A run left Processing, or was deleted: the banner must not count it, nor a
// lookup still under way announce it (vts-6tlj).
function forgetAnnouncedRun(taskId) {
  const id = String(taskId);
  for (const lookup of newRunLookups) if (lookup.taskId === id) lookup.left = true;
  if (state.taskPaging.newIds.delete(id)) showNewTasksBanner();
}

// A run not on screen reported a status. If that status puts it in
// Processing, find out where it belongs: above the newest row on screen it is
// announced by the "New tasks" banner; between the rows on screen it is
// inserted in its place (a restart sends an old run back to the queue); below
// the last loaded row the next page brings it.
// Without a `status` the run's voices were named (transcript_updated): its own
// status is read below.
async function maybeFlagNewerTask(taskId, status = null) {
  const p = state.taskPaging;
  if (status !== null) {
    if (!statusPred.inProcessing(status)) return;
    // Never announce this tab's own creation as somebody else's new task: its
    // card is on its way in from the create/upload response (vts-3iw). Named
    // voices come long after that: a people filter left the card out.
    if (p.ownIds.has(taskId)) return;
  }
  if (p.newIds.has(taskId) || findTaskEl(taskId)) return;
  const epoch = p.epoch;
  const lookup = { taskId: String(taskId), left: false };
  newRunLookups.add(lookup);
  let task;
  let featured;
  try {
    task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
    // Within the lookup: a run that leaves Processing meanwhile is not
    // announced. The list's own filters first, the server's answer after.
    featured = Boolean(task) && statusPred.inProcessing(task.status)
      && taskMatchesFilters(task, { peopleChecked: true })
      && await featuresChosenPeople(task);
  } catch {
    return;
  } finally {
    newRunLookups.delete(lookup);
  }
  if (lookup.left || !task || !task.created_at) return;
  // Re-check after the await: the task may have been pulled into the DOM by
  // loadNewer()/prepend while /api/tasks/{id} was in flight. Without this,
  // its id would still be added to newIds, inflating the banner count for a
  // task that is already visible (vts-7ud).
  if (p.newIds.has(taskId) || findTaskEl(taskId)) return;
  // The read is newer than the event: the run may have left Processing since,
  // and a filtered list only takes what its filters match.
  if (!statusPred.inProcessing(task.status) || !featured
      || !taskMatchesFilters(task, { peopleChecked: true })) return;
  if (epoch !== p.epoch) return;
  // One row per recording: another run of this one's recording is on screen.
  const recordingId = String(task.recording_id || "");
  const shown = recordingId
    ? taskList.querySelector(`.task[data-recording-id="${CSS.escape(recordingId)}"]`) : null;
  // The newer run's row stays.
  if (shown && !isNewerThan(task.created_at, task.id, cursorOf(shown))) return;
  if (!p.head) {
    // Nothing on screen. With every page read, the list is simply empty and
    // the row goes straight in; otherwise the list is still loading and will
    // bring it.
    if (p.exhausted && !p.loading && insertTaskRowInOrder(task)) void reconcileCreatedTask(task.id);
    return;
  }
  // Above the newest row, a rerun may take its recording's row to the top only
  // when the whole list is on screen: a row put there would stand above runs
  // announced and not loaded yet (vts-0234). Otherwise the old row goes, and
  // the banner brings the rerun with the rest.
  const wholeList = p.exhausted && !p.newIds.size;
  if (isNewerThan(task.created_at, task.id, p.head) && !(shown && wholeList)) {
    announceRun(task);
    showNewTasksBanner();
    // The last row on screen: the list loads again, the announced runs with it.
    if (shown) void dropTaskRow(shown);
    return;
  }
  if ((isNewerThan(task.created_at, task.id, p.tail) || p.exhausted) && insertTaskRowInOrder(task)) {
    // The read may predate a status event that found no row yet (queued, then
    // running at once): catch the row up, as a created task's card is.
    void reconcileCreatedTask(task.id);
  }
}

async function loadNewer() {
  const p = state.taskPaging;
  if (p.loading || !p.head) return;
  const from = belowAnnouncedRuns();
  if (!from) {
    // Nothing on screen to go on from: the list starts over, with them in it.
    await loadFirstPage();
    return;
  }
  const myEpoch = p.epoch;
  p.loading = true;
  // What this load answers for; a run announced later is not in it.
  const announced = [...p.newIds.values()];
  const q = appendFilterParams(new URLSearchParams({
    limit: String(p.pageSize),
    order: "asc",
    after_ts: from.ts,
    after_id: from.id,
  }));
  try {
    let tasks;
    try {
      tasks = await api(`/api/tasks?${q.toString()}`);
    } catch {
      return;
    }
    // A loadFirstPage reset may have happened while this fetch was in
    // flight (same guard loadNextPage uses): discard the stale result
    // instead of prepending onto a list that's been rebuilt/invalidated.
    if (myEpoch !== p.epoch) return;
    tasks.forEach((t) => placeTaskRow(t));
    updateHeadTail();
    // The answer covers everything up to its last run, or up to the top when
    // the page is not full: what it announced there is loaded, or gone. Above
    // a full page there may be more.
    const last = tasks.length < p.pageSize ? null : tasks[tasks.length - 1];
    tasks.forEach((t) => p.newIds.delete(String(t.id)));
    announced
      .filter((run) => !last || !isNewerThan(run.ts, run.id, { ts: last.created_at, id: last.id }))
      .forEach((run) => p.newIds.delete(run.id));
    showNewTasksBanner();
    window.scrollTo({ top: 0, behavior: "smooth" });
  } finally {
    // Only the call that owns the current epoch clears `loading`, matching
    // loadFirstPage/loadNextPage's ownership pattern.
    if (myEpoch === p.epoch) {
      p.loading = false;
    }
  }
}

document.getElementById("new-tasks-banner")
  ?.addEventListener("click", () => void loadNewer());

async function loadFirstPage() {
  const p = state.taskPaging;
  // No re-entrancy guard on purpose: a reset must always be able to
  // interrupt an in-flight loadNextPage (or a stale loadFirstPage) rather
  // than be blocked by it. Bumping epoch here invalidates any fetch that
  // was already in flight — its result gets discarded when it resolves
  // (see the epoch check below and in loadNextPage).
  const myEpoch = ++p.epoch;
  p.loading = true;
  clearNewTasksBanner();
  updateSentinel();
  try {
    let tasks;
    try {
      const q1 = appendFilterParams(new URLSearchParams({ limit: String(p.pageSize) }));
      tasks = await api(`/api/tasks?${q1.toString()}`);
    } catch (err) {
      if (myEpoch !== p.epoch) return; // superseded by a newer reset; don't clobber its DOM
      taskList.textContent = apiErrorText(err);
      return;
    }
    if (myEpoch !== p.epoch) return; // a newer loadFirstPage already reset the list
    renderTasks(tasks);
    p.exhausted = tasks.length < p.pageSize;
    updateHeadTail();
    // Not awaited: the count is a label on a list that is already on screen, so
    // a slow count must not hold up the render. It carries the epoch so a stale
    // response cannot overwrite a newer filter's number.
    void refreshTasksCount(myEpoch);
  } finally {
    // Only the call that owns the current epoch clears `loading`/repaints
    // the sentinel; a stale call must not clobber a newer call's state.
    if (myEpoch === p.epoch) {
      p.loading = false;
      updateSentinel();
    }
  }
}

async function loadNextPage() {
  const p = state.taskPaging;
  if (p.loading || p.exhausted || !p.tail) return;
  const myEpoch = p.epoch;
  p.loading = true;
  updateSentinel();
  const q = appendFilterParams(new URLSearchParams({
    limit: String(p.pageSize),
    order: "desc",
    before_ts: p.tail.ts,
    before_id: p.tail.id,
  }));
  try {
    let tasks;
    try {
      tasks = await api(`/api/tasks?${q.toString()}`);
    } catch {
      return;
    }
    if (myEpoch !== p.epoch) return; // a reset happened while this fetch was in flight; discard
    tasks.forEach((t) => appendTaskCard(t));
    p.exhausted = tasks.length < p.pageSize;
    updateHeadTail();
  } finally {
    if (myEpoch === p.epoch) {
      p.loading = false;
      updateSentinel();
    }
  }
}

async function loadTasks() {
  await loadFirstPage();
}
refreshBtn.addEventListener("click", loadTasks);

function syncSourceType() {
  const isFile = getSourceType() === "file";
  const urlInput = form.url;
  const fileInput = document.getElementById("file-input");
  if (!fileInput) return;
  // `audio_only` only means anything to yt-dlp, which never runs for an uploaded
  // file, so the pill is hidden for the File source. The checkbox keeps its
  // value on purpose: presets stay clean and the choice survives switching back
  // to a URL. The flag is dropped at the upload boundary instead.
  const audioOnlyPill = document.getElementById("audio-only-pill");
  // The native input stays hidden in both modes: the drop zone's Choose / Add
  // more buttons open it, and the staged rows are what the user actually sees.
  const fileDrop = document.getElementById("file-drop");
  if (isFile) {
    urlInput.classList.add("hidden");
    urlInput.required = false;
    fileDrop?.classList.remove("hidden");
    fileInput.required = stagedFiles.length === 0;
    if (audioOnlyPill) audioOnlyPill.classList.add("hidden");
  } else {
    urlInput.classList.remove("hidden");
    urlInput.required = true;
    fileDrop?.classList.add("hidden");
    fileInput.required = false;
    if (audioOnlyPill) audioOnlyPill.classList.remove("hidden");
  }
  refreshTaskSettingsSummary();
}

// --- Upload progress toast -------------------------------------------------
//
// Diana: "неочевидно, сколько файлов загрузилось... сама загрузка не наглядная".
// The submit button's ring is a single indeterminate-looking arc; this shows
// the task-style pattern instead — a top bar for the set (N of M files) and a
// bottom bar for the chunks of the file currently in flight.
//
// One shared controller for all three upload paths, so a single-shot upload,
// a chunked single file and a multi-file session all report the same way.
// A single file drops the FILES bar entirely (`.single`) and keeps only its own
// progress under the filename: with nothing to count, two bars would show the
// same number twice.
const uploadToast = {
  el: document.getElementById("upload-toast"),
  titleEl: document.getElementById("upload-toast-title"),
  countEl: document.getElementById("upload-toast-count"),
  filesFill: document.getElementById("upload-toast-files-fill"),
  filesText: document.getElementById("upload-toast-files-text"),
  filesBar: document.getElementById("upload-toast-files-bar"),
  fileNameEl: document.getElementById("upload-toast-filename"),
  chunksFill: document.getElementById("upload-toast-chunks-fill"),
  chunksText: document.getElementById("upload-toast-chunks-text"),
  chunksBar: document.getElementById("upload-toast-chunks-bar"),
  total: 0,

  // total = number of files in this upload. A total of 1 hides the files bar
  // and leaves the per-file one.
  start(total) {
    if (!this.el) {
      return;
    }
    this.total = Math.max(0, Number(total) || 0);
    this.el.classList.toggle("single", this.total <= 1);
    if (this.titleEl) {
      this.titleEl.textContent = t("upload.toast.title");
    }
    this.setFiles(0, 0);
    this.setChunks(0);
    if (this.fileNameEl) {
      this.fileNameEl.textContent = "";
    }
    this.el.hidden = false;
  },

  // done = files fully sent, ratio = fraction of total BYTES sent (smoother
  // than done/total, which would sit still through a large file).
  setFiles(done, ratio) {
    if (!this.el) {
      return;
    }
    const pct = Math.max(0, Math.min(100, Math.round((Number(ratio) || 0) * 100)));
    if (this.filesFill) {
      this.filesFill.style.width = `${pct}%`;
    }
    if (this.filesText) {
      this.filesText.textContent = `${pct}%`;
    }
    if (this.filesBar) {
      this.filesBar.setAttribute("aria-valuenow", String(pct));
    }
    if (this.countEl) {
      this.countEl.textContent = this.total > 1
        ? t("upload.toast.files", { done: Math.min(done, this.total), total: this.total })
        : "";
    }
  },

  setCurrentFile(name) {
    if (this.fileNameEl) {
      this.fileNameEl.textContent = String(name || "");
    }
  },

  setChunks(ratio) {
    if (!this.el) {
      return;
    }
    const pct = Math.max(0, Math.min(100, Math.round((Number(ratio) || 0) * 100)));
    if (this.chunksFill) {
      this.chunksFill.style.width = `${pct}%`;
    }
    if (this.chunksText) {
      this.chunksText.textContent = `${pct}%`;
    }
    if (this.chunksBar) {
      this.chunksBar.setAttribute("aria-valuenow", String(pct));
    }
  },

  stop() {
    if (this.el) {
      this.el.hidden = true;
    }
  },
};

