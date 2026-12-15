// record/task-state.js — the one answer to "is the recording's task still
// going to produce something?", for every part of the recording page (the
// tabs, the media, the live strip), so they cannot disagree (vts-pb5l).
// ES module. It uses the classic scripts' global statusPred.

// The task exists and is not finished: running, waiting, queued, paused or
// awaiting input. Its transcript, results and media may still come; a
// finished one (completed, failed, canceled, archived) adds nothing more.
export function taskUnfinished(ctx) {
  return Boolean(ctx.task) && !statusPred.isFinished(ctx.task.status);
}
