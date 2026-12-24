// record/load.js — finds the recording a /r/{id} address names.
// ES module. It uses the classic scripts' globals (api, apiStatus,
// apiErrorDetail), which are all defined by the time any module runs.
import { followedRunId } from "./task-state.js";

// Read the page again after something this tab did (`ctx.refresh`, record.js).
// A failed read must not report the action as failed: the live re-reads try
// again.
export async function reread(ctx, action) {
  try {
    await ctx.refresh();
  } catch (err) {
    console.warn(`re-reading the recording after ${action} failed`, err);
    ctx.live?.resync();
  }
}

// Neither lookup found a recording: the id is unknown, deleted, or another
// account's. Any other failure (a 500, no network) is thrown as it came.
export class RecordNotFound extends Error {
  constructor(id) {
    super(`recording not found: ${id}`);
    this.name = "RecordNotFound";
  }
}

const isNotFound = (err) => apiStatus(err) === 404;

// The API's own word that the recording does not exist (or is another
// account's): a JSON 404 with this detail. A 404 from anything in between —
// a proxy answering while the server restarts — says nothing about the
// recording (vts-if8e).
const isRecordingGone = (err) => isNotFound(err) && apiErrorDetail(err) === "Recording not found";

// A recording read, or null for a 404 (and for an answer that is not a
// recording); any other failure is thrown as it came.
async function readRecording(path) {
  try {
    const recording = await api(path);
    return recording && recording.id ? recording : null;
  } catch (err) {
    if (isNotFound(err)) return null;
    throw err;
  }
}

// A task read, or null for a task that is gone (404).
async function readTask(taskId) {
  try {
    return await api(`/api/tasks/${encodeURIComponent(taskId)}`);
  } catch (err) {
    if (!isNotFound(err)) throw err;
    return null;
  }
}

// The recording's task, or null for a recording whose task is gone (detached).
async function withTask(recording) {
  const task = recording.source_task_id ? await readTask(recording.source_task_id) : null;
  return { recording, task };
}

// The run the page follows, once the runs are known (record/task-state.js
// followedRunId): `found.task` when that is it — the recording's own run,
// read with it — otherwise that run read now (a rerun that failed and was
// parked: the recording points at the previous run again). Without the runs
// (their read failed), the run followed so far (`previous`) while it was in
// Processing — with one unfinished run per recording it is still the newest —
// read again so its status is current; otherwise, or when it is gone, the
// recording's own run. A failed read must not move the page off a parked
// rerun, nor keep it on a finished run when a new one has started.
export async function followedTask(found, runs, previous = null) {
  const own = String(found.recording.source_task_id || "");
  let want;
  if (Array.isArray(runs)) want = followedRunId(found.recording, runs);
  else if (previous && followedRunId(found.recording, [previous]) === String(previous.id)) want = String(previous.id);
  else want = own;
  // The recording's own run was read with it (null: it is gone).
  if (want === own) return found.task;
  if (!want) return null;
  const task = await readTask(want);
  // Gone: with the runs known that is the answer; without them, the
  // recording's own run is the best guess until the next re-read.
  if (!task && !Array.isArray(runs)) return found.task;
  return task;
}

// `id` is a task id or a recording id, resolved as the old player resolved
// it: the recording a task produced first, then a recording by its own id.
// The task lookup is not the library listing: a task has its recording from
// the moment it is created, but the library lists it only once it has text,
// so a queued task would otherwise open as "not found".
export async function resolveRecording(id) {
  const key = encodeURIComponent(id);
  const recording = (await readRecording(`/api/recordings/by-task/${key}`))
    || (await readRecording(`/api/recordings/${key}`));
  if (!recording) throw new RecordNotFound(id);
  return withTask(recording);
}

// Read a recording already resolved, by its own id: what a re-read of the
// page uses (the id is known to be a recording id, so no task lookup first).
// RecordNotFound is final for the page (it shows the recording as deleted),
// so only the API's own 404 throws it; any other failure — a proxy's 404, an
// answer that is not a recording — is thrown as an ordinary error, and the
// page reads again later.
export async function reloadRecording(recordingId) {
  let recording;
  try {
    recording = await api(`/api/recordings/${encodeURIComponent(recordingId)}`);
  } catch (err) {
    if (isRecordingGone(err)) throw new RecordNotFound(recordingId);
    throw err;
  }
  if (!recording || !recording.id) throw new Error("the recording read answered something other than a recording");
  return withTask(recording);
}

// The recording's runs, newest first, each with its steps (the history "About
// processing" shows). A recording the API does not find has none: [] for a
// 404; any other failure is thrown as it came.
export async function loadRuns(recordingId) {
  try {
    const runs = await api(`/api/recordings/${encodeURIComponent(recordingId)}/runs`);
    return Array.isArray(runs) ? runs : [];
  } catch (err) {
    if (isNotFound(err)) return [];
    throw err;
  }
}
