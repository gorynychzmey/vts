// record/load.js — finds the recording a /r/{id} address names.
// ES module. It uses the classic scripts' globals (api, apiStatus), which are
// all defined by the time any module runs.

// Neither lookup found a recording: the id is unknown, deleted, or another
// account's. Any other failure (a 500, no network) is thrown as it came.
export class RecordNotFound extends Error {
  constructor(id) {
    super(`recording not found: ${id}`);
    this.name = "RecordNotFound";
  }
}

const isNotFound = (err) => apiStatus(err) === 404;

// `id` is a task id or a recording id, resolved the way /player/{id} always
// was: the recording a task produced first, then a recording by its own id.
// The task is null for a recording whose task is gone (detached).
export async function resolveRecording(id) {
  const key = encodeURIComponent(id);
  let recording = null;
  const byTask = await api(`/api/recordings?task_id=${key}&limit=1`);
  if (byTask && Array.isArray(byTask.items) && byTask.items[0]) {
    recording = byTask.items[0];
  } else {
    try {
      recording = await api(`/api/recordings/${key}`);
    } catch (err) {
      if (isNotFound(err)) throw new RecordNotFound(id);
      throw err;
    }
  }
  if (!recording || !recording.id) throw new RecordNotFound(id);
  let task = null;
  if (recording.source_task_id) {
    try {
      task = await api(`/api/tasks/${encodeURIComponent(recording.source_task_id)}`);
    } catch (err) {
      if (!isNotFound(err)) throw err;
    }
  }
  return { recording, task };
}
