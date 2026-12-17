// record/task-state.js — the one answer to "which run does the recording
// page follow, and is it still going to produce something?", for every part
// of the recording page (the tabs, the media, the live strip), so they cannot
// disagree (vts-pb5l).
// ES module. It uses the classic scripts' global statusPred.

// The run the page follows (spec decision 19): the newest run while it is in
// Processing — a rerun under way, or one that failed and waits for Retry
// (the server has shown the previous version again, but the run is what
// happens next) — otherwise the run the recording's content came from
// (source_task_id). "" for neither. `runs` is newest first.
export function followedRunId(recording, runs) {
  const newest = Array.isArray(runs) ? runs[0] : null;
  if (newest && statusPred.inProcessing(String(newest.status || ""))) return String(newest.id);
  return recording && recording.source_task_id ? String(recording.source_task_id) : "";
}

// The followed run exists and is not finished: queued, running, waiting,
// paused or awaiting input. Its transcript, results and media may still
// come, and what it has not produced yet "appears after …". A finished one
// (completed, failed, canceled, archived) adds nothing more: a failed rerun
// is followed, but the page shows the version the server restored.
export function taskUnfinished(ctx) {
  return Boolean(ctx.task) && !statusPred.isFinished(ctx.task.status);
}

// The followed run is the one the recording's content came from. Not so for
// a rerun that failed and was parked: the content is the previous version
// again, so the run's own actions (restart its summary, edit its voices)
// would act on results the page does not show.
export function followsContentRun(ctx) {
  return Boolean(ctx.task) && String(ctx.task.id) === String(ctx.recording.source_task_id || "");
}
