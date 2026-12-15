// The status flags exactly as GET /api/status-config serves them
// (vts.services.task_status.status_flags()). A fixture that leaves one out
// answers `false` for it in the page: with `in_processing` missing, every
// status event takes a row off the Processing list.
export const STATUS_FLAGS = {
  queued:         { is_active: false, is_pending: true,  is_finished: false, shows_progress: false, can_pause: true,  can_resume: false, can_archive: false, needs_input: false, in_processing: true },
  running:        { is_active: true,  is_pending: false, is_finished: false, shows_progress: true,  can_pause: true,  can_resume: false, can_archive: false, needs_input: false, in_processing: true },
  waiting:        { is_active: true,  is_pending: true,  is_finished: false, shows_progress: true,  can_pause: true,  can_resume: false, can_archive: false, needs_input: false, in_processing: true },
  paused:         { is_active: false, is_pending: false, is_finished: false, shows_progress: false, can_pause: false, can_resume: true,  can_archive: false, needs_input: false, in_processing: true },
  completed:      { is_active: false, is_pending: false, is_finished: true,  shows_progress: true,  can_pause: false, can_resume: false, can_archive: true,  needs_input: false, in_processing: false },
  archived:       { is_active: false, is_pending: false, is_finished: true,  shows_progress: false, can_pause: false, can_resume: false, can_archive: false, needs_input: false, in_processing: false },
  failed:         { is_active: false, is_pending: false, is_finished: true,  shows_progress: true,  can_pause: false, can_resume: true,  can_archive: true,  needs_input: false, in_processing: true },
  canceled:       { is_active: false, is_pending: false, is_finished: true,  shows_progress: false, can_pause: false, can_resume: false, can_archive: false, needs_input: false, in_processing: false },
  awaiting_input: { is_active: false, is_pending: false, is_finished: false, shows_progress: false, can_pause: false, can_resume: true,  can_archive: true,  needs_input: true,  in_processing: true },
};
