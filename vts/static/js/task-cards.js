// task-cards.js — display names, task card rendering and runtime, title edit, list paging, loadTasks, banners.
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
    currentStepStartedAt: runningStep ? parseIsoMs(runningStep.started_at) : null,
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
  // specific status, not a group: resolving the first incomplete step is a
  // running-only fallback. A `waiting` task must fall through to "" so the
  // overall bar counts only finished-step weight (vts-qzl); isActive() here
  // would add partial active-step weight and change what `waiting` renders.
  if (runtime.baseStatus === "running") {
    const firstIncomplete = runtime.enabledSteps.find(
      (step) => !isStepFinishedStatus(runtime.stepStatusByName[step] || "")
    );
    if (firstIncomplete) {
      return firstIncomplete;
    }
  }
  // specific status, not a group: isPending() also covers `waiting`, which must
  // NOT snap back to step 1 (vts-qzl).
  if (runtime.baseStatus === "queued" && runtime.enabledSteps.length > 0) {
    return runtime.enabledSteps[0];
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

function computeLocalStepProgress(runtime) {
  // Each branch below renders a DIFFERENT string ("100%" / failed / queue
  // position), so these are per-status renders, not a group question:
  // isFinished()/isPending() would collapse distinct outputs.
  if (runtime.baseStatus === "completed") {
    return { value: 1, indeterminate: false, text: "100%" };
  }
  if (runtime.baseStatus === "failed") {
    return { value: 1, indeterminate: false, text: t("progress.failed") };
  }
  // specific status, not a group: `waiting` (also pending) is handled below.
  if (runtime.baseStatus === "queued") {
    if (runtime.queuePosition) {
      return { value: 0, indeterminate: false, text: t("progress.queue_pos", { position: runtime.queuePosition }) };
    }
    return { value: 0, indeterminate: false, text: t("progress.queued") };
  }

  // awaiting_input is a real STOP, not an active step: shows_progress is false
  // server-side. Rendering the indeterminate "working" runner (the !active
  // fallback below) made a paused-for-review task look like it was still
  // processing (vts-552). Show a steady, non-animated bar with the status label
  // instead — the work that ran is done; it is now waiting on the human.
  if (statusPred.needsInput(runtime.baseStatus)) {
    return { value: 0, indeterminate: false, text: t("status.awaiting_input") };
  }

  const active = resolveActiveStep(runtime);
  // `waiting` = partially processed, the active step is queued in a lane for a
  // slot. Show real progress (completed steps count) with a "waiting: <lane>"
  // label on the active step, NOT a queued 0% (regression from VOS-85).
  if (runtime.baseStatus === "waiting") {
    const laneText = runtime.queue
      ? t("progress.waiting_lane", { queue: t(`queue.${runtime.queue}`) })
      : t("status.waiting");
    return { value: 0.05, indeterminate: true, text: laneText };
  }
  if (!active) {
    return { value: 0.05, indeterminate: true, text: t("progress.working") };
  }
  const local = computeActiveStepLocalProgress(runtime, active);
  const normalizedValue = normalizeProgress(local.value);
  const displayValue = local.indeterminate ? Math.max(0.05, normalizedValue) : normalizedValue;
  if (local.textOverride) {
    return { value: displayValue, indeterminate: local.indeterminate, text: local.textOverride };
  }
  if (local.indeterminate) {
    return { value: displayValue, indeterminate: true, text: t("progress.working") };
  }
  return { value: displayValue, indeterminate: false, text: `${Math.round(displayValue * 100)}%` };
}

function computeOverallProgress(runtime) {
  // Per-status renders, not a group question — see computeLocalStepProgress.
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

function enterTitleEdit(taskEl) {
  const runtime = taskEl._runtime;
  const elements = taskEl._elements;
  if (!runtime || !elements) return;
  const isUpload = typeof runtime.sourceUrl === "string" && runtime.sourceUrl.startsWith("file://");
  const uploadName = isUpload ? runtime.sourceUrl.slice("file://".length) : "";
  const prefill = runtime.displayName || uploadName || runtime.sourceUrl || "";
  taskEl._editingTitle = true;
  elements.linkEl.classList.add("hidden");
  elements.editNameBtn.classList.add("hidden");
  if (elements.expiredEl) elements.expiredEl.classList.add("hidden");
  elements.nameEditWrap.classList.remove("hidden");
  elements.nameInput.value = prefill;
  elements.nameInput.disabled = false;
  elements.nameOkBtn.disabled = false;
  elements.nameInput.focus();
  elements.nameInput.select();
}

function cancelTitleEdit(taskEl) {
  const elements = taskEl._elements;
  if (!elements) return;
  taskEl._editingTitle = false;
  elements.nameEditWrap.classList.add("hidden");
  elements.linkEl.classList.remove("hidden");
  elements.editNameBtn.classList.remove("hidden");
  renderTaskTitle(taskEl);
}

async function commitTitleEdit(taskEl) {
  const runtime = taskEl._runtime;
  const elements = taskEl._elements;
  if (!runtime || !elements) return;
  const value = elements.nameInput.value.trim();
  elements.nameOkBtn.disabled = true;
  elements.nameInput.disabled = true;
  try {
    const updated = await api(`/api/tasks/${encodeURIComponent(runtime.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ display_name: value }),
    });
    runtime.displayName = typeof updated.source_title === "string" ? updated.source_title.trim() : "";
    taskEl._editingTitle = false;
    elements.nameEditWrap.classList.add("hidden");
    elements.linkEl.classList.remove("hidden");
    elements.editNameBtn.classList.remove("hidden");
    renderTaskTitle(taskEl);
  } catch (err) {
    // Keep the editor open so the user can retry or cancel.
    elements.nameInput.disabled = false;
    elements.nameOkBtn.disabled = false;
    elements.nameInput.focus();
    console.error("rename failed", err);
  }
}

function renderTaskTitle(taskEl) {
  if (taskEl._editingTitle) {
    return;  // don't repaint the title while the user is editing it
  }
  const runtime = taskEl._runtime;
  const elements = taskEl._elements;
  const hasName = Boolean(runtime.displayName);
  const isUpload = typeof runtime.sourceUrl === "string" && runtime.sourceUrl.startsWith("file://");
  const uploadName = isUpload ? runtime.sourceUrl.slice("file://".length) : "";
  // The name always opens the recording page (vts-0ze3): the page serves a
  // recording with or without media, finished or still processing — it plays
  // what there is and fills in live. Missing media is said by the meta line
  // ("media deleted"), not by taking the link away.
  const mediaReady = Boolean(runtime.mediaReady);
  // The recording page takes a task id or a recording id. A library card opens
  // it by its recording, which outlives the task (vts-lzad), and says it came
  // from the library so the page's way back names the Library (vts-0ze3).
  const libraryRecordingId = cardRecordingId(taskEl);
  const playerHref = libraryRecordingId
    ? buildPath(`/r/${encodeURIComponent(libraryRecordingId)}?from=library`)
    : buildPath(`/r/${encodeURIComponent(runtime.id)}`);

  const linkLabel = hasName ? runtime.displayName : (isUpload ? uploadName : runtime.sourceUrl);
  // Into the inner span, NOT the anchor: the anchor also holds the player glyph,
  // and assigning textContent to it would delete that glyph on every render.
  const linkTextEl = elements.linkEl.querySelector(".task-link-text");
  if (linkTextEl) linkTextEl.textContent = linkLabel;
  else elements.linkEl.textContent = linkLabel;
  elements.linkEl.href = playerHref;
  elements.linkEl.target = "_blank";
  // "opener", not "noopener": the recording page's "Close tab" hands focus
  // back to this list through window.opener (same origin, spec item 7).
  elements.linkEl.rel = "opener";
  elements.linkEl.setAttribute("data-tooltip", t("tasks.open_recording"));

  // The player lives in the task menu (redesign v2). It used to be an icon next
  // to the title for discoverability (vts-at8); the design moved it into the
  // menu, where it gets a readable label instead of a bare glyph — the same
  // trade the other five actions made.
  if (elements.playerBtn) {
    elements.playerBtn.href = playerHref;
    elements.playerBtn.rel = "opener";
    elements.playerBtn.classList.remove("hidden");
  }

  // The glyph inside the title marks the name as a link to the recording page,
  // which it always is.
  elements.linkEl.querySelector(".player-glyph")?.classList.remove("hidden");

  if (elements.expiredEl) {
    // "Media deleted" only for a task that FINISHED and no longer has its file.
    // Keyed on mediaReady alone it also fired on a task that is still running —
    // one that has not downloaded its media YET was told the media was deleted
    // (reported: the note hung on a freshly created task). A running task simply
    // has nothing to say here, so it says nothing, and the note appears if and
    // when the retention policy actually prunes the file.
    // Never on a recording: "deleted" claims something WAS there and went
    // away, while a recording that has no media usually never had any of its
    // own. Saying it on every library row was simply false.
    const isRecording = taskEl.dataset.cardKind === "recording";
    const mediaPruned = !isRecording && !mediaReady
      && statusPred.isFinished(runtime.baseStatus);
    elements.expiredEl.classList.toggle("hidden", !mediaPruned);
  }

  // The source line under the title: for link tasks, the ORIGINAL url as a
  // real clickable link (shown always, so the original is always reachable
  // even when the name now points at our player). For uploads there is no
  // original url — show the filename as plain text, and only when a custom
  // display name is set (otherwise the name IS the filename).
  const sourceEl = elements.sourceEl;
  if (isUpload) {
    sourceEl.textContent = uploadName;
    sourceEl.removeAttribute("href");
    sourceEl.classList.toggle("hidden", !hasName);
  } else {
    sourceEl.textContent = runtime.sourceUrl;
    if (isHttpUrl(runtime.sourceUrl)) {
      sourceEl.href = runtime.sourceUrl;
      sourceEl.target = "_blank";
      sourceEl.rel = "noopener noreferrer";
    } else {
      sourceEl.removeAttribute("href");
    }
    sourceEl.classList.remove("hidden");
  }
}

function renderTaskRuntime(taskEl) {
  if (!taskEl || !taskEl._runtime || !taskEl._elements) {
    return;
  }
  if (taskEl.classList.contains("list-row")) {
    renderTaskRowRuntime(taskEl);
    return;
  }
  const runtime = taskEl._runtime;
  const elements = taskEl._elements;

  renderTaskTitle(taskEl);
  renderTaskStats(taskEl);
  // Re-rendered on every runtime refresh (which is what a task update triggers),
  // so the chips appear as each artefact lands rather than only on reload.
  renderTaskSizes(taskEl);
  setTaskStatusAppearance(elements.statusEl, runtime.baseStatus, runtime.queuePosition, runtime.queue);
  // The status also drives the card itself (redesign v2): a coloured left edge
  // and the dot in the header row. Carried as a class on the card so the CSS
  // owns the mapping — the pill's own class is scoped to the pill.
  for (const cls of Array.from(taskEl.classList)) {
    if (cls.startsWith("status-")) taskEl.classList.remove(cls);
  }
  taskEl.classList.add(`status-${runtime.baseStatus}`);
  const canPause = statusPred.canPause(runtime.baseStatus);
  const canResume = statusPred.canResume(runtime.baseStatus);
  const canRestartSummary = statusPred.canRestartSummary(runtime);
  const canRestartFinalSummary = statusPred.canRestartFinalSummary(runtime);
  const canArchive = statusPred.canArchive(runtime.baseStatus);
  // A single toggle (redesign v2): canPause and canResume are mutually exclusive,
  // so a second button was always present-but-dead. When neither applies —
  // a completed or failed task — no control is shown at all rather than a
  // disabled one, which reads as "temporarily unavailable" and is misleading.
  elements.pauseBtn.classList.toggle("hidden", !canPause);
  elements.resumeBtn.classList.toggle("hidden", !canResume);
  elements.pauseBtn.disabled = !canPause;
  elements.resumeBtn.disabled = !canResume;
  if (elements.resolveVoicesBtn) {
    // Show when the task is paused at match_speakers awaiting input, OR when the
    // backend reports the task can (re)resolve speakers regardless of status —
    // e.g. editing bindings on a completed task (vts-552). Only one awaiting_step
    // dispatches today (match_speakers); a future step would need its own dialog.
    const paused = statusPred.needsInput(runtime.baseStatus) && runtime.awaitingStep === "match_speakers";
    const canResolve = Boolean(runtime.capabilities && runtime.capabilities.can_resolve_speakers);
    const showResolve = paused || canResolve;
    elements.resolveVoicesBtn.classList.toggle("hidden", !showResolve);
    elements.resolveVoicesBtn.disabled = !showResolve;
  }
  if (elements.restartSummaryBtn) {
    elements.restartSummaryBtn.disabled = !canRestartSummary;
  }
  if (elements.restartSummaryFinalBtn) {
    elements.restartSummaryFinalBtn.disabled = !canRestartFinalSummary;
  }
  if (elements.downloadMediaBtn) {
    elements.downloadMediaBtn.disabled = !runtime.mediaReady;
  }
  if (elements.archiveBtn) {
    elements.archiveBtn.disabled = !canArchive;
  }
  const canOpenTranscript = runtime.transcriptReady;
  elements.transcriptTabBtn.disabled = !canOpenTranscript;
  elements.transcriptTabBtn.title = canOpenTranscript ? t("tab.transcript") : t("tab.transcript_pending");
  elements.transcriptTabBtn.setAttribute("aria-label", elements.transcriptTabBtn.title);
  const canOpenSummary = runtime.summaryReady;
  elements.summaryTabBtn.disabled = !canOpenSummary;
  elements.summaryTabBtn.title = canOpenSummary ? t("tab.summary") : t("tab.summary_pending");
  elements.summaryTabBtn.setAttribute("aria-label", elements.summaryTabBtn.title);
  if (elements.redactedTabBtn) {
    const canOpenRedacted = runtime.redactedReady;
    elements.redactedTabBtn.disabled = !canOpenRedacted;
    elements.redactedTabBtn.title = canOpenRedacted ? t("tab.redacted") : t("tab.redacted_pending");
    elements.redactedTabBtn.setAttribute("aria-label", elements.redactedTabBtn.title);
  }
  // BEFORE ensureActiveTabSelection: that call picks a fallback tab when the
  // active one is disabled, so the prompt tabs have to exist and carry their
  // enabled state by then, or a task whose only ready result is a user prompt
  // would fall back past it.
  syncPromptTabs(taskEl, taskEl.dataset.taskId || "");
  ensureActiveTabSelection(taskEl);

  // specific status, not a group: only a running task's elapsed timer ticks;
  // a waiting task is not executing, so it must keep a blank runtime.
  //
  // Work time = sum of finished steps' durations + the current step's live
  // elapsed. This deliberately excludes idle gaps between steps (pause /
  // awaiting input), so it matches the backend's processing_seconds and never
  // counts pause time as work. (The old code showed now - firstStepStart,
  // which ballooned across long pauses.)
  if (runtime.baseStatus === "running") {
    let elapsedMs = runtime.completedStepMs || 0;
    if (runtime.currentStepStartedAt) {
      const currentStepMs = Date.now() - runtime.currentStepStartedAt;
      if (currentStepMs > 0) {
        elapsedMs += currentStepMs;
      }
    }
    elements.taskRuntimeEl.textContent = formatDuration(elapsedMs / 1000);
  } else {
    // A FINISHED task keeps its number: "how long did this take" is a question
    // the user asks after the fact, and blanking the column the moment a task
    // completed threw that away (Victor, 2026-08-18). Prefer the backend's
    // processing_seconds — it is the authoritative total and, unlike the live
    // sum, survives a page reload with no steps loaded. Fall back to the summed
    // step durations for a task whose stats predate that field.
    const finalSeconds = Number.isInteger(runtime.stats?.processingSeconds)
      && runtime.stats.processingSeconds > 0
        ? runtime.stats.processingSeconds
        : (runtime.completedStepMs || 0) / 1000;
    // Still blank for a task that never ran (queued, or cancelled before its
    // first step): a 00:00 there reads as "took no time" rather than "no time
    // to report".
    elements.taskRuntimeEl.textContent =
      finalSeconds > 0 ? formatDuration(finalSeconds) : "";
  }

  elements.stepLabelEl.textContent = stepLineText(runtime);

  // specific status, not a group: step stopwatch runs only while executing.
  if (runtime.baseStatus === "running" && runtime.currentStepStartedAt) {
    const elapsed = (Date.now() - runtime.currentStepStartedAt) / 1000;
    elements.stepTimeEl.textContent = formatDuration(elapsed);
  } else {
    elements.stepTimeEl.textContent = "-";
  }

  const overallProgress = computeOverallProgress(runtime);
  elements.overallProgressWrap.classList.toggle("indeterminate", overallProgress.indeterminate);
  elements.overallProgressFill.style.width = `${Math.round(overallProgress.value * 100)}%`;
  elements.overallProgressText.textContent = overallProgress.text;
  elements.overallProgressWrap.setAttribute("aria-valuenow", String(Math.round(overallProgress.value * 100)));

  const localProgress = computeLocalStepProgress(runtime);
  elements.localProgressWrap.classList.toggle("indeterminate", localProgress.indeterminate);
  elements.localProgressFill.style.width = `${Math.round(localProgress.value * 100)}%`;
  elements.localProgressText.textContent = localProgress.text;
  elements.localProgressWrap.setAttribute("aria-valuenow", String(Math.round(localProgress.value * 100)));

  const taskMessage = resolveTaskMessage(runtime);
  if (elements.messageEl) {
    elements.messageEl.textContent = taskMessage;
    elements.messageEl.classList.toggle("hidden", !taskMessage);
  }
}

function renderTaskCard(task, options = {}) {
  // `kind` says whether this card is a recording (the base object) or a task
  // (a recording plus a running job).
  const node = taskTemplate.content.cloneNode(true);
  const root = node.querySelector(".task");
  const body = node.querySelector(".task-body");
  const toggleBtn = root.querySelector(".toggle-btn");
  const taskRightTop = root.querySelector(".task-right-top");
  const toolbarWrap = root.querySelector(".task-toolbar-wrap");
  const toolbarScroll = root.querySelector(".task-right-bottom");
  const pauseBtn = root.querySelector(".pause-btn");
  const resumeBtn = root.querySelector(".resume-btn");
  const resolveVoicesBtn = root.querySelector(".resolve-voices-btn");
  const speakerRegistryLink = root.querySelector(".speaker-box-registry-btn");
  const taskMenuBtn = root.querySelector(".task-menu-btn");
  const taskMenu = root.querySelector(".task-menu");
  const taskAboutBtn = root.querySelector(".task-about-btn");
  const restartSummaryBtn = root.querySelector(".restart-summary-btn");
  const restartSummaryMenu = root.querySelector(".restart-summary-menu");
  const restartSummaryFullBtn = root.querySelector(".restart-summary-full-btn");
  const restartSummaryFinalBtn = root.querySelector(".restart-summary-final-btn");
  const downloadMediaBtn = root.querySelector(".download-media-btn");
  const archiveBtn = root.querySelector(".archive-btn");
  const deleteBtn = root.querySelector(".delete-btn");
  const transcriptPre = root.querySelector(".tab-content.transcript");
  const summaryPre = root.querySelector(".tab-content.summary");
  const redactedPre = root.querySelector(".tab-content.redacted");
  const logPre = root.querySelector(".tab-content.log");
  const transcriptTabBtn = root.querySelector('.tab-btn[data-tab="transcript"]');
  const summaryTabBtn = root.querySelector('.tab-btn[data-tab="summary"]');
  const redactedTabBtn = root.querySelector('.tab-btn[data-tab="redacted"]');
  const copyTabBtn = root.querySelector(".tab-copy-btn");
  const saveTabBtn = root.querySelector(".tab-save-btn");
  const subtitlesTabBtn = root.querySelector(".tab-subtitles-btn");
  const shareTabBtn = root.querySelector(".tab-share-btn");

  applyI18n(root);

  root.dataset.taskId = task.id;
  root.dataset.createdAt = task.created_at;
  transcriptPre.textContent = t("tab.prompt_transcript");
  summaryPre.textContent = t("tab.prompt_summary");
  if (redactedPre) {
    redactedPre.textContent = t("tab.prompt_redacted");
  }
  logPre.textContent = t("tab.prompt_log");

  pauseBtn.setAttribute("data-tooltip", t("action.pause"));
  pauseBtn.setAttribute("aria-label", t("action.pause"));
  resumeBtn.setAttribute("data-tooltip", t("action.resume"));
  resumeBtn.setAttribute("aria-label", t("action.resume"));
  if (resolveVoicesBtn) {
    resolveVoicesBtn.setAttribute("data-tooltip", t("action.resolve_voices"));
    resolveVoicesBtn.setAttribute("aria-label", t("action.resolve_voices"));
  }
  if (restartSummaryBtn) {
    restartSummaryBtn.setAttribute("data-tooltip", t("action.restart_summary"));
    restartSummaryBtn.setAttribute("aria-label", t("action.restart_summary"));
  }
  // No textContent here: these rows are two-line (<b> + <span>) and their labels
  // come from data-i18n, so assigning textContent would delete both children —
  // the same trap data-i18n has with icon buttons.
  if (restartSummaryFullBtn) {
    restartSummaryFullBtn.setAttribute("data-tooltip", t("action.restart_summary_full_tooltip"));
  }
  if (restartSummaryFinalBtn) {
    restartSummaryFinalBtn.setAttribute("data-tooltip", t("action.restart_summary_final_tooltip"));
  }
  if (downloadMediaBtn) {
    downloadMediaBtn.setAttribute("data-tooltip", t("action.download_media"));
    downloadMediaBtn.setAttribute("aria-label", t("action.download_media"));
  }
  if (archiveBtn) {
    archiveBtn.setAttribute("data-tooltip", t("action.archive"));
    archiveBtn.setAttribute("aria-label", t("action.archive"));
  }
  deleteBtn.setAttribute("data-tooltip", t("action.delete"));
  deleteBtn.setAttribute("aria-label", t("action.delete"));
  toggleBtn.setAttribute("data-tooltip", t("action.expand"));
  toggleBtn.setAttribute("aria-label", t("action.expand"));

  root.querySelectorAll(".tab-btn").forEach((btn) => {
    const tabName = String(btn.dataset.tab || "");
    // Prompt tabs are labelled with the user's own prompt name by
    // syncPromptTabs and have no `tab.*` key; the fallback here is the raw tab
    // name, so relabelling one would replace "Протокол" with "prompt_user-<id>".
    if (isPromptTabName(tabName)) {
      return;
    }
    const tabLabel = t(`tab.${tabName}`);
    btn.textContent = tabLabel === `tab.${tabName}` ? tabName : tabLabel;
  });

  const doToggle = () => {
    body.classList.toggle("hidden");
    const expanded = !body.classList.contains("hidden");
    toggleBtn.classList.toggle("expanded", expanded);
    const label = expanded ? t("action.collapse") : t("action.expand");
    toggleBtn.title = label;
    toggleBtn.setAttribute("aria-label", label);
    if (expanded) {
      const activeTab = ensureActiveTabSelection(root);
      if (activeTab) {
        void activateTaskTab(root, task.id, activeTab);
      }
      // First expand only: /speaker-matches is a real request and most cards are
      // never opened. An EMPTY result does not count as loaded — a card expanded
      // while diarization is still running gets [] and must retry later, or the
      // panel would stay empty for the life of the page.
      // Speakers belong to the task. A detached library card has none to ask:
      // its task.id is the recording's, and the request would only 404.
      const hasTask = root.dataset.cardKind !== "recording" || Boolean(root.dataset.sourceTaskId);
      if (hasTask && (!root._speakerRows || !root._speakerRows.length)) {
        void loadSpeakerPanel(root, task.id);
      } else if (hasTask) {
        renderSpeakerPanel(root, task.id);
      }
    } else {
      stopLogPolling(root);
    }
  };
  taskRightTop.addEventListener("click", doToggle);
  toggleBtn.addEventListener("click", (e) => { e.stopPropagation(); doToggle(); });
  if (toolbarWrap && toolbarScroll) {
    const updateFade = () => {
      const atEnd = toolbarScroll.scrollLeft + toolbarScroll.clientWidth >= toolbarScroll.scrollWidth - 1;
      toolbarWrap.classList.toggle("scrolled-end", atEnd);
    };
    toolbarScroll.addEventListener("scroll", updateFade, { passive: true });
    updateFade();
  }
  pauseBtn.addEventListener("click", () => pauseTask(task.id));
  resumeBtn.addEventListener("click", () => resumeTask(task.id));
  if (resolveVoicesBtn) {
    resolveVoicesBtn.addEventListener("click", () => {
      // Read live runtime at click time: paused === awaiting_input drives
      // "Save & continue" visibility. (Per-speaker duration now comes from
      // each row's own diarized seconds, not media length — vts-552.)
      const rt = root._runtime;
      const paused = Boolean(rt && rt.baseStatus === "awaiting_input");
      openVoiceDialog(task.id, paused);
    });
  }
  if (taskMenuBtn && taskMenu) {
    taskMenuBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const isOpen = taskMenu.classList.contains("open");
      closeAllMenus();
      if (!isOpen) {
        // No coordinates here any more: the panel is positioned by CSS against
        // .btn-menu-wrapper, so it scrolls with the card instead of hanging in
        // the viewport.
        taskMenu.classList.add("open");
      }
      taskMenuBtn.setAttribute("aria-expanded", String(!isOpen));
      // The card must paint above its neighbours while its menu is open.
      root.classList.toggle("menu-open", !isOpen);
    });
    // Every entry either opens a dialog or acts immediately, so the menu closes
    // on any click inside it — except Restart, which swaps in its own panel.
    taskMenu.addEventListener("click", (e) => {
      if (e.target instanceof Element && e.target.closest(".restart-summary-btn")) return;
      taskMenu.classList.remove("open");
      taskMenuBtn.setAttribute("aria-expanded", "false");
      root.classList.remove("menu-open");
    });
  }
  if (speakerRegistryLink) {
    speakerRegistryLink.addEventListener("click", () => {
      document.getElementById("speaker-registry-btn")?.click();
    });
  }
  // Back to the main menu rather than out of it: closing the sub-panel used to
  // drop the user out of the kebab entirely, so returning meant reopening it and
  // finding the row again.
  root.querySelector(".restart-summary-back-btn")?.addEventListener("click", (e) => {
    e.stopPropagation();
    restartSummaryMenu?.classList.remove("open");
    taskMenu?.classList.add("open");
  });
  if (taskAboutBtn) {
    taskAboutBtn.addEventListener("click", () => {
      // A recording gets its own dialog: the task one is about a RUN.
      const rec = root._recording;
      if (rec) {
        void openRecordingAboutDialog(rec);
        return;
      }
      openTaskAboutDialog(task);
    });
  }
  if (restartSummaryBtn && restartSummaryMenu) {
    restartSummaryBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const isOpen = restartSummaryMenu.classList.contains("open");
      // Closes the kebab too: the trigger is inside it, and leaving both open
      // would stack two panels on top of each other.
      document.querySelectorAll(".btn-menu.open").forEach((m) => m.classList.remove("open"));
      if (!isOpen) {
        // Shares the kebab's wrapper, so CSS puts it where the first panel was.
        restartSummaryMenu.classList.add("open");
      }
    });
  }
  if (restartSummaryFullBtn) {
    restartSummaryFullBtn.addEventListener("click", () => {
      restartSummaryMenu && restartSummaryMenu.classList.remove("open");
      restartSummary(task.id, "full");
    });
  }
  if (restartSummaryFinalBtn) {
    restartSummaryFinalBtn.addEventListener("click", () => {
      restartSummaryMenu && restartSummaryMenu.classList.remove("open");
      openRestartFinalDialog(task);
    });
  }
  if (downloadMediaBtn) {
    downloadMediaBtn.addEventListener("click", () => downloadMedia(task.id, task.source_title, downloadMediaBtn));
  }
  if (archiveBtn) {
    archiveBtn.addEventListener("click", () => archiveTask(task.id));
  }
  deleteBtn.addEventListener("click", () => removeTask(task.id, task.recording_id || ""));
  if (copyTabBtn) {
    copyTabBtn.addEventListener("click", async () => {
      await copyActiveTabContent(root, task.id);
    });
  }
  if (saveTabBtn) {
    saveTabBtn.addEventListener("click", async () => {
      await saveActiveTabContent(root, task.id);
    });
  }
  if (subtitlesTabBtn) {
    subtitlesTabBtn.addEventListener("click", async () => {
      await toggleSubtitlesView(root, task.id);
    });
  }
  if (shareTabBtn) {
    shareTabBtn.addEventListener("click", () => {
      openShareDialog(cardShareSource(root, task.id));
    });
  }

  root.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (btn.disabled) {
        return;
      }
      await activateTaskTab(root, task.id, String(btn.dataset.tab || ""));
    });
  });

  root._elements = {
    linkEl: root.querySelector(".task-link"),
    playerBtn: root.querySelector(".task-player-btn"),
    expiredEl: root.querySelector(".task-expired"),
    sourceEl: root.querySelector(".task-source"),
    statsEl: root.querySelector(".task-stats"),
    sizeRowEl: root.querySelector(".task-size-row"),
    // Same node: the stats are plain text in the meta row now, not a pill with
    // an icon and a separate label span.
    statsTextEl: root.querySelector(".task-stats-text"),
    editNameBtn: root.querySelector(".task-edit-name-btn"),
    nameEditWrap: root.querySelector(".task-name-edit"),
    nameInput: root.querySelector(".task-name-input"),
    nameOkBtn: root.querySelector(".task-name-ok-btn"),
    nameCancelBtn: root.querySelector(".task-name-cancel-btn"),
    statusEl: root.querySelector(".task-status"),
    taskRuntimeEl: root.querySelector(".task-runtime"),
    pauseBtn,
    resumeBtn,
    resolveVoicesBtn,
    restartSummaryBtn,
    restartSummaryMenu,
    restartSummaryFinalBtn,
    downloadMediaBtn,
    archiveBtn,
    transcriptTabBtn,
    summaryTabBtn,
    redactedTabBtn,
    copyTabBtn,
    saveTabBtn,
    transcriptPanel: transcriptPre,
    summaryPanel: summaryPre,
    redactedPanel: redactedPre,
    logPanel: logPre,
    stepLabelEl: root.querySelector(".step-label"),
    stepTimeEl: root.querySelector(".step-time"),
    overallProgressWrap: root.querySelector(".overall-progress"),
    overallProgressFill: root.querySelector(".overall-progress .step-progress-fill"),
    overallProgressText: root.querySelector(".overall-progress .step-progress-text"),
    localProgressWrap: root.querySelector(".local-progress"),
    localProgressFill: root.querySelector(".local-progress .step-progress-fill"),
    localProgressText: root.querySelector(".local-progress .step-progress-text"),
    messageEl: root.querySelector(".task-message")
  };
  root._runtime = createRuntime(task);
  const _els = root._elements;
  _els.editNameBtn.addEventListener("click", () => enterTitleEdit(root));
  _els.nameOkBtn.addEventListener("click", () => commitTitleEdit(root));
  _els.nameCancelBtn.addEventListener("click", () => cancelTitleEdit(root));
  _els.nameInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); commitTitleEdit(root); }
    else if (e.key === "Escape") { e.preventDefault(); cancelTitleEdit(root); }
  });
  // What this card IS. A recording is the base object — a lasting thing with
  // artifacts — and a task is a recording plus a job: progress, status, a log,
  // restart actions. Marking both (rather than only the exception) keeps the
  // CSS honest about which one is the addition.
  root.dataset.cardKind = options.kind === "recording" ? "recording" : "task";
  root.querySelector(".task-edit-tags-btn")?.addEventListener("click", () => enterTagsEdit(root));
  renderTaskTags(root);
  renderTaskRuntime(root);
  return root;
}

// The Processing list shows two-line rows (list-rows.js); the names stay, so
// every caller that adds a run to the list keeps working.
function appendTaskCard(task) {
  if (findTaskEl(task.id)) return;
  taskList.appendChild(renderTaskRow(task));
}

function prependTaskCard(task) {
  if (findTaskEl(task.id)) return;
  taskList.insertBefore(renderTaskRow(task), taskList.firstChild);
}

function renderTasks(tasks) {
  stopAllLogPolling();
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

// A run not on screen reported a status. If that status puts it in
// Processing, find out where it belongs: above the newest row on screen it is
// announced by the "New tasks" banner; between the rows on screen it is
// inserted in its place (a restart sends an old run back to the queue); below
// the last loaded row the next page brings it.
async function maybeFlagNewerTask(taskId, status) {
  const p = state.taskPaging;
  if (!statusPred.inProcessing(status)) return;
  // Never announce this tab's own creation as somebody else's new task: its
  // card is on its way in from the create/upload response (vts-3iw).
  if (p.ownIds.has(taskId)) return;
  if (p.newIds.has(taskId) || findTaskEl(taskId)) return;
  const epoch = p.epoch;
  let task;
  try {
    task = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
  } catch {
    return;
  }
  if (!task || !task.created_at) return;
  // Re-check after the await: the task may have been pulled into the DOM by
  // loadNewer()/prepend while /api/tasks/{id} was in flight. Without this,
  // its id would still be added to newIds, inflating the banner count for a
  // task that is already visible (vts-7ud).
  if (p.newIds.has(taskId) || findTaskEl(taskId)) return;
  // The read is newer than the event: the run may have left Processing since,
  // and a filtered list only takes what its filters match.
  if (!statusPred.inProcessing(task.status) || !taskMatchesFilters(task)) return;
  if (epoch !== p.epoch) return;
  if (!p.head) {
    // Nothing on screen. With every page read, the list is simply empty and
    // the row goes straight in; otherwise the list is still loading and will
    // bring it.
    if (p.exhausted && !p.loading && insertTaskRowInOrder(task)) void reconcileCreatedTask(task.id);
    return;
  }
  if (isNewerThan(task.created_at, task.id, p.head)) {
    p.newIds.add(taskId);
    showNewTasksBanner();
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
  const myEpoch = p.epoch;
  p.loading = true;
  const q = appendFilterParams(new URLSearchParams({
    limit: String(p.pageSize),
    order: "asc",
    after_ts: p.head.ts,
    after_id: p.head.id,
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
    // ASC from server → reverse so newest ends on top after successive prepends
    tasks.slice().reverse().forEach((t) => prependTaskCard(t));
    updateHeadTail();
    // Drop now-loaded ids; if a full page came back there may be more above.
    tasks.forEach((t) => p.newIds.delete(t.id));
    if (tasks.length < p.pageSize) {
      clearNewTasksBanner();
    } else {
      showNewTasksBanner();
    }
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
  // clearNewTasksBanner() is defined in Task 6; guard until it lands.
  if (typeof clearNewTasksBanner === "function") clearNewTasksBanner();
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

