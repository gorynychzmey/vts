"""Re-processing a recording as a new run (vts-6ybt)."""
from __future__ import annotations


class RunInProgress(Exception):
    """The recording already has an unfinished run.

    Raised when starting a run hits `uq_tasks_one_unfinished_run`: a recording
    has at most one run that is queued, running, waiting, paused, awaiting
    input or failed, because two would write into the same artifact directory.
    """
